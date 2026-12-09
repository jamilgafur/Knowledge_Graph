"""Edge computation: explicit links ([[...]], kind `link`) + similarity neighbors (`similar`)
+ cross-document connections discovered by the vector index (`related`, each with the
connecting quotes + pages)."""

from __future__ import annotations

import heapq
import json
import re

from .. import config, db

WIKILINK = re.compile(r"\[\[([^\]]+)\]\]")

XDOC_SEED_CHUNKS = 3  # passages per document probed against the vector index
XDOC_K = 6  # neighbors probed per seed passage


def rebuild_wikilink_edges() -> int:
    """Resolve every [[...]] in every note against titles+slugs. Returns the mention count —
    repeats of [[x]] in one note collapse onto one edge (PK), so the stored count can be lower."""
    notes = db.q("SELECT id, title, slug, body_md FROM notes WHERE stale=0")
    by_title = {n["title"].lower(): n["id"] for n in notes}
    by_slug = {n["slug"].lower(): n["id"] for n in notes}
    rows: list[tuple] = []
    for n in notes:
        for m in WIKILINK.finditer(n["body_md"] or ""):
            target = m.group(1).strip().lower()
            dst = by_title.get(target) or by_slug.get(target.replace(" ", "-"))
            if dst and dst != n["id"]:
                rows.append((n["id"], dst, "link", 1.0, m.group(1)))
    with db.conn() as c:
        # delete + re-insert in ONE transaction: readers never see a half-rebuilt edge set
        c.execute("DELETE FROM edges WHERE kind='link'")
        c.executemany(
            "INSERT OR IGNORE INTO edges(src_note, dst_note, kind, weight, evidence) VALUES (?,?,?,?,?)", rows
        )
    return len(rows)


def rebuild_semantic_edges() -> int:
    """For each note embedding, keep top-K cosine neighbors above threshold."""
    if not db.vec_enabled():
        return 0
    cfg = config.get()
    notes = db.q("SELECT id FROM notes WHERE stale=0")
    seen: set[tuple[int, int]] = set()
    with db.conn() as c:
        c.execute("DELETE FROM edges WHERE kind='similar'")
        for n in notes:
            vec_rows = c.execute("SELECT embedding FROM vec_notes WHERE rowid=?", (n["id"],)).fetchall()
            if not vec_rows:
                continue
            # vec0's MATCH distance is L2, NOT cosine: threshold on true cosine instead.
            # k = top_k + 1: the note is its own nearest neighbor and is skipped below
            neighbors = c.execute(
                "SELECT rowid, vec_distance_cosine(embedding, ?) AS cd FROM vec_notes"
                " WHERE embedding MATCH ? AND k = ? ORDER BY distance",
                (vec_rows[0]["embedding"], vec_rows[0]["embedding"], cfg["semantic_top_k"] + 1),
            ).fetchall()
            for nb in neighbors:
                if nb["rowid"] == n["id"]:
                    continue
                sim = 1 - float(nb["cd"])  # cosine distance -> similarity
                if sim >= cfg["threshold_semantic_edge"]:
                    # canonical (low,high): the PK is directed, so one row per undirected pair
                    a, b = sorted((n["id"], nb["rowid"]))
                    c.execute(
                        "INSERT OR REPLACE INTO edges(src_note, dst_note, kind, weight, evidence)"
                        " VALUES (?,?,?,?,?)",
                        (a, b, "similar", round(sim, 4), f"cosine {sim:.3f}"),
                    )
                    seen.add((a, b))  # each undirected pair is visited from both notes
    return len(seen)


def rebuild_xdoc_edges() -> int:
    """Cross-document connections found by the vector index: probe each document's seed
    passages against vec_chunks, keep the best passage pair per document pair, and store
    both quotes + page numbers as evidence so the link can be cited. Returns pair count.
    Uses threshold_xdoc_edge (passage similarity runs below the note-level threshold)."""
    if not db.vec_enabled():
        return 0
    cfg = config.get()
    docs = db.q(
        "SELECT n.id AS note_id, n.title, f.id AS file_id, f.path FROM notes n"
        " JOIN files f ON f.id=n.file_id WHERE n.stale=0 AND n.level=0 AND f.status='indexed'"
    )
    note_of_file = {d["file_id"]: d["note_id"] for d in docs}
    best: dict[tuple[int, int], dict] = {}
    with db.conn() as c:
        c.execute("DELETE FROM edges WHERE kind='related'")
        for d in docs:
            seeds = c.execute(
                # retrievable units only (children): parents carry no vectors to seed from
                "SELECT id, text, page FROM chunks WHERE file_id=?"
                " AND id NOT IN (SELECT parent_id FROM chunks WHERE parent_id IS NOT NULL)"
                " ORDER BY seq LIMIT ?",
                (d["file_id"], XDOC_SEED_CHUNKS),
            ).fetchall()
            for s in seeds:
                emb = c.execute("SELECT embedding FROM vec_chunks WHERE rowid=?", (s["id"],)).fetchone()
                if not emb:
                    continue
                neighbors = c.execute(
                    "SELECT rowid, vec_distance_cosine(embedding, ?) AS cd FROM vec_chunks"
                    " WHERE embedding MATCH ? AND k = ? ORDER BY distance",
                    (emb["embedding"], emb["embedding"], XDOC_K),
                ).fetchall()
                for nb in neighbors:
                    if nb["rowid"] == s["id"]:
                        continue
                    sim = 1 - float(nb["cd"])
                    if sim < cfg["threshold_xdoc_edge"]:
                        continue
                    hit = c.execute(
                        "SELECT c.text, c.page, c.file_id, f.path FROM chunks c"
                        " JOIN files f ON f.id=c.file_id WHERE c.id=?",
                        (nb["rowid"],),
                    ).fetchone()
                    if not hit or hit["file_id"] == d["file_id"] or hit["file_id"] not in note_of_file:
                        continue  # only connections BETWEEN documents
                    pair = tuple(sorted((d["note_id"], note_of_file[hit["file_id"]])))
                    cur = best.get(pair)
                    if cur and cur["sim"] >= sim:
                        continue
                    best[pair] = {
                        "sim": sim,
                        "a": {"path": d["path"], "page": s["page"], "quote": s["text"][:200]},
                        "b": {"path": hit["path"], "page": hit["page"], "quote": hit["text"][:200]},
                    }
        c.executemany(
            "INSERT OR REPLACE INTO edges(src_note, dst_note, kind, weight, evidence) VALUES (?,?,?,?,?)",
            [(a, b, "related", round(v["sim"], 4), json.dumps(v)[:900]) for (a, b), v in best.items()],
        )
    return len(best)


def rebuild_all() -> dict[str, int]:
    """Recompute every edge kind. One call site per rebuild so the kinds never drift apart."""
    return {
        "link": rebuild_wikilink_edges(),
        "similar": rebuild_semantic_edges(),
        "related": rebuild_xdoc_edges(),
    }


def connections(note_id: int) -> list[dict]:
    """Every connection of this note with its evidence (quotes/pages where the vector
    index found them). This is what an LLM needs to cite why two sources are related."""
    rows = db.q(
        "SELECT e.kind, e.weight, e.evidence, n.slug, n.title, f.path"
        " FROM edges e JOIN notes n ON n.id = CASE WHEN e.src_note=? THEN e.dst_note ELSE e.src_note END"
        " LEFT JOIN files f ON f.id=n.file_id"
        " WHERE (e.src_note=? OR e.dst_note=?) AND n.stale=0"
        " ORDER BY e.weight DESC",
        (note_id, note_id, note_id),
    )
    out = []
    for r in rows:
        d = dict(r)
        raw = d.pop("evidence") or ""
        try:
            d["evidence"] = json.loads(raw)
        except ValueError:
            d["evidence"] = raw  # link/similar evidence is plain text
        out.append(d)
    return out


def backlinks(note_id: int) -> list[dict]:
    """Neighbors of a note via inbound + outbound edges, as {slug, title, kind}. A pair joined
    by several edge kinds collapses to one row with the kinds merged."""
    rows = db.q(
        "SELECT n.slug, n.title, e.kind FROM edges e JOIN notes n ON n.id=e.src_note"
        " WHERE e.dst_note=? AND n.stale=0 UNION"
        " SELECT n.slug, n.title, e.kind FROM edges e JOIN notes n ON n.id=e.dst_note"
        " WHERE e.src_note=? AND n.stale=0",
        (note_id, note_id),
    )
    out: dict[str, dict] = {}
    for r in rows:
        d = dict(r)
        if d["slug"] in out:  # same note linked via both kinds: one row, kinds merged
            out[d["slug"]]["kind"] += f", {d['kind']}"
        else:
            out[d["slug"]] = d
    return list(out.values())


HOP_COST = 1000.0  # dominates the per-hop weight term (max 1.0): fewest hops wins, links break ties


def path_in(
    edge_rows: list[tuple[int, int, str, float]], src: int, dst: int, max_hops: int = 4
) -> list | None:
    """Pure: shortest undirected path src->dst over (a, b, kind, weight) rows, ties broken by
    strongest links (cost per hop = HOP_COST + 1-weight, so hop count always dominates).
    Returns [(node, via_kind, via_weight), ...] — via_* is None for src — or None when they
    are not connected within max_hops."""
    if src == dst:
        return [(src, None, None)]
    adj: dict[int, list] = {}
    for a, b, kind, w in edge_rows:
        w = max(0.0, min(1.0, float(w or 1.0)))
        adj.setdefault(a, []).append((b, kind, w))
        adj.setdefault(b, []).append((a, kind, w))
    best: dict[int, tuple[float, int, tuple | None]] = {
        src: (0.0, 0, None)
    }  # node -> (cost, hops, (prev, kind, w))
    heap: list[tuple[float, int, int]] = [(0.0, 0, src)]
    while heap:
        cost, hops, node = heapq.heappop(heap)
        if node == dst:
            break
        if hops >= max_hops:
            continue
        for nb, kind, w in adj.get(node, ()):
            ncost = cost + HOP_COST + (1.0 - w)
            cur = best.get(nb)
            if cur is None or ncost < cur[0]:
                best[nb] = (ncost, hops + 1, (node, kind, w))
                heapq.heappush(heap, (ncost, hops + 1, nb))
    if dst not in best:
        return None
    out = []
    node = dst
    while node != src:
        prev, kind, w = best[node][2]
        out.append((node, kind, w))
        node = prev
    out.reverse()
    return [(src, None, None)] + out


def find_path(src_note: int, dst_note: int, max_hops: int = 4) -> dict | None:
    """Shortest chain of connections between two notes across every edge kind — the hidden
    causal chains between concepts. Returns {hops, steps: [{slug, title, via, weight}]} with
    the edge kind/weight that led INTO each step, or None when unconnected within max_hops."""
    rows = [
        (r["src_note"], r["dst_note"], r["kind"], float(r["weight"] or 1.0))
        for r in db.q("SELECT src_note, dst_note, kind, weight FROM edges")
    ]
    path = path_in(rows, src_note, dst_note, max_hops)
    if path is None:
        return None
    meta = {r["id"]: r for r in db.q("SELECT id, slug, title FROM notes WHERE stale=0")}
    steps = []
    for nid, via, w in path:
        n = meta.get(nid)
        steps.append(
            {"slug": n["slug"] if n else None, "title": n["title"] if n else None, "via": via, "weight": w}
        )
    return {"hops": len(path) - 1, "steps": steps}


def neighborhood(note_id: int, hops: int = 1, kinds: list[str] | None = None) -> dict:
    """Subgraph around a note up to N hops as readable Markdown triplets — what an LLM gets
    instead of raw query results. kinds filters edge kinds (None = all). Internal ids never
    leave this function: the payload is slugs + titles + triplet lines with evidence quotes."""
    hops = max(1, min(int(hops), 3))
    rows = db.q(
        "SELECT e.src_note, e.dst_note, e.kind, e.weight, e.evidence,"
        " a.slug AS aslug, a.title AS atitle, b.slug AS bslug, b.title AS btitle"
        " FROM edges e JOIN notes a ON a.id=e.src_note JOIN notes b ON b.id=e.dst_note"
        " WHERE a.stale=0 AND b.stale=0"
    )
    kindset = {k.lower() for k in kinds} if kinds else None
    # filter once so the pruned kind is gone from traversal AND output
    rows = [r for r in rows if not kindset or r["kind"].lower() in kindset]
    adj: dict[int, list] = {}
    for r in rows:
        adj.setdefault(r["src_note"], []).append(r)
        adj.setdefault(r["dst_note"], []).append(r)
    depth = {note_id: 0}
    frontier = [note_id]
    for d in range(1, hops + 1):
        nxt = []
        for nid in frontier:
            for r in adj.get(nid, ()):
                other = r["dst_note"] if r["src_note"] == nid else r["src_note"]
                if other not in depth:
                    depth[other] = d
                    nxt.append(other)
        frontier = nxt
    lines = []
    seen: set[tuple] = set()
    for r in rows:
        if r["src_note"] not in depth or r["dst_note"] not in depth:
            continue
        key = (min(r["src_note"], r["dst_note"]), max(r["src_note"], r["dst_note"]), r["kind"])
        if key in seen:
            continue
        seen.add(key)
        lines.append(f"- {r['atitle']} —[{r['kind']} {float(r['weight'] or 1.0):.2f}]→ {r['btitle']}")
        ev = r["evidence"] or ""
        try:
            ev = json.loads(ev)
        except ValueError:
            ev = {}
        quotes = []
        if isinstance(ev, dict):
            for side in ("a", "b"):
                q = (ev.get(side) or {}).get("quote", "")
                if q:
                    quotes.append(f"  > {q[:160]}")
            if ev.get("quote"):
                quotes.append(f"  > {str(ev['quote'])[:160]}")
        lines.extend(quotes[:2])
    nodes = [
        {"slug": r["slug"], "title": r["title"], "hops": depth[r["id"]]}
        for r in db.q("SELECT id, slug, title FROM notes WHERE stale=0")
        if r["id"] in depth
    ]
    nodes.sort(key=lambda n: (n["hops"], n["title"]))
    return {"nodes": nodes, "triplets": "\n".join(lines), "edge_count": len(seen)}

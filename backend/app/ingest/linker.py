"""Edge computation: explicit wikilinks + semantic similarity neighbors."""

from __future__ import annotations

import re

from .. import config, db

WIKILINK = re.compile(r"\[\[([^\]]+)\]\]")


def rebuild_wikilink_edges() -> int:
    """Resolve every [[...]] in every note against titles+slugs. Returns edge count."""
    notes = db.q("SELECT id, title, slug, body_md FROM notes WHERE stale=0")
    by_title = {n["title"].lower(): n["id"] for n in notes}
    by_slug = {n["slug"].lower(): n["id"] for n in notes}
    rows: list[tuple] = []
    for n in notes:
        for m in WIKILINK.finditer(n["body_md"] or ""):
            target = m.group(1).strip().lower()
            dst = by_title.get(target) or by_slug.get(target.replace(" ", "-"))
            if dst and dst != n["id"]:
                rows.append((n["id"], dst, "wikilink", 1.0, m.group(1)))
    with db.conn() as c:
        c.execute("DELETE FROM edges WHERE kind='wikilink'")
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
    total = 0
    with db.conn() as c:
        c.execute("DELETE FROM edges WHERE kind='semantic'")
        for n in notes:
            vec_rows = c.execute("SELECT embedding FROM vec_notes WHERE rowid=?", (n["id"],)).fetchall()
            if not vec_rows:
                continue
            neighbors = c.execute(
                "SELECT rowid, distance FROM vec_notes WHERE embedding MATCH ? AND k = ? ORDER BY distance",
                (vec_rows[0]["embedding"], cfg["semantic_top_k"] + 1),
            ).fetchall()
            for nb in neighbors:
                if nb["rowid"] == n["id"]:
                    continue
                sim = 1 - float(nb["distance"])  # vec0 cosine distance
                if sim >= cfg["threshold_semantic_edge"]:
                    a, b = sorted((n["id"], nb["rowid"]))
                    c.execute(
                        "INSERT OR REPLACE INTO edges(src_note, dst_note, kind, weight, evidence)"
                        " VALUES (?,?,?,?,?)",
                        (a, b, "semantic", round(sim, 4), f"cosine {sim:.3f}"),
                    )
                    total += 1
    return total


def backlinks(note_id: int) -> list[dict]:
    return [
        dict(r)
        for r in db.q(
            "SELECT n.slug, n.title, e.kind FROM edges e JOIN notes n ON n.id=e.src_note"
            " WHERE e.dst_note=? AND n.stale=0 UNION"
            " SELECT n.slug, n.title, e.kind FROM edges e JOIN notes n ON n.id=e.dst_note"
            " WHERE e.src_note=? AND n.stale=0",
            (note_id, note_id),
        )
    ]

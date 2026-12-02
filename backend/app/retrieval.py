"""Hybrid retrieval: FTS5 + vector, merged with reciprocal rank fusion."""

from __future__ import annotations

import json

from . import config, db
from .ollama_client import embed

# classic RRF constant (Cormack et al.): damps rank gaps so one list's top hit does not
# outweigh a hit both lists agree on
RRF_K = 60

# a chunk is retrievable iff no child points at it (leaf). Parents exist only as expanded
# context for the LLM; children tile the parent and carry the vectors + FTS rows. Legacy
# rows (no children yet) are leaves, so old databases keep serving until rechunk heals them.
_LEAF = "id NOT IN (SELECT parent_id FROM chunks WHERE parent_id IS NOT NULL)"
_LEAF_FTS = "rowid NOT IN (SELECT parent_id FROM chunks WHERE parent_id IS NOT NULL)"

# English function words are noise in OR-term matching ('of' matches 'Raman spectrum of
# graphene' for any question), so they never become terms. 1-char terms are dropped too —
# 'd' matches 'the D band' — except non-ASCII ones: '谱' must still find '知识图谱' (CJK runs
# tokenize as one word, so single chars only ever match via the LIKE fallback below).
_STOP = frozenset(
    "a an and are as at be been but by for from if in into is it its no not of on or such"
    " that the their then there these they this to was will with".split()
)


async def search(
    query: str,
    tags: list[str] | None = None,
    ftype: str | None = None,
    limit: int = 20,
    expand: bool = False,
) -> list[dict]:
    """Ranked chunk hits: FTS5 and vector candidates fused with reciprocal rank fusion, then
    hydrated with note slug, file path, page, a 280-char snippet and the fused score. tags/ftype
    filter after fusion; [] when neither index matches (vectors optional). expand=True swaps
    each hit's text for its parent chunk's text — small-to-big retrieval: children match
    precisely, the LLM reads the whole parent passage (snippet stays the child)."""
    fts_ranked = _fts(query, limit * 3)
    vec_ranked = await _vec(query, limit * 3)
    scores: dict[int, float] = {}
    hits: dict[int, list[str]] = {}  # which signal lists surfaced the chunk (retrieval inspection)
    for rank, cid in enumerate(fts_ranked):
        scores[cid] = scores.get(cid, 0) + 1 / (RRF_K + rank + 1)  # rank+1: RRF ranks are 1-based
        hits.setdefault(cid, []).append("term")
    for rank, cid in enumerate(vec_ranked):
        scores[cid] = scores.get(cid, 0) + 1 / (RRF_K + rank + 1)
        hits.setdefault(cid, []).append("vector")
    if not scores:
        return []
    # keep 2x: _hydrate's status/tag/type filters drop rows, so the final trim happens after them
    top_ids = sorted(scores, key=scores.get, reverse=True)[: limit * 2]
    rows = _hydrate(top_ids, scores, hits, tags, ftype, expand)
    # one hit per parent passage (best-ranked child wins): sibling children would otherwise
    # crowd the top-k with copies of the same context block (ragflow's parent dedupe)
    seen: set[int] = set()
    out: list[dict] = []
    for r in rows:
        key = r["parent_id"] or r["chunk_id"]
        if key not in seen:
            seen.add(key)
            out.append(r)
        if len(out) == limit:
            break
    return out


def _fts(query: str, limit: int) -> list[int]:
    words = [w.replace('"', "") for w in query.split()]  # a raw " breaks FTS5 syntax
    terms = " OR ".join(
        f'"{t}"' for t in words if t and t.lower() not in _STOP and (len(t) > 1 or ord(t[0]) > 127)
    )
    if not terms:
        return []
    rows = db.q(
        f"SELECT rowid FROM chunks_fts WHERE chunks_fts MATCH ? AND {_LEAF_FTS} ORDER BY rank LIMIT ?",
        (terms, limit),
    )
    ids = [r["rowid"] for r in rows]
    if not ids:
        # unicode61 tokenizes CJK runs as single words ('知识图谱'), so a substring query like
        # '谱' can never match via FTS — fall back to a substring scan
        ids = [
            r[0]
            for r in db.q(
                f"SELECT rowid FROM chunks WHERE text LIKE ? AND {_LEAF} LIMIT ?",
                (f"%{query.strip()}%", limit),
            )
        ]
    return ids


async def _vec(query: str, limit: int) -> list[int]:
    if not db.vec_enabled():
        return []
    vecs = await embed([query], purpose="embed", subject="search", kind="query")
    if not vecs:
        return []
    floor = config.get()["threshold_vector_hit"]
    with db.conn() as c:
        rows = c.execute(
            "SELECT rowid, vec_distance_cosine(embedding, ?) AS cd FROM vec_chunks"
            f" WHERE embedding MATCH ? AND k = ? AND {_LEAF_FTS} ORDER BY distance",
            (json.dumps(vecs[0]), json.dumps(vecs[0]), limit),
        ).fetchall()
    # per-row floor before ranking (gretta ADR-020): a below-threshold row must never occupy
    # a top-k slot, so an unrelated query contributes nothing instead of the least-bad chunks
    return [r["rowid"] for r in rows if 1 - float(r["cd"]) >= floor]


def _hydrate(
    chunk_ids: list[int],
    scores: dict[int, float],
    hits: dict[int, list[str]],
    tags: list[str] | None,
    ftype: str | None,
    expand: bool = False,
) -> list[dict]:
    if not chunk_ids:
        return []
    marks = ",".join("?" * len(chunk_ids))
    params: list = list(chunk_ids)
    sql = (
        f"SELECT c.id AS chunk_id, c.text, c.parent_id, p.text AS parent_text, c.page,"
        f" n.slug AS note_slug, n.title,"
        f" f.path, f.type FROM chunks c"
        f" JOIN files f ON f.id=c.file_id"
        # the context parent when this is a child (small-to-big); NULL for legacy leaves
        f" LEFT JOIN chunks p ON p.id=c.parent_id"
        # level=0 only: a chunk hit is one row per chunk — drilled children share the file_id
        # and would multiply every hit (and every RAG context block)
        f" LEFT JOIN notes n ON n.file_id=c.file_id AND n.stale=0 AND n.level=0"
        f" WHERE c.id IN ({marks})"
        f" AND f.status='indexed'"  # stale/failed sources must not surface as citations
    )
    if ftype:
        sql += " AND f.type=?"
        params.append(ftype)
    if tags:
        sql += (
            f" AND n.id IN (SELECT nt.note_id FROM note_tags nt JOIN tags t ON t.id=nt.tag_id"
            f" WHERE t.name IN ({','.join('?' * len(tags))}) AND nt.pending=0)"
        )
        params += tags
    order = {cid: i for i, cid in enumerate(chunk_ids)}
    # SQL IN() returns table order: re-sort to the fused ranking
    rows = sorted(db.q(sql, params), key=lambda r: order.get(r["chunk_id"], 9999))
    return [
        {
            **{k: v for k, v in dict(r).items() if k != "parent_text"},
            "text": (r["parent_text"] or r["text"]) if expand else r["text"],
            "snippet": r["text"][:280],
            "score": round(scores.get(r["chunk_id"], 0), 5),
            "signals": hits.get(r["chunk_id"], []),
        }
        for r in rows
    ]

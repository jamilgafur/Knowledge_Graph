"""Normalization bridge: maps extracted claim terms onto canonical notes — the separate
DOWNSTREAM step (Wikipedia->LLM->graph talk, ch. 7-8): exact title/slug match first,
embedding similarity second, and only at/above threshold_claim_match does a claim auto-link.
Anything weaker stays in the review queue with its best suggestion. Extracted facts never
merge into the graph on their own, and an unmatchable term is kept, never dropped."""

from __future__ import annotations

import json

from . import config, db
from .ollama_client import embed

SUGGEST_FLOOR = 0.1  # below threshold but within this much: keep the candidate as a review hint


def decide(match_kind: str, sim: float, threshold: float) -> str:
    """Pure: verdict for one resolved term. 'auto' = promote the claim to an edge right away,
    'review' = leave it proposed. Exact matches are certain by the explicit-link rule (links never
    dangle); fuzzy ones must clear the calibrated bar."""
    if match_kind == "exact":
        return "auto"
    return "auto" if sim >= threshold else "review"


def candidate_index() -> dict[str, int]:
    """lowercased title and slug -> note id for every live note: the canonical vocabulary
    extracted terms are bridged to."""
    out: dict[str, int] = {}
    for r in db.q("SELECT id, title, slug FROM notes WHERE stale=0"):
        out[(r["title"] or "").lower()] = r["id"]
        out[(r["slug"] or "").lower()] = r["id"]
    return out


def match_exact(term: str, candidates: dict[str, int]) -> int | None:
    """Case-insensitive title/slug lookup (pure)."""
    return candidates.get((term or "").strip().lower())


async def match_fuzzy(terms: list[str]) -> dict[str, tuple[int | None, float]]:
    """Best live note per term by embedding similarity (term vs the stored note vectors),
    keeping hits within SUGGEST_FLOOR of the threshold or better. One embed call per batch;
    {} when embeddings are unavailable — a claim then simply stays proposed. Never raises."""
    out: dict[str, tuple[int | None, float]] = {}
    terms = [t for t in dict.fromkeys(t.strip() for t in terms if t and t.strip())]
    if not terms or not db.vec_enabled():
        return out
    try:
        vecs = await embed(terms, purpose="embed", subject="claim-term", kind="query")
    except Exception:
        return out
    if len(vecs) != len(terms):
        return out
    floor = config.get()["threshold_claim_match"] - SUGGEST_FLOOR
    with db.conn() as c:
        for term, v in zip(terms, vecs):
            row = c.execute(
                "SELECT rowid, vec_distance_cosine(embedding, ?) AS cd FROM vec_notes"
                " WHERE embedding MATCH ? AND k = 1 ORDER BY distance",
                (json.dumps(v), json.dumps(v)),
            ).fetchone()
            if row and 1 - float(row["cd"]) >= floor:
                out[term] = (row["rowid"], round(1 - float(row["cd"]), 4))
    return out


async def resolve_terms(terms: list[str]) -> dict[str, tuple[str, int | None, float]]:
    """Every term -> (match_kind, note_id, sim): 'exact' | 'fuzzy' | '' (unresolved).
    Exact first; only leftovers pay for an embedding."""
    candidates = candidate_index()
    out: dict[str, tuple[str, int | None, float]] = {}
    rest: list[str] = []
    for t in dict.fromkeys(x.strip() for x in terms if x and x.strip()):
        nid = match_exact(t, candidates)
        if nid:
            out[t] = ("exact", nid, 1.0)
        else:
            rest.append(t)
    for t, (nid, sim) in (await match_fuzzy(rest)).items():
        out[t] = ("fuzzy", nid, sim)
    return out


def promote(claim_id: int) -> bool:
    """Project a resolved claim into the graph as a typed edge (idempotent: the PK row is
    replaced). Evidence keeps the claim's provenance: source, quote, actor, match kind."""
    c = db.one("SELECT * FROM claims WHERE id=?", (claim_id,))
    if not c or not c["src_note"] or not c["dst_note"] or c["src_note"] == c["dst_note"]:
        return False
    db.run(
        "INSERT OR REPLACE INTO edges(src_note, dst_note, kind, weight, evidence, confidence, is_inferred)"
        " VALUES (?,?,?,?,?,?,0)",
        (
            c["src_note"],
            c["dst_note"],
            c["kind"],
            c["confidence"],
            json.dumps(
                {
                    "claim_id": c["id"],
                    "source": c["source"],
                    "quote": c["quote"],
                    "actor": "llm",
                    "match": c["match_kind"],
                }
            ),
            c["confidence"],
        ),
    )
    return True


def confirm(claim_id: int, src: str | None = None, dst: str | None = None) -> dict:
    """Confirm a proposed claim (review accept): optionally override either endpoint with a
    note slug/title, promote it to an edge, mark confirmed. 404/ValueError on bad input."""
    row = db.one("SELECT * FROM claims WHERE id=?", (claim_id,))
    if not row:
        raise KeyError(claim_id)
    candidates = candidate_index()
    ids = [row["src_note"], row["dst_note"]]
    for i, over in enumerate((src, dst)):
        if over:
            nid = match_exact(over, candidates)
            if not nid:
                raise ValueError(f"unknown note: {over}")
            ids[i] = nid
    if not ids[0] or not ids[1] or ids[0] == ids[1]:
        raise ValueError("claim endpoints are not resolved to two different notes")
    db.run(
        "UPDATE claims SET src_note=?, dst_note=?, status='confirmed' WHERE id=?",
        (ids[0], ids[1], claim_id),
    )
    promote(claim_id)
    return {"id": claim_id, "status": "confirmed"}


def reject(claim_id: int) -> dict:
    """Reject a proposed claim; it stays in the table (provenance) but never joins the graph."""
    if not db.run("UPDATE claims SET status='rejected' WHERE id=?", (claim_id,)):
        raise KeyError(claim_id)
    return {"id": claim_id, "status": "rejected"}


def queue(status: str = "proposed", limit: int = 100) -> list[dict]:
    """Claims with one status (default: the review queue), newest first, with endpoints
    resolved to titles where known."""
    rows = db.q(
        "SELECT c.*, a.slug AS src_slug, a.title AS src_title, b.slug AS dst_slug, b.title AS dst_title"
        " FROM claims c"
        " LEFT JOIN notes a ON a.id=c.src_note LEFT JOIN notes b ON b.id=c.dst_note"
        " WHERE c.status=? ORDER BY c.id DESC LIMIT ?",
        (status, limit),
    )
    return [dict(r) for r in rows]

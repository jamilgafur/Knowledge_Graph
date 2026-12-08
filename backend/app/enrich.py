"""Enrichment bridge: external concept layer (Wikipedia), kept separate from notes.

The talk's enrichment move (ch. 6): no single source bridges your codes to the richer concept
layer, so external material lands in its OWN layer and is bridged to canonical terms
downstream — never merged blindly. Here claim terms fetch a Wikipedia summary into
external_concepts, and app/normalize.py links them to notes (exact -> fuzzy -> review)."""

from __future__ import annotations

import httpx

from . import db, normalize

ENRICH_MAX = 20  # terms fetched per run (network-bound; the rest waits for the next run)
WIKI_SUMMARY = "https://en.wikipedia.org/api/rest_v1/page/summary/{}"
_timeout = httpx.Timeout(15.0, connect=5.0)


def terms_to_enrich(limit: int = ENRICH_MAX) -> list[str]:
    """Distinct claim terms with no external row yet, newest claims first — the terms the
    graph already reasons over are the ones worth grounding."""
    rows = db.q(
        "SELECT DISTINCT src_text AS t FROM claims"
        " WHERE src_text NOT IN (SELECT term FROM external_concepts)"
        " UNION SELECT DISTINCT dst_text AS t FROM claims"
        " WHERE dst_text NOT IN (SELECT term FROM external_concepts)"
        " LIMIT ?",
        (limit,),
    )
    return [r["t"].strip() for r in rows if r["t"].strip()]


async def fetch_summary(term: str) -> dict | None:
    """Wikipedia REST summary for a term: {extract, url}, or None (no page / offline).
    Never raises — enrichment is a nicety, not a pipeline stage."""
    title = term.replace(" ", "_")
    try:
        async with httpx.AsyncClient(timeout=_timeout) as client:
            r = await client.get(
                WIKI_SUMMARY.format(title), headers={"User-Agent": "second-brain/0.1 (local)"}
            )
            if r.status_code != 200:
                return None
            data = r.json()
            extract = (data.get("extract") or "").strip()
            if not extract:
                return None
            return {
                "extract": extract[:1200],
                "url": (data.get("content_urls") or {}).get("desktop", {}).get("page", ""),
            }
    except Exception:
        return None


async def enrich() -> dict:
    """Fetch + store + bridge up to ENRICH_MAX new terms. Each row keeps its raw text and
    source; note_id fills in when the normalizer can bridge the term. Returns counts."""
    fetched = 0
    for term in terms_to_enrich():
        res = await fetch_summary(term)
        if not res:
            continue  # no page: try nothing further this run for this term
        db.run(
            "INSERT OR IGNORE INTO external_concepts(term, source, url, summary) VALUES (?,?,?,?)",
            (term, "wikipedia", res["url"], res["extract"]),
        )
        fetched += 1
    # downstream bridging, one batch for everything unresolved
    rows = db.q("SELECT id, term FROM external_concepts WHERE note_id IS NULL")
    resolved = await normalize.resolve_terms([r["term"] for r in rows]) if rows else {}
    linked = 0
    for r in rows:
        m = resolved.get(r["term"].strip())
        if m and m[1]:
            db.run(
                "UPDATE external_concepts SET note_id=?, match_kind=? WHERE id=?",
                (m[1], m[0], r["id"]),
            )
            linked += 1
    return {"fetched": fetched, "linked": linked}


def listing(limit: int = 100) -> list[dict]:
    """External concepts with their bridged note, newest first."""
    return [
        dict(r)
        for r in db.q(
            "SELECT e.term, e.source, e.url, e.summary, e.match_kind,"
            " n.slug AS note_slug, n.title AS note_title"
            " FROM external_concepts e LEFT JOIN notes n ON n.id=e.note_id"
            " ORDER BY e.id DESC LIMIT ?",
            (limit,),
        )
    ]

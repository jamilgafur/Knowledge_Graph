"""Typed relation triples: (subject, predicate, object) claims about a note's parts.

Predicates are self-composing: the prompt feeds back the relation kinds the corpus already
uses, and the model reuses one when it fits or mints a new snake_case kind — the ontology
grows with the corpus instead of being fixed by us. Extraction runs after every drill and
writes into the CLAIMS layer (app/normalize.py): endpoints are bridged to canonical notes
downstream, and only confirmed claims become typed edges in the graph. Unmatchable claims
are kept proposed for review — an LLM claim never silently drops and never auto-merges."""

from __future__ import annotations

import json
import re

from .. import config, db
from ..audit import audit
from ..ollama_client import chat

MAX_CONTENT = 8000
MAX_TRIPLES = 12
BASE_KINDS = {"link", "similar", "related", "used-together", "guessed"}  # system-computed, not for reuse
# LLMs answer "no relation" in many costumes; none of them may become a predicate
NO_RELATION = {"null", "none", "na", "n_a", "no_relation", "norelation", "no", "related_nothing"}

PROMPT = """Extract the semantic relations between the parts of this knowledge-base note.

Note: {title}
Nodes you may connect (use these EXACT titles as subject/object):
{nodes}

Relation kinds already used in this knowledge base (reuse one if it fits, otherwise mint a
new lowercase snake_case one such as causes, depends_on, improves, contradicts, cites):
{predicates}

Content (possibly truncated):
\"\"\"
{content}
\"\"\"

Respond with ONLY a JSON array of 0 to 12 relations:
[
  {{"subject": "exact node title", "predicate": "snake_case_relation", "object": "exact node title",
    "quote": "short supporting quote", "confidence": 0.0}}
]"""


def normalize_predicate(p: str) -> str:
    """lowercase snake_case, capped at 40 chars; '' when nothing survives — including the
    many ways an LLM says "no relation" (see NO_RELATION)."""
    s = re.sub(r"[^a-z0-9]+", "_", str(p).strip().lower()).strip("_")
    s = s[:40].strip("_")
    return "" if s in NO_RELATION else s


def parse_triples(raw: str) -> list[dict]:
    """Lenient JSON extraction -> [{subject, predicate, object, quote, confidence}] (pure).
    Confidence is clamped to 0..1 (default 0.7); subject/object matching happens later in
    resolve_triples against the real node list."""
    try:
        data = json.loads(raw[raw.index("[") : raw.rindex("]") + 1])
    except (ValueError, json.JSONDecodeError):
        return []
    out = []
    for d in data if isinstance(data, list) else []:
        s, o = str(d.get("subject", "")).strip(), str(d.get("object", "")).strip()
        pred = normalize_predicate(d.get("predicate", ""))
        if not s or not o or not pred:
            continue
        try:
            conf = float(d.get("confidence", 0.7))
        except (TypeError, ValueError):
            conf = 0.7
        out.append(
            {
                "subject": s[:120],
                "predicate": pred,
                "object": o[:120],
                "quote": str(d.get("quote", ""))[:200],
                "confidence": max(0.0, min(1.0, conf)),
            }
        )
    return out[:MAX_TRIPLES]


def resolve_triples(triples: list[dict], node_ids: dict[str, int]) -> list[dict]:
    """Pure: keep only triples whose subject/object match a known node (case-insensitive
    title -> id map), drop self-loops and duplicates. Links never dangle — same rule as
    explicit links ([[...]])."""
    out, seen = [], set()
    for t in triples:
        src = node_ids.get(t["subject"].lower())
        dst = node_ids.get(t["object"].lower())
        if not src or not dst or src == dst:
            continue
        key = (src, dst, t["predicate"])
        if key in seen:
            continue
        seen.add(key)
        out.append({**t, "src": src, "dst": dst})
    return out


def known_predicates(limit: int = 20) -> list[str]:
    """Relation kinds the corpus already uses (edges + staged claims), most frequent first —
    fed back into the extraction prompt so the ontology is induced from the graph itself."""
    marks = ",".join("?" * len(BASE_KINDS))
    rows = db.q(
        f"SELECT kind, COUNT(*) AS n FROM (SELECT kind FROM edges UNION ALL SELECT kind FROM claims)"
        f" WHERE kind NOT IN ({marks}) GROUP BY kind ORDER BY n DESC, kind LIMIT ?",
        (*sorted(BASE_KINDS), limit),
    )
    return [r["kind"] for r in rows]


async def extract_and_store(slug: str) -> int:
    """Extract typed relations between a note and its drilled parts into the claims layer,
    then bridge endpoints downstream (app/normalize.py): exact matches auto-link into the
    graph, fuzzy ones auto-link above threshold_claim_match, the rest stay proposed with
    their suggestion for review. Returns the claim count. A bad LLM reply stores nothing."""
    from .. import normalize

    note = db.one("SELECT * FROM notes WHERE slug=? AND stale=0", (slug,))
    if not note:
        raise ValueError(f"unknown note: {slug}")
    children = db.q(
        "SELECT id, title, kind, summary FROM notes WHERE parent_id=? AND level=1 AND stale=0",
        (note["id"],),
    )
    node_ids = {note["title"].lower(): note["id"]}
    node_ids.update({c["title"].lower(): c["id"] for c in children})
    if len(node_ids) < 2:
        return 0  # one node: nothing to relate
    chunks = db.q(
        "SELECT text FROM chunks WHERE file_id=? AND parent_id IS NULL ORDER BY seq", (note["file_id"],)
    )  # parents tile the document; children duplicate it retrievably
    text = "\n\n".join(c["text"] for c in chunks) or (note["summary"] or "")
    nodes = "\n".join(
        [f"- {note['title']} (document)"] + [f"- {c['title']} ({c['kind'] or 'part'})" for c in children]
    )
    raw = await chat(
        PROMPT.format(
            title=note["title"],
            nodes=nodes,
            predicates=", ".join(known_predicates()) or "(none yet — mint new snake_case kinds)",
            content=text[:MAX_CONTENT],
        ),
        purpose="extract_triples",
        subject=slug,
    )
    # text-level self-loops and duplicate claims are noise; everything else is kept —
    # a claim that matches nothing stays staged instead of vanishing
    kept, seen = [], set()
    for t in parse_triples(raw):
        key = (t["subject"].lower(), t["predicate"], t["object"].lower())
        if t["subject"].lower() == t["object"].lower() or key in seen:
            continue
        seen.add(key)
        kept.append(t)
    candidates = normalize.candidate_index()
    exact_keys = {
        (t["subject"].lower(), t["predicate"], t["object"].lower()) for t in resolve_triples(kept, candidates)
    }
    pending = [
        t for t in kept if (t["subject"].lower(), t["predicate"], t["object"].lower()) not in exact_keys
    ]
    # one embed call bridges every unmatched term; below-bar hits come back as suggestions
    fuzzy = await normalize.match_fuzzy([x for t in pending for x in (t["subject"], t["object"])])
    threshold = config.get()["threshold_claim_match"]
    db.run("DELETE FROM claims WHERE source=?", (slug,))
    stored = 0
    for t in kept:
        ids = [normalize.match_exact(x, candidates) for x in (t["subject"], t["object"])]
        kinds = ["exact" if i else "" for i in ids]
        for i, term in enumerate((t["subject"], t["object"])):
            if ids[i]:
                continue
            hit = fuzzy.get(term.strip())
            if hit:
                ids[i], kinds[i] = hit[0], "fuzzy"
        if ids[0] and ids[1] and ids[0] == ids[1]:
            continue  # bridged both ends onto one note: a self-loop, not a relation
        match_kind = "" if "" in kinds else ("fuzzy" if "fuzzy" in kinds else "exact")
        verdict = "review"
        if match_kind:
            sims = [
                1.0 if k == "exact" else fuzzy.get(x.strip(), (None, 0.0))[1]
                for k, x in zip(kinds, (t["subject"], t["object"]))
            ]
            verdict = (
                "auto"
                if all(normalize.decide(k, s, threshold) == "auto" for k, s in zip(kinds, sims))
                else "review"
            )
        with db.conn() as c:
            cur = c.execute(
                "INSERT INTO claims(src_text, dst_text, kind, quote, confidence, source,"
                " src_note, dst_note, match_kind, status) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (
                    t["subject"],
                    t["object"],
                    t["predicate"],
                    t["quote"],
                    t["confidence"],
                    slug,
                    ids[0],
                    ids[1],
                    match_kind,
                    "confirmed" if verdict == "auto" else "proposed",
                ),
            )
            claim_id = cur.lastrowid
        if verdict == "auto":
            normalize.promote(claim_id)
        stored += 1
    audit("system", "triples_extracted", slug, {"claims": stored})
    return stored

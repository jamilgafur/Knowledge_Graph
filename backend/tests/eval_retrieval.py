"""Retrieval quality eval against the live data volume — the numbers every ranking change is
supposed to move. Run: make eval (read-only on the DBs; needs the Ollama the app uses).

Measures:
  - hit@1/3/5 + MRR over labeled (query -> expected text) pairs in eval_labels.json
  - off-topic leakage: labeled unrelated queries that still return hits (tests the floor)
  - --probe: top-hit cosine per class and the floor boundary that separates them

This is a measurement tool, not a gate: it grades the live corpus, so its numbers move when
the corpus does. Labels self-validate (--check-labels) to catch stale expectations.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

os.environ.setdefault("BRAIN_DATA_DIR", "/data")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

HIT_KEYS = ("title", "snippet", "path", "note_slug", "text")


def ranks_for(results: list[dict], expects: list[str]) -> int:
    """1-based rank of the first hit matching any expected substring (case-insensitive over
    title/snippet/path/note slug/the passage text), 0 when nothing matched. Grading includes
    the expanded parent text because that is what reaches the LLM (small-to-big retrieval)."""
    for i, h in enumerate(results, 1):
        blob = " ".join(str(h.get(k) or "") for k in HIT_KEYS).lower()
        if any(e.lower() in blob for e in expects):
            return i
    return 0


def metrics(ranks: list[int], ks: tuple[int, ...] = (1, 3, 5)) -> dict:
    """hit@k (a hit at rank <= k) and MRR; rank 0 is a miss and contributes nothing."""
    n = len(ranks) or 1
    out = {f"hit@{k}": round(sum(1 for r in ranks if 0 < r <= k) / n, 3) for k in ks}
    out["mrr"] = round(sum((1 / r) if r else 0 for r in ranks) / n, 3)
    return out


async def _top_cosine(query: str) -> float | None:
    """Top vector-hit cosine for a query (the floor's decision variable), None when the index
    is empty."""
    from app import db
    from app.ollama_client import embed

    v = (await embed([query], subject="eval", kind="query"))[0]
    with db.conn() as c:
        rows = c.execute(
            "SELECT vec_distance_cosine(embedding, ?) AS cd FROM vec_chunks"
            " WHERE embedding MATCH ? AND k = 1",
            (json.dumps(v), json.dumps(v)),
        ).fetchall()
    return 1 - float(rows[0]["cd"]) if rows else None


async def main(argv: list[str]) -> int:
    """Score the live corpus against eval_labels.json and print the report.
    --check-labels only validates expectations (exit 1 when stale); --probe adds the
    top-hit cosine boundary used to tune threshold_vector_hit."""
    from app import config, db, identity
    from app.retrieval import search

    config.load()
    db.init()
    identity.current_user.set("default")
    labels = json.loads((Path(__file__).parent / "eval_labels.json").read_text())
    on, off = labels["on_topic"], labels["off_topic"]

    corpus = " \n".join(r["text"].lower() for r in db.q("SELECT text FROM chunks"))
    stale = [(lbl["query"], e) for lbl in on for e in lbl["expect"] if e.lower() not in corpus]
    if "--check-labels" in argv:
        for q, e in stale:
            print(f"STALE LABEL: expect {e!r} (query {q!r}) is not in any chunk text")
        print(f"{len(on) - len(stale)} label-expectations verified against the corpus, {len(stale)} stale")
        return 1 if stale else 0

    ranks, misses = [], []
    for lbl in on:
        # expand=True: grade the parent passage chat would read, not just the child snippet
        r = ranks_for(await search(lbl["query"], limit=10, expand=True), lbl["expect"])
        ranks.append(r)
        if not r:
            misses.append(lbl["query"])
    leaks = []
    for q in off:
        if await search(q, limit=10):
            leaks.append(q)

    print(f"on-topic: {len(on)} labels")
    print("  " + "  ".join(f"{k} {v}" for k, v in metrics(ranks).items()))
    for q in misses:
        print(f"  MISS  {q}")
    for q, e in stale:
        print(f"  STALE expect {e!r} (query {q!r})")
    print(f"off-topic leakage: {len(leaks)}/{len(off)} unrelated queries still returned hits")
    for q in leaks:
        print(f"  LEAK  {q}")

    if "--probe" in argv:
        on_c = [c for c in (await asyncio.gather(*(_top_cosine(l["query"]) for l in on))) if c]
        off_c = [c for c in (await asyncio.gather(*(_top_cosine(q) for q in off))) if c]
        lo, hi = min(on_c), max(off_c)
        print(f"probe top-hit cosine: on-topic min {lo:.4f} | off-topic max {hi:.4f}")
        print(
            f"  floor boundary sits between them: {hi:.3f} < threshold < {lo:.3f}"
            if hi < lo
            else f"  classes OVERLAP by {hi - lo:.4f}: no clean floor exists at top-1 on this corpus"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main(sys.argv[1:])))

"""Reverse-pattern discovery: recurring multi-hop claim chains across documents.

The talk's core move (walk backwards, look for combinations that keep recurring) applied to
this graph: confirmed claims form chains subject -k1-> mid -k2-> object, and a chain shape
that shows up in several independent documents is a pattern worth surfacing — a weak signal
no single document states. Pure graph mining: no LLM calls. The patterns table is rewritten
wholesale by refresh(), so a pattern dies when its support does."""

from __future__ import annotations

import json
from collections import defaultdict

from . import db

MIN_SUPPORT = 2  # a chain seen in one document is a fact; in several, a pattern
MAX_PATTERNS = 50


def mine_patterns(claims: list[tuple[int, int, str, str]], min_support: int = MIN_SUPPORT) -> list[dict]:
    """Pure: 2-hop claim chains ranked by support. claims = (src_note, dst_note, kind, source)
    over confirmed claims only. A chain is (kind1, kind2) through a shared middle note; its
    support is the number of DISTINCT source documents both links were extracted from.
    Returns [{key, label, support, examples}] best-first, capped at MAX_PATTERNS."""
    in_by_mid: dict[int, list[tuple[str, str]]] = defaultdict(list)  # mid -> [(kind, source)]
    out_by_mid: dict[int, list[tuple[str, str]]] = defaultdict(list)
    for src, dst, kind, source in claims:
        out_by_mid[src].append((kind, source))
        in_by_mid[dst].append((kind, source))
    support: dict[tuple[str, str], set[str]] = defaultdict(set)
    for mid in in_by_mid.keys() & out_by_mid.keys():
        for k1, s1 in in_by_mid[mid]:
            for k2, s2 in out_by_mid[mid]:
                # one document exhibits the chain when IT contributed both links
                if k1 != k2 and s1 == s2:
                    support[(k1, k2)].add(s1)
    out = []
    for (k1, k2), srcs in sorted(support.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        if len(srcs) < min_support:
            continue
        out.append(
            {
                "key": f"{k1}>{k2}",
                "label": f"{k1} then {k2}",
                "support": len(srcs),
                "examples": sorted(srcs)[:8],
            }
        )
        if len(out) >= MAX_PATTERNS:
            break
    return out


def refresh() -> dict:
    """Rewrite the patterns table from confirmed claims (wholesale, like the community
    layer). Returns counts for the audit trail."""
    rows = db.q(
        "SELECT src_note, dst_note, kind, source FROM claims"
        " WHERE status='confirmed' AND src_note IS NOT NULL AND dst_note IS NOT NULL"
    )
    found = mine_patterns([(r["src_note"], r["dst_note"], r["kind"], r["source"]) for r in rows])
    with db.conn() as c:
        c.execute("DELETE FROM patterns")
        c.executemany(
            "INSERT INTO patterns(key, label, support, examples_json) VALUES (?,?,?,?)",
            [(p["key"], p["label"], p["support"], json.dumps(p["examples"])) for p in found],
        )
    return {"patterns": len(found)}


def listing() -> list[dict]:
    """Stored patterns, strongest first, examples parsed back."""
    return [
        {**dict(r), "examples": json.loads(r["examples_json"] or "[]")}
        for r in db.q("SELECT key, label, support, examples_json FROM patterns ORDER BY support DESC")
    ]

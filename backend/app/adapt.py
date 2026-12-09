"""Usage-driven self-evolution: the graph grows and adapts to how it is used.

Content ingestion grows the graph from new information (drill + link rebuild). This
module is the other half of the loop: engagement signals — searches, note reads, chat
citations, MCP reads — accumulate in the ``signals`` table, and :func:`adapt` turns
them into ``usage`` edges between notes people keep engaging with *together*.

The mapping is deliberately simple and deterministic (signals in, edges out):

- notes repeatedly surfaced by the same search query or cited in the same chat form a
  co-engaged pair; two shared events (a search call or chat turn) are required before an
  edge appears (one co-occurrence is noise);
- edge weight is a saturating function of the recency-decayed co-engagement score, so
  fresh attention outweighs old;
- every ``adapt()`` rebuilds ``usage`` edges wholesale from the signals currently in
  the window — edges whose attention went quiet disappear again. The graph forgets.

``adapt()`` runs on the periodic ``evolve`` job and via ``POST /api/graph/evolve``.
"""

from __future__ import annotations

import json
import re
import uuid
from collections import defaultdict
from datetime import datetime, timedelta, timezone

from . import db

KINDS = {"view": 1.0, "search_hit": 1.0, "cite": 2.0}  # a citation is stronger attention
WINDOW_DAYS = 30  # signals older than this stop shaping the graph
HALF_LIFE_DAYS = 7  # attention halves this fast
MIN_CO = 2  # shared events required before a pair becomes an edge
MAX_EDGES = 200  # cap: usage edges never crowd out content edges
MAX_NOTES_PER_EVENT = 20  # search's default limit; beyond this co-engagement is noise, not signal


def record(kind: str, slugs: list[str], session: str = "", query: str = "") -> int:
    """Log one engagement event per note slug. Returns rows written.

    ``session`` groups events that belong together — the normalized search query, or a
    chat session id — and is what :func:`adapt` uses to find co-engaged pairs. Views
    with no session only count toward per-note interest. Unknown slugs are skipped.
    """
    if kind not in KINDS:
        raise ValueError(f"unknown signal kind {kind!r}; expected one of {sorted(KINDS)}")
    slugs = [s for s in dict.fromkeys(slugs) if s]  # dedupe, keep order
    if not slugs:
        return 0
    marks = ",".join("?" * len(slugs))
    with db.conn() as c:
        ids = [r["id"] for r in c.execute(f"SELECT id FROM notes WHERE slug IN ({marks})", slugs)]
        if not ids:
            return 0
        now = datetime.now(timezone.utc).isoformat(sep=" ", timespec="seconds")
        ev = uuid.uuid4().hex[:12]
        c.executemany(
            "INSERT INTO signals(kind, note_id, query, session, event, created_at) VALUES (?,?,?,?,?,?)",
            [(kind, nid, query[:200], session[:200], ev, now) for nid in ids],
        )
    return len(ids)


def adapt(window_days: int = WINDOW_DAYS, half_life_days: int = HALF_LIFE_DAYS) -> dict:
    """Rebuild ``usage`` edges from recent signals; prune signals and edges that went stale.

    Deterministic: the resulting ``usage`` edges are a pure function of the signals in
    the window, so running it twice changes nothing and a crashed run self-heals.
    Returns counts for the audit trail.
    """
    now = datetime.now(timezone.utc)
    cutoff = (now - timedelta(days=window_days)).isoformat(sep=" ", timespec="seconds")
    dead = (now - timedelta(days=2 * window_days)).isoformat(sep=" ", timespec="seconds")

    def decay(ts: str) -> float:
        try:
            age = (now - datetime.fromisoformat(ts)).total_seconds() / 86400
        except ValueError:
            return 0.0
        return 0.5 ** (max(age, 0.0) / half_life_days)

    with db.conn() as c:
        pruned = c.execute(
            "DELETE FROM signals WHERE created_at < ? OR note_id NOT IN (SELECT id FROM notes)", (dead,)
        ).rowcount

        rows = c.execute(
            "SELECT s.kind, s.note_id, s.query, s.session, s.event, s.created_at FROM signals s"
            " JOIN notes n ON n.id = s.note_id WHERE s.created_at >= ?",
            (cutoff,),
        ).fetchall()

        # per-note interest: decayed engagement, weighted by signal kind
        interest: dict[int, float] = defaultdict(float)
        for r in rows:
            interest[r["note_id"]] += KINDS[r["kind"]] * decay(r["created_at"])

        # co-engagement: notes touched in the same event (one search call or chat turn
        # shares its session key + timestamp). Two shared events are required before a
        # pair becomes an edge — one co-occurrence is noise.
        events: dict[tuple[str, str], dict] = {}
        for r in rows:
            if not r["session"]:
                continue
            e = events.setdefault((r["session"], r["event"] or r["created_at"]), {"age": 0.0, "notes": set()})
            e["age"] = max(e["age"], decay(r["created_at"]))
            e["notes"].add(r["note_id"])
        pairs: dict[tuple[int, int], dict] = {}
        for (q, _), e in events.items():
            # bounded pair expansion: the 20 lowest-id notes per event, so one huge result
            # set can never make this quadratic blow up (real events carry <= search's limit)
            ns = sorted(e["notes"])[:MAX_NOTES_PER_EVENT]
            for i in range(len(ns)):
                for j in range(i + 1, len(ns)):
                    p = pairs.setdefault((ns[i], ns[j]), {"score": 0.0, "events": 0, "queries": []})
                    p["score"] += e["age"]
                    p["events"] += 1
                    if len(p["queries"]) < 5 and len(q) <= 80:
                        p["queries"].append(q)

        keep = sorted(
            ((k, p) for k, p in pairs.items() if p["events"] >= MIN_CO),
            key=lambda kp: kp[1]["score"],
            reverse=True,
        )[:MAX_EDGES]

        c.execute("DELETE FROM edges WHERE kind='used-together'")
        for (a, b), p in keep:
            c.execute(
                "INSERT INTO edges(src_note, dst_note, kind, weight, evidence) VALUES (?,?,?,?,?)",
                (
                    a,
                    b,
                    "used-together",
                    round(p["score"] / (p["score"] + 2.0), 4),
                    json.dumps(p, default=list),
                ),
            )

    return {
        "signals": len(rows),
        "signals_pruned": pruned,
        "engaged_notes": len(interest),
        "pairs": len(pairs),
        "usage_edges": len(keep),
    }


def interest(limit: int = 10) -> dict:
    """What the corpus is being used for right now: top notes by decayed engagement and
    the queries pulling them up. Consumed by the domain map (``domain_overview``)."""
    now = datetime.now(timezone.utc)
    cutoff = (now - timedelta(days=WINDOW_DAYS)).isoformat(sep=" ", timespec="seconds")
    with db.conn() as c:
        rows = c.execute(
            "SELECT s.kind, s.note_id, s.query, s.created_at FROM signals s"
            " JOIN notes n ON n.id=s.note_id WHERE s.created_at >= ?",
            (cutoff,),
        ).fetchall()
        score: dict[int, float] = defaultdict(float)
        counts: dict[int, dict] = defaultdict(lambda: {"view": 0, "search_hit": 0, "cite": 0})
        queries: dict[str, float] = defaultdict(float)
        for r in rows:
            age = (now - datetime.fromisoformat(r["created_at"])).total_seconds() / 86400
            w = KINDS[r["kind"]] * 0.5 ** (max(age, 0.0) / HALF_LIFE_DAYS)
            score[r["note_id"]] += w
            counts[r["note_id"]][r["kind"]] += 1
            if r["query"]:
                queries[norm_query(r["query"])] += w  # display the session key: one row per query
        top_ids = sorted(score, key=score.get, reverse=True)[:limit]
        notes = []
        if top_ids:
            marks = ",".join("?" * len(top_ids))
            meta = {
                r["id"]: r
                for r in c.execute(f"SELECT id, slug, title, kind FROM notes WHERE id IN ({marks})", top_ids)
            }
            for nid in top_ids:
                m = meta.get(nid)
                if m:
                    notes.append(
                        {
                            "slug": m["slug"],
                            "title": m["title"],
                            "kind": m["kind"],
                            "score": round(score[nid], 3),
                            **counts[nid],
                        }
                    )
    return {
        "notes": notes,
        "queries": [
            {"query": q, "score": round(s, 3)}
            for q, s in sorted(queries.items(), key=lambda kv: -kv[1])[:limit]
        ],
    }


def norm_query(query: str) -> str:
    """Session key for a search: case- and whitespace-insensitive so 'Graphene synthesis'
    and 'graphene  synthesis' count as the same shared context."""
    return re.sub(r"\s+", " ", query.strip().lower())[:200]

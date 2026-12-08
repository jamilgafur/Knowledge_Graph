"""Asynchronous consolidation — the slow self-evolution loop.

The 10-minute evolve pass stays deterministic and cheap (edge rebuilds + usage decay). This
module runs the LLM-heavy work on a daily job: community detection + summaries (the global
abstraction layer an LLM reasons over) and link prediction (implicit edges between
structurally close notes, flagged ``is_inferred=1`` and rewritten wholesale, so a bad guess
dies with the next run). Inspiration: consolidation during idle windows, like sleep.
"""

from __future__ import annotations

import itertools
import json
import math
from collections import defaultdict

from . import db
from . import enrich as enrichmod
from .audit import audit
from .ingest.triples import normalize_predicate
from .ollama_client import chat

MAX_SUMMARIES = 8  # LLM calls per run; smaller clusters get a deterministic title fallback
MAX_CANDIDATES = 20  # link-prediction pairs judged per run (one batched LLM call)
MIN_COMMUNITY = 2  # clusters below this size are noise, not a theme

SUMMARY_PROMPT = """These notes form one cluster in a knowledge graph. Give the cluster a short
label (3-6 words) and a 1-2 sentence summary of their shared theme.

Notes:
{notes}

Respond with ONLY a JSON object: {{"label": "...", "summary": "..."}}"""

JUDGE_PROMPT = """You are judging candidate links in a knowledge graph. Each candidate is a pair
of notes that share neighbors but have no direct edge yet. Decide for each whether there is a
REAL relationship worth recording; reject thematic coincidences.

Candidates:
{candidates}

Respond with ONLY a JSON array; for each candidate give its index, the relation in lowercase
snake_case (null when the link is noise), and a one-sentence reason:
[{{"i": 0, "relation": "depends_on", "reason": "..."}}]"""


# ---------- pure graph cores ----------


def detect_communities(edge_rows: list[tuple[int, int, float]], min_weight: float = 0.0) -> dict[int, int]:
    """Label propagation over an undirected weighted edge list (pure): every node takes the
    label with the strongest total link weight among its neighbors, iterating in sorted
    (deterministic) order until stable (max 20 passes). Edges below min_weight are ignored —
    the same graph at different weight floors yields the coarse/fine community levels.
    Returns node -> community key (the smallest node id of its cluster)."""
    adj: dict[int, dict[int, float]] = defaultdict(lambda: defaultdict(float))
    nodes: set[int] = set()
    for a, b, w in edge_rows:
        if a == b or float(w or 1.0) < min_weight:
            continue
        adj[a][b] += max(0.0, float(w or 1.0))
        adj[b][a] += max(0.0, float(w or 1.0))
        nodes.update((a, b))
    label = {n: n for n in nodes}
    for _ in range(20):
        changed = False
        for n in sorted(nodes):
            tally: dict[int, float] = defaultdict(float)
            for nb, w in adj[n].items():
                tally[label[nb]] += w
            if tally:
                # strongest label wins; smallest label breaks ties for determinism
                best = max(tally, key=lambda l: (tally[l], -l))
                if label[n] != best:
                    label[n] = best
                    changed = True
        if not changed:
            break
    groups: dict[int, list[int]] = defaultdict(list)
    for n, l in label.items():
        groups[l].append(n)
    return {n: min(members) for members in groups.values() for n in members}


def adamic_adar(
    edge_rows: list[tuple[int, int, float]], top_k: int = 20, min_common: int = 2
) -> list[tuple[int, int, float, list[int]]]:
    """Pure: candidate missing links — node pairs with >= min_common shared neighbors and no
    direct edge, ranked by Adamic-Adar (rare shared neighbors count more).
    Returns [(a, b, score, shared_neighbors)] best-first, capped at top_k."""
    nbrs: dict[int, set[int]] = defaultdict(set)
    linked: set[tuple[int, int]] = set()
    for a, b, _w in edge_rows:
        if a == b:
            continue
        nbrs[a].add(b)
        nbrs[b].add(a)
        linked.add((min(a, b), max(a, b)))
    score: dict[tuple[int, int], float] = defaultdict(float)
    shared: dict[tuple[int, int], list[int]] = defaultdict(list)
    for u, nbs in nbrs.items():
        if len(nbs) < max(2, min_common):
            continue
        s = 1.0 / math.log(len(nbs))
        for v, w in itertools.combinations(sorted(nbs), 2):
            if (v, w) in linked:
                continue
            score[(v, w)] += s
            shared[(v, w)].append(u)
    out = sorted(score.items(), key=lambda kv: (-kv[1], kv[0]))
    return [(a, b, round(s, 4), sorted(shared[(a, b)])) for (a, b), s in out[:top_k]]


# ---------- DB + LLM wrappers ----------


def _load_edges() -> list[tuple[int, int, float]]:
    return [
        (r["src_note"], r["dst_note"], float(r["weight"] or 1.0))
        for r in db.q("SELECT src_note, dst_note, weight FROM edges")
    ]


STRONG_WEIGHT = 0.8  # "fine" level keeps only strong links; below it the coarse level merges on


async def rebuild_communities() -> dict:
    """Cluster the graph at two weight resolutions and rewrite the community layer wholesale
    (communities table): level 0 over every edge (coarse themes), level 1 over strong links
    only (fine sub-themes). Up to MAX_SUMMARIES clusters across both levels get an LLM
    label/summary (coarse first — it is what global questions need); the rest fall back to
    member titles so the layer is always present. Returns counts for the audit trail."""
    meta = {r["id"]: r for r in db.q("SELECT id, slug, title, summary FROM notes WHERE stale=0")}
    edges = _load_edges()
    rows, summarized = [], 0
    for level, min_weight in ((0, 0.0), (1, STRONG_WEIGHT)):
        groups: dict[int, list[int]] = defaultdict(list)
        for n, key in detect_communities(edges, min_weight).items():
            groups[key].append(n)
        clusters = sorted(
            (sorted(members) for members in groups.values() if len(members) >= MIN_COMMUNITY),
            key=lambda m: (-len(m), m[0]),
        )
        for members in clusters:
            mids = [m for m in members if m in meta]
            if len(mids) < MIN_COMMUNITY:
                continue
            notes = "\n".join(f"- {meta[m]['title']}: {(meta[m]['summary'] or '')[:160]}" for m in mids)
            label, summary = " + ".join(meta[m]["title"] for m in mids[:2])[:80], ""
            if summarized < MAX_SUMMARIES:
                try:
                    raw = await chat(
                        SUMMARY_PROMPT.format(notes=notes),
                        purpose="community_summary",
                        subject=str(mids[0]),
                    )
                    data = json.loads(raw[raw.index("{") : raw.rindex("}") + 1])
                    label = str(data.get("label") or label)[:80]
                    summary = str(data.get("summary") or "")[:400]
                    summarized += 1
                except Exception:  # degraded summary beats no summary; keep the fallback
                    pass
            rows.append(
                (
                    f"{level}:{mids[0]}",  # key includes the level: both levels may pick the same root
                    label,
                    summary,
                    json.dumps([meta[m]["slug"] for m in mids]),
                    len(mids),
                    level,
                )
            )
    with db.conn() as c:
        c.execute("DELETE FROM communities")
        c.executemany(
            "INSERT INTO communities(key, label, summary, members_json, size, level)"
            " VALUES (?,?,?,?,?,?)",
            rows,
        )
    return {"communities": len(rows), "summarized": summarized}


async def predict_links() -> dict:
    """Link prediction: Adamic-Adar candidates -> one batched LLM judge -> 'inferred' edges.
    Inferred edges are rewritten wholesale each run, so an over-eager guess never persists
    past the next consolidation — but the old set is deleted only together with the new
    writes (a judge failure must not erase the previous guesses), and a guess never clobbers
    a relation an LLM actually read from a source. Returns counts for the audit trail."""
    candidates = adamic_adar(_load_edges(), top_k=MAX_CANDIDATES)
    if not candidates:
        with db.conn() as c:
            c.execute("DELETE FROM edges WHERE kind='inferred' OR is_inferred=1")
        return {"candidates": 0, "inferred_edges": 0}
    meta = {r["id"]: (r["title"], r["slug"]) for r in db.q("SELECT id, title, slug FROM notes WHERE stale=0")}
    lines = [
        f"[{i}] {meta.get(a, ('?',))[0]}  ~  {meta.get(b, ('?',))[0]} | shared: "
        + ", ".join(meta.get(u, ("?",))[0] for u in shared[:5])
        + f" | score: {score}"
        for i, (a, b, score, shared) in enumerate(candidates)
    ]
    raw = await chat(
        JUDGE_PROMPT.format(candidates="\n".join(lines)), purpose="link_prediction", subject="graph"
    )
    try:
        verdicts = json.loads(raw[raw.index("[") : raw.rindex("]") + 1])
    except (ValueError, json.JSONDecodeError):
        verdicts = []
    max_score = max(s for _, _, s, _ in candidates) or 1.0
    written = 0
    with db.conn() as c:
        # swap old guesses for new ones in ONE transaction: either both happen or neither
        c.execute("DELETE FROM edges WHERE kind='inferred' OR is_inferred=1")
        for v in verdicts if isinstance(verdicts, list) else []:
            try:
                i = int(v.get("i"))
            except (TypeError, ValueError):
                continue
            if not 0 <= i < len(candidates):  # a negative index would silently pick the wrong pair
                continue
            a, b, score, shared = candidates[i]
            rel = normalize_predicate(v.get("relation") or "")
            if not rel:
                continue  # judged noise
            conf = round(0.5 + 0.3 * (score / max_score), 3)
            # upsert that only overwrites its own guesses: a relation read from a source
            # (typed triple) wins over a guess even when a scan promotes one mid-run
            c.execute(
                "INSERT INTO edges"
                "(src_note, dst_note, kind, weight, evidence, confidence, is_inferred)"
                " VALUES (?,?,?,?,?,?,1)"
                " ON CONFLICT(src_note, dst_note, kind) DO UPDATE SET"
                "  weight=excluded.weight, evidence=excluded.evidence,"
                "  confidence=excluded.confidence, is_inferred=1"
                " WHERE edges.is_inferred=1",
                (
                    a,
                    b,
                    rel,
                    conf,
                    json.dumps(
                        {
                            "inferred": True,
                            "shared": [meta.get(u, ("?",))[0] for u in shared[:5]],
                            "rationale": str(v.get("reason", ""))[:300],
                            "judge": "llm",
                        }
                    ),
                    conf,
                ),
            )
            written += 1
    return {"candidates": len(candidates), "inferred_edges": written}


async def run(job) -> None:
    """One consolidation pass: the community layer first (it survives even when link
    prediction fails), then inferred links. Counts land in the audit trail."""
    job.progress(0.1, "detecting communities")
    comm = await rebuild_communities()
    job.progress(0.6, "predicting links")
    links = await predict_links()
    job.progress(0.85, "enriching concepts")
    enr = await enrichmod.enrich()  # external concept layer (Wikipedia) — network, never fatal
    audit("system", "consolidate", "", {**comm, **links, **enr})
    job.progress(
        1.0, f"consolidated: {comm['communities']} communities, {links['inferred_edges']} inferred links"
    )

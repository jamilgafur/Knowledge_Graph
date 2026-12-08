#!/usr/bin/env python3
"""LLM harness benchmark: the service's real call shapes against the local ollama models.

A fixed set of tasks, one per LLM/embedding call site in the app (prompt shapes frozen
from app/ingest/notes.py, ingest/triples.py, querylib.py, chat.py, consolidate.py, tags.py):
six generation tasks on the chat model and two embedding workloads on the embed model
(query prefix vs the EMBED_BATCH=32 document batch). Each task runs one warm-up plus
three measured runs at temperature 0; generation tasks also check that the reply parses
the way the pipeline expects (JSON object/array), because a model that answers slowly
but unparseably still breaks ingest.

    python scripts/bench_llm.py           # or: make bench-llm (runs on the docker network)

The table is markdown — paste it into the README when the numbers move.
"""

from __future__ import annotations

import json
import os
import statistics
import time
import urllib.request

URL = os.environ.get("OLLAMA_URL", "http://ollama:11434").rstrip("/")
CHAT = os.environ.get("BENCH_CHAT_MODEL", "llama3.1:8b")
EMBED = os.environ.get("BENCH_EMBED_MODEL", "nomic-embed-text")
RUNS = 3

DOC = """Key-value caching is the standard speedup for autoregressive transformer decoders:
the attention keys and values of past tokens are computed once and reused, so each new
token costs one attention step instead of re-reading the whole prefix. The cache grows
linearly with context length, which makes long conversations and long retrieved passages
expensive in GPU memory. Three families of techniques attack that cost. Quantization
shrinks each cached vector (8-bit or 4-bit KV caches) at a small quality risk. Eviction
and paging keep only the entries that matter — recent tokens, attention sinks, or pages
chosen by a learned scorer — and can drop most of a long prefix with little degradation.
Sharing and reuse avoid recompute across beams, sessions, or speculative draft passes;
prefix caching is the common case, where a shared system prompt or a shared retrieved
document is computed once and reused by every request. The trade-offs are measurable:
memory footprint, decode latency, and task accuracy should be reported together, because
a cache policy that wins latency by dropping the wrong pages loses the answer."""

TAGS_DOC = "A brief on transformer KV-cache reuse: quantized caches, eviction policies, prefix sharing."


def post(path: str, payload: dict) -> dict:
    req = urllib.request.Request(
        URL + path,
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=600) as r:
        return json.load(r)


def gen(prompt: str) -> dict:
    return post("/api/generate", {"model": CHAT, "prompt": prompt, "stream": False,
                                  "options": {"temperature": 0}})


def _json_ok(reply: str, array: bool = False) -> bool:
    """The reply parses the way the pipeline's parsers expect: a JSON object/array somewhere
    in the text (the real parsers also tolerate prose around the block)."""
    s, e = (reply.find("["), reply.rfind("]")) if array else (reply.find("{"), reply.rfind("}"))
    try:
        json.loads(reply[s : e + 1])
        return s >= 0
    except Exception:
        return False


# one task per LLM call site: (name, prompt, kind) — kind object|array|text for the check
TASKS = [
    ("note_summary", f"""You are building a personal knowledge base (Obsidian-style) from documents.

Document title: KV Cache Reuse in Transformer Decoders
Existing note titles you may link to: Attention Is All You Need, Retrieval Evaluation Plan

Document content (possibly truncated):
\"\"\"
{DOC}
\"\"\"

Respond with ONLY a JSON object, no prose:
{{
  "title": "short specific title",
  "summary": "2-3 sentence summary",
  "key_points": ["point 1", "point 2", "point 3"],
  "wikilinks": ["exact titles from the provided list that this document relates to"],
  "suggested_tags": ["2-4 lowercase tags describing this document"]
}}""", "object"),
    ("triples", f"""Extract factual relations from this document section as a JSON array.

Document: KV Cache Reuse in Transformer Decoders
Known note titles: KV Cache Reuse in Transformer Decoders, Attention Is All You Need

\"\"\"
{DOC[:1200]}
\"\"\"

Respond with ONLY a JSON array, no prose: [{{"subject": "...", "predicate": "...",
"object": "...", "quote": "verbatim supporting span"}}]""", "array"),
    ("planner", """You pick query templates for a question against a personal knowledge graph.

Available templates (name: role):
- find_path: shortest relation path between two notes. params: src, dst (note titles)
- neighborhood: notes around one note. params: note, hops (1-3)
- backlinks: what links to a note. params: note
- search: free text passage search. params: query (required)
- communities: theme clusters with summaries. params: level (0 coarse, 1 fine)

Question: what are the main themes across the corpus and how do they connect?

Pick 1 to 3 template calls whose combined results answer the question. Fill only the
listed params.

Respond with ONLY a JSON object: {"steps": [{"template": "...", "params": {...}}]}""", "object"),
    ("chat_answer", f"""Answer using ONLY the context. Cite sources as [1], [2].

[1] KV Cache Reuse in Transformer Decoders
\"\"\"
{DOC[:900]}
\"\"\"

Question: how does prefix caching reduce decode cost, and what does it risk?""", "text"),
    ("community_summary", """These notes form one cluster in a knowledge graph. Write a two-sentence
summary of the shared theme and a short label.

Notes:
- KV Cache Reuse in Transformer Decoders
- Attention Is All You Need
- Retrieval Evaluation Plan
- Benchmarks and Evaluation Harness

Respond with ONLY a JSON object: {"label": "...", "summary": "..."}""", "object"),
    ("tag_check", f"""Tag: kv-cache — notes about transformer key-value cache reuse and memory.

Note summary: {TAGS_DOC}

Respond with ONLY a JSON object: {{"keep": true, "reason": "..."}}""", "object"),
]

EMBED_TASKS = [
    ("embed_query (1)", ["search_query: how does prefix caching cut decode cost?"]),
    ("embed_batch (32)", [f"search_document: {DOC[i * 80 : i * 80 + 120]}" for i in range(32)]),
]


def bench_gen(name: str, prompt: str, kind: str) -> tuple:
    gen(prompt)  # warm-up: loads the model, fills the prompt cache
    lat, tin, tout, tps, ok = [], 0, 0, 0.0, 0
    for _ in range(RUNS):
        t0 = time.time()
        r = gen(prompt)
        lat.append(time.time() - t0)
        tin, tout = r.get("prompt_eval_count", 0), r.get("eval_count", 0)
        d = r.get("eval_duration", 0) or 1
        tps = tout * 1e9 / d
        ok += 1 if (kind == "text" and r.get("response", "").strip()
                    or kind != "text" and _json_ok(r.get("response", ""), kind == "array")) else 0
    return (name, CHAT, statistics.median(lat), tin, tout, tps, f"{ok}/{RUNS}")


def bench_embed(name: str, texts: list[str]) -> tuple:
    post("/api/embed", {"model": EMBED, "input": texts})
    lat = []
    n = 0
    for _ in range(RUNS):
        t0 = time.time()
        r = post("/api/embed", {"model": EMBED, "input": texts})
        lat.append(time.time() - t0)
        n = len(r.get("embeddings", []))
    per = n / statistics.median(lat)
    return (name, EMBED, statistics.median(lat), "-", n, per, "texts/s")


def main() -> None:
    print(f"models: {CHAT} + {EMBED} at {URL}  (warm-up + {RUNS} runs, temperature 0)\n")
    print("| task | model | median s | tok in | tok out | tok/s | json ok |")
    print("|---|---|---|---|---|---|---|")
    for name, prompt, kind in TASKS:
        _, _, med, tin, tout, tps, ok = bench_gen(name, prompt, kind)
        print(f"| {name} | {CHAT} | {med:.2f} | {tin} | {tout} | {tps:.1f} | {ok} |")
    for name, texts in EMBED_TASKS:
        _, _, med, tin, n, per, unit = bench_embed(name, texts)
        print(f"| {name} | {EMBED} | {med:.2f} | {tin} | {n} | {per:.0f} {unit} | - |")


if __name__ == "__main__":
    main()

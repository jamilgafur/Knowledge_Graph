# Roadmap

What's next, roughly ordered by priority. Anything here is a *plan*, not a promise —
file an issue (or a PR) to change the order.

## Near term
- **Organize UI** — the propose/apply/reject API exists; surface it in a page so the
  feature is discoverable.
- **Snippet context in search results** — show the matching part of a chunk, not just its start.
- **Audit export filters** — let the export button honor the actor/action filters.
- **Retag storm guard** — manually tagging one note shouldn't trigger a corpus-wide LLM job.

## Medium term
- **int8 embedding quantization** — ~4x smaller vector store, 2–4x faster KNN
  (needs a sqlite-vec schema migration; deferred until corpus scale demands it).
- **Server-side graph LOD** — for very large corpora, send top-degree nodes + clusters
  instead of the full graph.
- **Deeper drill** — level-2 "sub-ideas" (the schema already supports the hierarchy).
- **OCR tuning per document class** — adaptive page segmentation for messy scans.

## Explicitly out of scope (for now)
- Multi-user / authentication — single-operator by design (see SECURITY.md threat model).
- Cloud sync / telemetry — the local-first contract is the product.
- Moving files inside the source folder — read-only is a hard rule; "organize" copies.

Want something here prioritized differently? Open an issue with a use case.

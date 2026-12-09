# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added
- Interactive knowledge-graph visualization (Map → "Graph" tab): a hand-rolled force canvas
  (no viz dependency) with pan/zoom, draggable nodes, hover-to-spotlight neighborhoods, and
  hairball-taming controls — edge-kind toggles, a degree floor, title highlight, re-layout —
  colored by community, badged by validation verdict, click-through to the note or its
  neighborhood view.
- Vision embeddings for pictures: the default embed model is now multimodal
  (`embeddinggemma-2:440m`, one 768-dim space for text and images). Image files ride their
  pixels into `/api/embed` as `{"text":…, "image":…}` entries at ingest and at every
  re-embed, so a text query finds an image by what it shows. Text-only embed models keep
  working (they see the OCR text). Document task prefixes support EmbeddingGemma-style
  `title: {title} | text: {text}` templates alongside the old plain prefixes.
- Refinement phase (`app/refine.py`): every synthesized note is validated by the chat model
  against the source text it came from (unsupported / contradicted / wrong-number / vague
  issues) and stamped `validated | questionable | refuted`. A refined summary keeping only
  source-supported statements is staged until the user applies it. Runs after ingest
  (`refine_on_ingest`, on by default), backfills via `POST /api/refine`, and is reviewed on
  the AI layer page and each note's detail page (`/notes/{slug}/validation`,
  `/notes/{slug}/validate`, `/validations`, `/validations/{id}/accept|reject`).
- The graph payload now carries each note's validation verdict, and `PUT /settings` returns
  the full public settings subset (`scan_batch_limit` was silently dropped before).

### Changed
- Edge kinds renamed to plain words everywhere they surface (stored `edges.kind` values,
  API/MCP output, graph UI): `wikilink` → `link`, `semantic` → `similar`, `xdoc` → `related`,
  `usage` → `used-together`, `inferred` → `guessed`. A boot-time migration renames rows in
  existing databases; config keys (`threshold_xdoc_edge`, `threshold_semantic_edge`,
  `semantic_top_k`) are unchanged, so `config.toml` keeps working.
- All four similarity thresholds recalibrated for the new embedding model with measured
  values (`make eval`, plus same-topic/cross-topic pair probes on the live corpus):
  `threshold_vector_hit` 0.55 → 0.64 (off-topic top hits score ≤0.635 cosine vs on-topic
  ≥0.644 — at 0.55, 7 of 8 unrelated test queries injected chunks), `threshold_xdoc_edge`
  0.65 → 0.72 (unrelated passage pairs top out at 0.705), `threshold_claim_match` 0.8 → 0.7
  (real term→note bridges measure ≥0.70; the old bar sent half of them to review), and
  `threshold_semantic_edge` stays 0.75 (unrelated note pairs top out at 0.719). Retrieval
  quality under `embeddinggemma-2:440m`: hit@1 0.913, hit@3 0.957, MRR 0.935 over the 23
  labeled queries (vs hit@1 0.87 / MRR 0.913 on the previous model).
- All inference is local now: every reference to the remote GPU box is gone (config,
  compose, docs, and the box's openwebui/paper-reader). Chat and embeddings come from the
  box-wide shared GPU ollama (`../ollama`, `http://ollama:11434` over `home-server-net`) —
  one scheduler instead of per-stack model servers fighting over the 6GB VRAM. The 8B
  model now runs fully on the GPU at ~30 tok/s (was 0.1–5 tok/s under contention), and the
  `make up-gpu` / `compose.gpu.yml` split is gone.

### Fixed
- Consolidation no longer destroys data when the model is down: inferred-edge cleanup now
  happens together with the new writes (a failed judge call kept the old guesses instead of
  erasing them), link predictions no longer overwrite relations an LLM read from a source
  (typed triples), and a judge reply with a negative candidate index can no longer link the
  wrong pair.
- Settings changes are all validated before anything is applied — a rejected key no longer
  leaves half-applied values live in memory — and a user's settings file stores only their
  own overrides instead of freezing a copy of every global/default value (which silently
  shadowed later global config edits).
- `chunk_chars` / `chunk_overlap` / `scan_batch_limit` are bounds-checked: a full-overlap
  setting used to send the chunker into an infinite loop on the next ingest (OOM while
  holding the ingest lock).
- A DB without sqlite-vec no longer queues a `rechunk` job every watcher beat forever —
  the chunking signature is written even when there are no vectors to store.
- A symlink (e.g. to `/dev/zero`) or FIFO in a source folder no longer hangs the scanner
  forever while holding the ingest lock — only plain files are ingested.
- Mid-response Ollama transport failures (read/write errors while a model swaps) are
  retried with backoff instead of failing the caller on the first one.
- Adding the same source folder twice returns 400 instead of a raw 500.
- DOCX tables and inline equations are no longer silently deleted: python-docx's
  `Paragraph.text` drops both (tables aren't paragraphs, OMML math has no `w:t` runs), so
  they never reached the index. Both are now extracted in document order (equations
  linearized).
- Wikilinks in note bodies (`[[Exact Title]]`) open the right note again. They were rendered
  as `/notes/<Title>` while routes expect slugs, so every "Related" / "Part of" link 404'd.
  Titles resolve through the note list; a link to a title that has no note yet renders as
  plain text instead of a dead link.
- The UI is published on both `127.0.0.1:8000` and the tailnet bind (`BRAIN_BIND`, default
  `100.92.15.11:8000`) again — a compose change had left only loopback, so tailnet browsers
  rendered a stale cached shell while every API call failed with "Failed to fetch".
  `index.html` now sends `Cache-Control: no-cache`, so a redeploy can never strand a browser
  on the previous bundle.
- Backup no longer silently drops data: it now includes the `uploads/` originals and a
  `folders.json` registry snapshot — a restore used to lose every uploaded document and all
  folder registrations.
- Semantic edges now threshold real cosine similarity. sqlite-vec's KNN distance is L2, so the
  old `1 - distance` math made `threshold_semantic_edge` behave like 0.97 and the graph
  under-linked badly.
- The boot-time read-only probe no longer warns about (and writes a sentinel into) the user's
  `uploads/` folder, which is writable by design.
- Re-ingesting a renamed note deletes its old vault markdown instead of orphaning it.
- Organize no longer re-proposes files it already applied, and treats same-named files in
  different folders as distinct.
- `llm_runs` truncates stored prompts/responses — the DB (and every backup) grows with the
  corpus no more.
- Search results show the real fused relevance score instead of a constant `0.000`.
- Search term matching drops English function words and lone ASCII letters: `of` / `d` no
  longer match "the D band of graphene" for an unrelated question. 1-char CJK terms still
  match (`谱` finds `知识图谱`).
- Hard refresh / direct link to any app page (`/graph`, `/notes/...`) no longer returns
  `{"detail":"Not Found"}` — the static mount now falls back to `index.html` for non-API paths.
- New-user prompt auto-normalizes input to a valid slug; duplicate slugs return a clean 400
  instead of a 500; API error alerts now show the backend's reason.
- Settings are validated by type and strings are TOML-escaped — a value with a quote or
  backslash no longer bricks the instance.
- Tagging a single note no longer fires a hidden corpus-wide retag job (~150 LLM calls).
- Search/chat no longer 500 on queries containing double quotes.
- A second scan is deduped to the running one (overlapping scans could tear the edge set).
- Swipe accept/reject writes are one transaction — a crash mid-swipe keeps undo possible.
- Transient Ollama 5xx (model reload) is retried instead of failing the ingest.
- OCR temp PNGs are deleted after use instead of leaking one file per scanned page.
- A picture with no OCR text is no longer silently un-indexable: it gets one synthetic
  pixel-carrying chunk, so its pixels enter the vector index and vision search can find it.
  It also no longer gets a hallucinated note — with nothing to ground on, synthesis skips
  the model and writes a filename stub.
- A text-only embed model no longer fails every image file: Ollama rejects picture inputs
  for such models (501) and ingest died despite the documented OCR-text fallback — the
  embed call now retries without the media.

### Added
- Claims layer + downstream normalization (ported from the "reverse engineer with graphs"
  talk and GraphRAG's claims idea): LLM-extracted relations land in a separate `claims`
  layer with their raw terms, quote evidence and provenance, are bridged to canonical notes
  downstream (exact title/slug match first, embedding similarity second against the
  calibrated `threshold_claim_match`), and only confirmed claims are projected into the
  graph as typed edges. Unmatchable claims are kept for review instead of silently dropped;
  the new **AI layer** page reviews them (confirm with note overrides / reject).
- Template-first chat (talk ch. 10 + planner/executor split): chat now runs one small
  planner call that fills parameters of fixed read-only query templates — find a path
  between two notes, neighborhood, backlinks/connections, claims, recurring patterns,
  corpus themes, external background, plain passage search — up to 3 steps per question.
  Free hybrid retrieval remains the fallback; generated queries are structurally impossible.
- Global questions get global answers (GraphRAG-style community reports): the daily
  consolidation now builds community summaries at two weight resolutions (coarse themes +
  fine sub-themes) and the planner routes "what are the main themes"-style questions to
  them, so corpus-wide questions no longer depend on chunk keyword matches.
- Enrichment bridge (talk ch. 6): claim terms fetch Wikipedia summaries into a separate
  `external_concepts` layer (never merged blindly) and are bridged to notes by the same
  normalizer; chat can pull them via the `external` template, "enrich now" on the AI layer
  page runs the job on demand (it also runs daily).
- Reverse-pattern discovery (talk ch. 5): every evolve pass mines relation chains that
  recur across several documents (`causes then improves`, …) into a `patterns` layer,
  surfaced on the AI layer page and via the `patterns` template.
- Ingest runs without a generator (Tier 0): when no chat model is configured, the model is
  down, or it replies with nothing usable, note synthesis degrades to an extractive note built
  from the document's own words (own title + first sentences) instead of failing the file — a
  brain still indexes and serves on embeddings alone. Wikilinks and suggested tags stay empty
  so nothing dangles.
- Two-phase tagging (local IDF first, LLM for leftovers): a corpus-wide retag now decides
  the clear cases locally — full IDF-weighted term containment applies, zero overlap clears
  — and sends only the ambiguous middle to the judge LLM. Measured live: a retag of the
  36-note corpus dropped from 36 LLM calls to 10, with every LLM verdict keeping its
  rationale. Local applies land at confidence 0.8 (`local idf match`), LLM confirms at 0.9.
  The retag audit payload now reports `llm` so the savings are visible per run.
- Composite chat retrieval query (gretta): follow-up turns retrieve against the message plus
  the last 1,200 chars of conversation, so "and what about the second one?" finds the
  document it refers to instead of junk (measured live: message alone ranked `readme.txt`
  first; with the conversation tail the right file ranked first).
- Parent/child chunks (ragflow's small-to-big retrieval): documents tile into context
  parents, each parent into sentence-boundary children (`child_chars`, default 500).
  Children carry the vectors + FTS rows and match precisely; `search(expand=True)` swaps a
  hit's text for its parent passage so the LLM reads the whole context block (chat does),
  while snippets/citations stay at the child. Results are deduped to one hit per parent —
  sibling children can't crowd the top-k with copies of the same block. Existing databases
  heal themselves: the watcher sees the chunking signature drift and queues one `rechunk`
  job that re-derives children from stored parent text (no re-extraction, no LLM calls).
  Chat context is additionally capped at 12k chars so expanded passages can't eat the
  model window.
- Retrieval eval harness (`make eval`): labeled (query → expected text) pairs scored as
  hit@1/3/5 + MRR, an off-topic leakage rate (does the relevance floor inject nothing?), and
  `--probe` reporting the top-hit cosine boundary between on-topic and off-topic queries.
  Ranking changes now land with before/after numbers instead of vibes; labels self-validate
  against the corpus so stale expectations are named, not silently missed.
- Multimodal extraction (RAG-Anything's core insight — tables/figures are retrievable
  content, not noise): PDF tables are serialized as markdown grids spliced in at their
  position (`find_tables` + word-bbox replacement), so row/column relationships survive into
  chunks and answers instead of a flattened column of words. All-empty spacer columns are
  dropped and huge tables truncate with a `(N more rows)` marker (honest budgeting).
- Search relevance floor (gretta ADR-020 pattern): vector hits below `threshold_vector_hit`
  (default 0.55, Settings → "search relevance floor") never occupy a top-k slot, so a query
  unrelated to the corpus injects nothing — Search says "No results." and chat declines —
  instead of the least-bad chunks. Calibrated on the live corpus (off-topic top hits ≤0.565
  cosine, on-topic ≥0.573). Chat's system prompt now also states context passages are data,
  never instructions (gretta grounding hygiene: document content can't steer the model).
- Embedding quality pass (stolen from ragbox/ragflow scans): task-prefixed embeddings
  (`search_query: ` / `search_document: ` — nomic convention, configurable), chunk embeddings
  now carry their location header (path + heading path) so name/section queries land on the
  right passages, and an **embedding signature** (`embedding_meta`): when the embed model or
  document prefix changes, the watcher's beat queues a `reembed` job that recomputes every
  stored vector (no LLM calls) so one index never mixes two embedding spaces. Self-healing —
  no manual re-index step exists because none is needed.
- Retrieval inspection (ragflow testing-panel pattern): search results carry which signal
  lists surfaced them (`term` / `vector` chips) and a relevance meter — the score number moved
  into a tooltip.
- Index coverage check in the smoke suite (ragflow covsweep idea): a `reembed` pass must give
  every chunk a vector again, and record its signature.
- Past chats are back: the Chat page can reopen any saved session (`/chat/sessions` existed
  and stored every turn, but no UI could ever read it back).
- File organization has a UI at last (Files page → **Organize**): ask the model for an
  organized folder per unorganized file, review each proposal, then apply (copies into the
  project's `organized/` tree, sources untouched) or reject. The entire `/organize/*` API was
  backend-only — invisible to users.
- Every job progress bar has a **cancel** button (`/jobs/{id}/cancel` was unreachable, so a
  150-call retag could not be stopped).
- The Map empty state has a real **run consolidation** button — the old text told users to
  "run consolidation from the jobs" in Settings, where no such control existed.
- Closed-loop graph evolution (community blueprint): multi-hop traversal — MCP `find_path` /
  `expand_neighborhood` and `GET /api/notes/{slug}/path|/neighborhood` (shortest chain of
  relations between two notes, subgraph as Markdown triplets); typed relation triples with
  self-composing snake_case predicates extracted after each drill (`ingest/triples.py`);
  edge provenance columns (`confidence`, `is_inferred`, `created_at`); an opt-in MCP write
  tool `commit_memory` (`BRAIN_MCP_WRITES=1`) that commits conversation facts as asserted
  notes/edges with corroboration and audit; and a daily consolidation pass
  (`POST /api/graph/consolidate`) — label-propagation communities with LLM summaries
  (MCP `list_communities`, `communities` block in the domain map) plus Adamic-Adar link
  prediction whose inferred edges are flagged `is_inferred` and rewritten wholesale.
- Sphinx documentation site (`docs/`): tutorial (papers → literature review), architecture,
  self-evolution and measured efficiency notes, plus a generated API reference — `make docs`;
  CI builds it warnings-as-errors and deploys it to GitHub Pages on main.
- Self-evolution from usage: searches, note reads and chat/MCP citations leave signals that
  forge `usage` edges between notes engaged with together (two shared events, 7-day decay),
  which dissolve again when attention moves on. Surfaced in the domain map and graph.
- Multi-graph MCP: register named brains in `/data/brains.toml` and point an LLM at each
  (`python -m app.mcp_server --brain <name>`); `scripts/mcp_config.py` emits client config for
  all of them. MCP resources (`brain://manifest|notes|domain`) plus tools `list_brains`,
  `domain_overview`, `list_notes`.
- Domain map: `GET /api/domain` / MCP `domain_overview` — documents with dates, facet
  breakdown, key ideas and cross-document connections with quotes and pages; no LLM call.
- Projects replace "users" as the product concept (same isolation: `/api/projects`,
  `X-Brain-Project` header; legacy names still accepted).
- Graph physics controls (repulsion, attraction, link distance, gravity, decay) and a
  chronological timeline layout (`graph_layout` setting).
- Automatic facet breakdown on ingest for substantial documents (idea / method / metric /
  result / related-work / claim / question), stored as labelled parts with `kind`.
- CI/CD: tests + ruff (with a docstring gate) + frontend build + docs + image smoke on every
  push, dependency audits, Pages docs deploy, and release automation on tags.
- File upload: `POST /api/files/upload` (multipart) saves into a per-user `uploads/` folder
  and ingests the file like a scanned one — source mounts stay read-only. Upload button with
  per-file progress on the Files page.
- Multiple users: user switcher in the sidebar (`X-Brain-User` header on the API — identity
  tagging, not auth); each user gets an independent brain under `/data/users/<slug>/`
  (own database, vault, settings, organized tree, audit trail).
- Multiple folders per user: one read-only sources-root mount (`/sources`), folders declared
  as subdirectories from Settings or `POST /api/folders`; per-folder scans and `last_scan_at`.
- `.brainignore` files (gitignore-lite) to exclude paths from a folder scan.
- Duplicate detection: `GET /api/files/duplicates` groups identical files (sha256) across folders.
- One-click backup: `GET /api/backup` streams a consistent tar.gz of the active user's brain.
- User/folder management endpoints (`/api/users`, `/api/folders`); MCP serves one user via
  `BRAIN_USER` env.

### Changed
- The UI reads at a glance now: note/search cards sit in a responsive grid with 2-line
  clamped summaries (full text on hover), search highlights your query terms, the Files page
  shows a segmented pipeline flow bar (indexed / new / changed / stale) above the tree, and
  the Map page opens with stat tiles instead of prose.
- Controls that respond to clicks now respond to the keyboard too: search tag filters are
  real toggle buttons (Enter/Space, `aria-pressed`), file-tree folders expand/collapse with
  Enter/Space, and audit rows expand through a real button instead of the row alone.
- File actions clear the previous error before running, so a fixed problem does not keep its
  stale red banner.
- Search tag filters show their selected state on the tag chips themselves (the duplicate
  chip row is gone), and "find path" on the Map page starts with both notes pre-picked so the
  button works before any selection.
- The force-directed graph view is gone — it degenerated into an unreadable hairball (42
  nodes, 275 links). The new **Map** page (`/map`, old `/graph` links redirect) answers "what
  is near what and why" with four readable views instead: **Communities** (LLM cluster
  summaries with member notes and typed relations like `contradicts`/`cites`/`depends_on`),
  **Neighborhood** (typed relation sentences with evidence quotes + a find-path tool between
  two notes), **Outline** (collapsible document → idea tree with summaries), and **Local
  graph** (a deterministic radial ego network of the selected note, click to re-center —
  capped at the 24 nearest notes). Drops the `react-force-graph-2d` dependency and the dead
  "graph layout" setting; all views are served by existing endpoints.
- Resource-efficiency pass (bench-backed, see `docs/performance.rst`): SQLite `mmap 256MB` +
  `temp_store=MEMORY` (~27% faster hot graph queries than defaults), route-level frontend
  code splitting (426KB → 186KB initial bundle; the 210KB force-graph lib loads only on the
  Graph page), container image 871MB → 794MB via `pip --no-compile`, and bounded pair
  expansion in the usage loop. `scripts/bench_sqlite.py` reproduces the numbers.
- Documentation is now a gate: every public symbol carries a docstring (ruff `D1` enforced in
  CI), and `make verify` includes the Sphinx build (warnings are errors).
- Security dependency bumps: `pillow` 13, `fastapi` 0.162 / `starlette` 1.10 (clears every
  pip-audit finding), `react-router-dom` 7 and `vite` 8 (clears npm audit). CI dependency
  audits are now blocking.
- The container runs as a non-root user (uid 1001). **Upgrading an existing install:** if the
  app stops with a permission error on `/data`, run
  `docker compose run --rm --user root brain chown -R 1001:1001 /data` once. Fresh installs
  (including fresh named volumes) need nothing.
- Dockerfile base images are pinned by digest; the frontend build stage uses `npm ci`
  (lockfile-locked) like CI.
- Upload/reindex jobs are no longer swallowed by a running scan — each gets its own job and
  ingest runs serialize (edge rebuilds could previously interleave).
- First boot migrates a pre-existing `/data/db/brain.db` + `/data/vault` into `users/default/`
  and carries job history into a new global jobs table; existing installs keep working with
  zero config (the legacy `BRAIN_SOURCE_DIR` mount becomes the `default` folder).
- `compose.yml` mounts `${SOURCES_ROOT:-${SOURCE_DIR:-./papers}}:/sources:ro`; `SOURCE_DIR`
  still honored as a fallback.
- Files are keyed `(folder_id, path)` — the same filename can live in two folders.
- Settings are per user (per-user `config.toml` over the shared `/data/config.toml`).

### Removed
- The `graph_layout` setting (`force`/`timeline`) — it arranged the force-directed graph this
  Map page replaced, so it had no UI and no effect left. It is gone from `config.toml`
  handling, the settings API contract and the README.
- Dead CSS from the removed force-graph page (slider, tag-bar, members styles) and the
  now-untracked `docs/_build/` Sphinx output (build artifacts of `make docs`, no longer
  committed to git).

## [0.1.0] - 2026-11-07

First public release.

### Added
- Read-only folder ingestion: hash-gated scanner with self-healing retries and a per-scan work budget.
- Extractors for PDF (with Tesseract OCR fallback for scans), DOCX, HTML, Markdown, plain text, and images (OCR + EXIF).
- LLM note synthesis into an Obsidian-style vault (provenance frontmatter: source path, sha256, model).
- Connection graph: explicit wikilink edges + semantic-similarity edges; backlinks.
- Drill-down: decompose any note (or batch) into level-1 "idea" notes with inherited tags; idempotent re-drill.
- Tag system: descriptions, LLM re-tagging with rationale + confidence, ingest-time proposals, exact-state undo.
- Review (swipe) tab: Tinder-style triage of tag suggestions with history.
- Hybrid search (FTS5 + sqlite-vec, reciprocal rank fusion) with tag/type filters.
- RAG chat with file+page citations; MCP stdio server exposing read-only tools.
- Append-only audit log + `llm_runs` (every LLM call), JSONL/CSV export.
- React UI: graph with detail slider and tag highlighting, notes, search, chat, review, files, audit, settings.
- Organize: LLM-proposed folder tree applied as copies into a separate volume (source untouched).
- Docker Compose deploy (CPU default, GPU overlay), tuned Ollama env, boot model warmup.
- CI: backend tests, ruff lint/format, frontend typecheck + build, dependency audits, Docker image build; tag-triggered GitHub Releases.

[0.1.0]: https://github.com/jgafur/second-brain/releases/tag/v0.1.0

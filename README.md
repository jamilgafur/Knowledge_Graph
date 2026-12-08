<div align="center">

# 🧠 second-brain

[![CI](https://github.com/jgafur/second-brain/actions/workflows/ci.yml/badge.svg)](https://github.com/jgafur/second-brain/actions/workflows/ci.yml)

**Your documents, turned into a self-evolving knowledge graph. Local-first, fully auditable, no cloud.**

</div>

[![CI](https://github.com/jgafur/second-brain/actions/workflows/ci.yml/badge.svg)](https://github.com/jgafur/second-brain/actions/workflows/ci.yml)
[![License: BSL 1.1](https://img.shields.io/badge/License-BSL%201.1-orange.svg)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.12-blue.svg)](https://www.python.org/)
[![Docker](https://img.shields.io/badge/docker-ready-2496ED?logo=docker&logoColor=white)](https://docs.docker.com/)

Point `second-brain` at folders of documents. It reads everything — research papers (PDF,
scans via OCR), notes, office docs, HTML, images (vision-embedded, so they are found by what
they show) — and builds a **self-evolving
knowledge graph**: one linked note per document, connections between documents discovered by
a vector index (sqlite-vec), a tag system with LLM re-tagging, hybrid full-text + semantic
search, and a chat that answers *with citations back to file and page*.

The graph evolves on its own. Every ingest and a periodic `evolve` job re-run the connection
discovery: near-matching passages across documents become edges that carry **both connecting
quotes and their page numbers** as evidence, so every link can be cited and explained. And
because the whole graph lives behind a read-only **MCP server**, any LLM client can use your
brain to find sources and references.

Everything runs on your machine. Source folders are **read-only** (enforced by Docker, not
by convention). Every decision the LLM makes is written to an append-only audit log.
Multiple people can share one instance — each gets a fully independent brain.

---

## Features

- **Read-only ingestion** — scans mounted folders, hashes every file, re-processes only what
  changed. Your originals are never touched.
- **Projects, not users** — each project is an independent brain (own notes, tags, graph,
  chats, uploads + settings) selected from a sidebar switcher, with its own knowledge
  graph; for an LLM, each project is reachable as its own MCP graph (see below). Identity
  tagging, not authentication — run it on a trusted network.
- **Multi-folder** — any number of read-only source folders per project (subdirectories of one
  mounted root), per-folder scans, `.brainignore` excludes, cross-folder duplicate detection.
- **Uploads** — drop files on the Files page (`POST /api/files/upload` via curl); they land in
  a per-project `uploads/` folder and are ingested like any scanned file. A name clash never
  overwrites: `notes.pdf` becomes `notes-1.pdf`, `notes-2.pdf`. Source mounts stay read-only.
- **Backup** — one click downloads a consistent tar.gz of your whole brain (db + vault +
  uploads + settings + folder registry). Restore is dropping the files back.
- **Broad extraction** — PDF (per-page, Tesseract OCR fallback for scans), DOCX, HTML,
  Markdown, plain text, images (OCR + EXIF metadata). Tables survive as markdown grids
  (PDF + DOCX) and DOCX equations are no longer dropped.
- **Vision embeddings** — pictures ride the embedding call as pixels (multimodal
  `embeddinggemma-2` puts text and images in one 768-dim space), so a text query finds an
  image by what it shows, not just by its filename or OCR text. Text-only embed models
  fall back to the OCR text automatically.
- **Connected notes** — the LLM synthesizes one note per document, then the system wires up
  explicit `[[wikilinks]]` and semantic-similarity edges into a navigable graph.
- **Self-evolving graph** — the vector index (sqlite-vec) discovers connections between
  documents on its own: near-matching passages across files become edges carrying both quotes
  and page numbers as evidence. Recomputed after every ingest, by a periodic `evolve` job, and
  on demand via `POST /api/graph/evolve`.
- **Map page** — an interactive whole-graph canvas (pan/zoom, drag nodes, hover to spotlight
  a neighborhood, filter by edge kind / degree / search — hand-rolled, zero viz deps) plus
  four readable views: community clusters (LLM summaries), typed relation lists with
  evidence quotes and a find-path tool, a collapsible document → idea outline, and a small
  radial ego network per note (click to re-center). Old `/graph` links redirect.
- **Multiple knowledge graphs** — register named brains (`/data/brains.toml`), point an LLM
  at each by name (`python -m app.mcp_server --brain harness`), and generate MCP client
  config for all of them with `scripts/mcp_config.py`.
- **Domain map** — `GET /api/domain` / MCP `domain_overview`: one call that lays out a
  corpus of papers — documents with dates, their breakdown facets, key ideas, the strongest
  cross-document connections with quotes and pages, and tags.
- **Self-evolving** — grows from new uploads (auto-breakdown, typed relation triples, wholesale
  link rebuild) and adapts to how it is used: searches, reads and LLM citations forge `usage`
  edges between notes people keep using together, which fade again when attention moves on
  (`docs/self-evolution.rst`). A daily consolidation pass adds the thematic layer — community
  summaries (`list_communities`) — and inferred links between structurally close notes.
- **Drill-down** — decompose any note (or a batch) into level-1 "idea" notes that inherit tags
  and link to each other. The graph has a detail slider from clustered overview down to ideas.
- **Tag system** — create a tag with a description; a re-tag job asks the LLM to confirm each
  assignment with a rationale and confidence. Every tag is explainable.
- **Review (swipe) tab** — Tinder-style triage of tag suggestions with undo and full history.
- **Refinement (validation) phase** — every synthesized note is checked against the source
  text it came from: unsupported, contradicted or wrong-number statements become issues, the
  note gets a `validated | questionable | refuted` verdict, and a refined summary (source-
  supported statements only) is staged until you apply it. Runs right after ingest
  (`refine_on_ingest`) and backfills via `POST /api/refine`.
- **Hybrid search** — FTS5 + vector (sqlite-vec) retrieval, reciprocal rank fusion.
- **Cited chat** — RAG answers with `[n]` citations resolving to note → file path → page.
- **MCP server** — expose the brain to any Model Context Protocol client (Claude Desktop,
  OpenCode, …) as read-only tools, so any LLM can find sources and references in it — plus
  multi-hop tools (`find_path`, `expand_neighborhood`) and, only with `BRAIN_MCP_WRITES=1`,
  a `commit_memory` write tool that records conversation facts with audit + provenance.
- **Audit trail** — every LLM call, tag decision, scan, chat and setting change is logged and
  exportable as JSONL/CSV.
- **Tuned for modest hardware** — runs well on a 6-core CPU + 6GB GPU (see
  [Efficiency notes](#efficiency-notes)).

## Quick start

### Prerequisites

- [Docker](https://docs.docker.com/get-docker/) + Docker Compose v2
- (Optional) NVIDIA GPU with the [NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html)
- A folder of documents (any of: pdf, md, txt, docx, html, png/jpg/tiff/bmp/webp)

### Run

```bash
git clone https://github.com/jgafur/second-brain.git
cd second-brain

# point at the *parent* of your document folders (or keep the bundled demo in ./papers)
export SOURCES_ROOT=/path/to/your/documents-root

make up        # brain — models come from the shared box ollama (../ollama)
make models      # pull LLM + embedding models into it once (~5 GB)
```

The brain shares the **box-wide Ollama** (`../ollama/compose.yaml`, reachable as
`http://ollama:11434` over `home-server-net`): one model server for the harness
and the brain, so stacks stop fighting over the 6GB GPU.
One optional override to set before `make up`:

| Variable | Default | Meaning |
|---|---|---|
| `BRAIN_BIND` | `100.92.15.11:8000` | second bind for phones/laptops — the UI is always also on `127.0.0.1:8000` (keep this a tailnet IP, see SECURITY.md) |

Open **http://localhost:8000**. The first scan starts automatically within a minute
(or trigger it from the Files page).

### First look

1. **Graph** — the note network. Slider: Overview (tag clusters) → Notes → Detailed (drilled ideas).
2. **Notes** — browse/search notes; checkbox-select several and *Drill into ideas*.
3. **Review** — swipe tag suggestions: right applies, left rejects, `u` undoes.
4. **Chat** — ask questions; every answer carries file + page citations.
5. **Audit** — who/what did what, when, and why (per-tag rationale, per-LLM-call prompts).

## Configuration

### Environment variables (host → compose)

| Variable | Default | Meaning |
|---|---|---|
| `SOURCES_ROOT` | `./papers` | Host path mounted read-only at `/sources`; each source **folder** is a subdirectory of it (declared in Settings) |
| `SOURCE_DIR` | — | Legacy alias for `SOURCES_ROOT` (still honored) |

Folders are managed per user in **Settings → Folders** (name + path relative to the root).
On first boot, the whole root is registered as the `default` folder, so single-folder
setups behave exactly as before.

### Runtime settings (Settings page; per-project `users/<slug>/config.toml` over `/data/config.toml`)

| Setting | Default | Meaning |
|---|---|---|
| `models.chat` | `llama3.1:8b` | Ollama model for synthesis, tagging, chat |
| `models.embed` | `embeddinggemma-2:440m` | Ollama embedding model (768-dim, multimodal: text + images share one space) |
| `embed_query_prefix` | `task: search result \| query: ` | Task prompt prepended to query embeddings (empty for models trained without prompts) |
| `embed_document_prefix` | `title: {title} \| text: {text}` | Task prompt for stored embeddings — a plain string is prepended, a `{title}`/`{text}` template fills the slots. Changing it (or the model) auto re-embeds the index |
| `threshold_vector_hit` | `0.64` | Min cosine similarity for a vector search hit — below it a query injects nothing rather than the least-bad chunks (calibrate per corpus with `make eval`) |
| `threshold_semantic_edge` | `0.75` | Min cosine similarity for a semantic (note-level) edge |
| `threshold_xdoc_edge` | `0.72` | Min cosine similarity for a cross-document passage link |
| `semantic_top_k` | `5` | Similar neighbors considered per note when building edges |
| `retag_shortlist` | `150` | Max notes the re-tag job asks the LLM about |
| `scan_interval_sec` | `60` | Watcher rescan interval |
| `scan_batch_limit` | `50` | Max files ingested per scan pass (rest continues next pass) |
| `refine_on_ingest` | `true` | Refinement phase: validate each new note against its source text right after ingest |
| `chat_top_k` | `8` | Passages retrieved per chat answer |
| `chunk_chars` / `chunk_overlap` | `2000` / `200` | Retrieval chunking |

### Ollama tuning (../ollama/compose.yaml)

Tuned for a 6GB GPU: `OLLAMA_CONTEXT_LENGTH=8192`, `OLLAMA_KV_CACHE_TYPE=q8_0`,
`OLLAMA_NUM_PARALLEL=1`. See [Efficiency notes](#efficiency-notes).

## Usage examples

### Trigger a scan

```bash
curl -X POST localhost:8000/api/scan -H 'content-type: application/json' -d '{}'
```

### Upload a file

```bash
curl -X POST localhost:8000/api/files/upload -F 'file=@paper.pdf'
```

The file lands in the project's `uploads/` folder and is ingested immediately (the response's
`job_id` tracks progress).

### Search

```bash
curl -X POST localhost:8000/api/search -H 'content-type: application/json' \
  -d '{"query":"graphene raman 2D band","tags":["materials"]}'
```

### Chat with citations

```bash
curl -X POST localhost:8000/api/chat -H 'content-type: application/json' \
  -d '{"message":"What 2D/G ratio indicates monolayer graphene? Cite your source."}'
curl localhost:8000/api/chat/sessions        # past chats, newest activity first
```

### Connect an LLM via MCP

MCP (Model Context Protocol) is the standard communicator: any MCP client — Claude
Desktop, OpenCode, … — can read the brain as tools *and* resources. One server process
serves one knowledge graph; name the graph and point a client at each:

```bash
python -m app.mcp_server                  # the env-configured brain
python -m app.mcp_server --brain harness  # any brain named in /data/brains.toml
```

Register every graph once (each entry is a `data_dir` + `user` pair):

```toml
# /data/brains.toml  (BRAIN_REGISTRY overrides the path)
[brains.second-brain]
data_dir = "/data"
user = "default"
description = "research papers and notes"

[brains.harness]
data_dir = "/data/brains/harness"
user = "default"
description = "harness project knowledge graph (../harness)"
```

Then generate client config for **all** graphs in one shot:

```bash
python scripts/mcp_config.py --command "docker exec -i brain-app python -m app.mcp_server"
# -> { "mcpServers": { "brain-second-brain": {...}, "brain-harness": {...} } }
```

Tools: `list_brains`, `domain_overview`, `list_notes`, `search`, `read_note`, `get_by_path`,
`list_tags`, `backlinks`, `find_connections`, `note_context`. Resources (read without a
tool call): `brain://manifest` (which graph this is + tools + stats), `brain://notes`
(note index with facets and dates), `brain://domain` (the corpus map).

`domain_overview` is the fast orientation call for a corpus of papers: documents with
dates and their breakdown parts (ideas, methods, metrics, related work), key ideas,
strongest cross-document connections with quotes and pages, and tags — composed from the
graph itself, no LLM call. `find_connections` returns every source a note connects to and
*why*, with quotes and page numbers, ready to cite. Every call is audit-logged as `mcp_call`.

### API

The REST API under `/api` powers the UI and is the simplest way to script the brain:
`/projects`, `/users`, `/folders`, `/scan`, `/jobs`, `/files`, `/files/duplicates`, `/files/upload`,
`/backup`, `/notes`,
`/notes/drill`, `/graph`, `/graph/evolve`, `/domain`, `/search`, `/tags`, `/review`, `/refine`,
`/validations`, `/chat`,
`/chat/sessions`, `/audit` (JSONL/CSV
export), `/organize`, `/settings`, `/stats`, `/health`.
Every endpoint takes an `X-Brain-Project` header selecting the project (default: `default`;
the legacy `X-Brain-User` name still works).
Browse the interactive docs at **http://localhost:8000/docs** (FastAPI OpenAPI).

## Architecture

```
┌──────────────┐   :ro   ┌────────────────────────── brain container ──────────────────────────┐
│ sources root │─────────▶  watcher ──▶ scanner (sha256 diff) ──▶ extractors (pdf/docx/html/  │
│ (folders =   │         │                                                        md/txt/ocr) │
│  subdirs)    │         │   ──▶ chunker ──▶ SQLite per user (WAL, FTS5, sqlite-vec)           │
└──────────────┘         │   ──▶ Ollama (chat + embed) ──▶ notes / vault/*.md / edges / tags  │
                         │                                                                     │
                         │   FastAPI  ◀──  React SPA (graph, notes, search, chat, review,     │
                         │   /api        audit, settings)        / (static, gzip)              │
                         │   stdio MCP server (mcp_server.py)                                  │
                         └─────────────────────────────────────────────────────────────────────┘
   volumes: /data/db (global.db: users/folders/jobs) · /data/users/<slug>/ (brain.db, vault/,
   organized/, config.toml)  — X-Brain-Project header picks the project per request
```

- **backend/** — Python 3.12, FastAPI, SQLite + FTS5 + sqlite-vec, Ollama client.
- **frontend/** — React + Vite + TypeScript, plain CSS, two runtime deps
  (react, react-router-dom).
- Project scope is the SQLite connection: queries run against the active project's DB, so a
  forgotten filter can never leak across projects.
- One note per source file (`level 0`); drilled "idea" notes (`level 1`) under it.
- Edges: explicit wikilinks + top-k semantic neighbors + vector-discovered cross-document
  connections (both connecting quotes + pages kept as evidence). Rebuilt after each ingest
  batch and by the periodic `evolve` job — the graph refines itself with no user action.
- `compose.yml` runs **brain** against the shared GPU ollama (needs
  `nvidia-container-toolkit` on the host; all inference is local — `../ollama`
  is the only model server).

## Efficiency notes

Tuned for resource-constrained inference (measured on 6-core CPU + 6GB GTX 1660 Ti):

- **GPU offload** — `q8_0` KV cache + explicit 8192 context + single parallel slot, on one
  shared scheduler (`../ollama`): the 8B model runs fully on the GPU at ~30 tok/s.
  Per-stack model servers used to fight over the 6GB VRAM and drop to ~5 tok/s.
- **Boot warmup** — both models load into VRAM at container start; no cold first request.
- **SQLite** — WAL + `synchronous=NORMAL` + 256MB mmap + `temp_store=MEMORY` +
  `executemany` batch inserts; the pragma stack is bench-backed (~27% faster hot
  queries than defaults, see `docs/performance.rst` / `scripts/bench_sqlite.py`).
- **Frontend** — route-level code splitting: 426KB single bundle → 186KB shell plus
  0.3–7KB page chunks; no force-graph library at all — the interactive canvas is a few KB
  of hand-rolled spring-charge layout (the 210KB library is gone with the hairball it drew).
- **Container** — multi-stage build and `pip --no-compile` (dead `.pyc` under
  `PYTHONDONTWRITEBYTECODE=1`): image 871MB → 794MB.
- **Transfer** — GZipMiddleware: a 5KB graph payload ships as ~700B over the wire.
- **OCR** — tesseract `--psm 6` (uniform-block mode, ~30% faster on PDF pages).
- **Frame budgeting** — scans ingest at most `scan_batch_limit` files per pass; the rest
  continues on the next pass. Interrupted files self-heal automatically (hash-gated, so
  indexed files are never reprocessed).

## Troubleshooting

| Symptom | Fix |
|---|---|
| Permission error on `/data` after upgrading | Volume predates the non-root container: `docker compose run --rm --user root brain chown -R 1001:1001 /data` |
| `ollama` health check fails | `docker logs ollama` (the shared server, `../ollama`); ensure models pulled (`make models`) |
| First request is slow | Boot warmup loads models for ~30s after container start; wait or `curl /api/health` — its `ready` field says whether the configured models are pulled yet |
| Scan reports `error` on a file | Check `docker logs brain-app` for the extractor error; the file auto-retries on the next scan |
| GPU not used | the shared `ollama` container owns the GPU — check `docker exec ollama ollama ps` (PROCESSOR column) and `nvidia-smi` on the host; after a driver upgrade the box needs a reboot before GPU containers start |
| Tag re-tag job is slow | It asks the LLM about up to `retag_shortlist` notes; lower it, or narrow the tag description |
| Port already in use | Edit the published port in `compose.yml` (`8000:8000`) |
| Rebuild after code changes | `make up` (rebuilds both stages) — your `/data` volume (brain, vault) is preserved |

## Development

See [CONTRIBUTING.md](CONTRIBUTING.md). In short:

```bash
make verify        # all offline gates: unit + smoke tests, lint, frontend build, docs
make docs          # Sphinx site -> docs/_build/html (tutorial + full API reference)
make eval          # retrieval quality (hit@k/MRR) + floor calibration on the live volume
./scripts/verify_e2e.sh   # live gates against a running stack
```

- [docs/](docs/) — the documentation site: a tutorial (papers → literature review),
  architecture, efficiency notes (measured), and the generated API reference.
- [CONTRIBUTING.md](CONTRIBUTING.md) — development workflow, core invariants, conventions.
- [ROADMAP.md](ROADMAP.md) — where this is heading.
- [CHANGELOG.md](CHANGELOG.md) — release history.

## License

[Business Source License 1.1](LICENSE) (source-available) with these parameters:

- **Additional Use Grant** — you may use it in production, including commercially, as long as
  you don't offer it as a competing hosted service.
- **Change Date** — `2029-11-07` (three years after first public release).
- **Change License** — **MIT**: every version automatically converts to MIT on its Change
  Date, after which it's fully open source.

In plain terms: use it, self-host it, fork it, build on it, ship it — just don't resell
"second-brain as a service" against the author. The full legal text is in [LICENSE](LICENSE).
See [SECURITY.md](SECURITY.md) for vulnerability reporting and
[CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md) for community standards.

### Acknowledgments

Built on [Ollama](https://ollama.com/), [PyMuPDF](https://pymupdf.readthedocs.io/),
[Tesseract](https://tesseract-ocr.github.io/), [Trafilatura](https://trafilatura.readthedocs.io/),
[sqlite-vec](https://github.com/asg017/sqlite-vec),
and the SQLite FTS5 module.

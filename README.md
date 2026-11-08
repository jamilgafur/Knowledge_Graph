<div align="center">

# 🧠 second-brain

**Your documents, turned into a connected knowledge graph. Local-first, fully auditable, no cloud.**

</div>

[![CI](https://github.com/jgafur/second-brain/actions/workflows/ci.yml/badge.svg)](https://github.com/jgafur/second-brain/actions/workflows/ci.yml)
[![License: BSL 1.1](https://img.shields.io/badge/License-BSL%201.1-orange.svg)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.12-blue.svg)](https://www.python.org/)
[![Docker](https://img.shields.io/badge/docker-ready-2496ED?logo=docker&logoColor=white)](https://docs.docker.com/)

Point `second-brain` at a folder of documents. It reads everything — research papers (PDF,
scans via OCR), notes, office docs, HTML, images with EXIF — and builds an **Obsidian-style
brain**: one linked note per document, a tag system with LLM re-tagging, hybrid
full-text + semantic search, and a chat that answers *with citations back to file and page*.

Everything runs on your machine. The source folder is **read-only** (enforced by Docker, not
by convention). Every decision the LLM makes is written to an append-only audit log.

---

## Features

- **Read-only ingestion** — scans a mounted folder, hashes every file, re-processes only what
  changed. Your originals are never touched.
- **Broad extraction** — PDF (per-page, Tesseract OCR fallback for scans), DOCX, HTML,
  Markdown, plain text, images (OCR + EXIF metadata).
- **Connected notes** — the LLM synthesizes one note per document, then the system wires up
  explicit `[[wikilinks]]` and semantic-similarity edges into a navigable graph.
- **Drill-down** — decompose any note (or a batch) into level-1 "idea" notes that inherit tags
  and link to each other. The graph has a detail slider from clustered overview down to ideas.
- **Tag system** — create a tag with a description; a re-tag job asks the LLM to confirm each
  assignment with a rationale and confidence. Every tag is explainable.
- **Review (swipe) tab** — Tinder-style triage of tag suggestions with undo and full history.
- **Hybrid search** — FTS5 + vector (sqlite-vec) retrieval, reciprocal rank fusion.
- **Cited chat** — RAG answers with `[n]` citations resolving to note → file path → page.
- **MCP server** — expose the brain to any Model Context Protocol client (Claude Desktop,
  OpenCode, …) as read-only tools.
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

# point at your documents (or use the bundled demo corpus in ./papers)
export SOURCE_DIR=/path/to/your/documents

make up-gpu      # with NVIDIA GPU   (use: make up  for CPU-only)
make models      # pull LLM + embedding models once (~5 GB)
```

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
| `SOURCE_DIR` | `./papers` | Host path of the documents folder (mounted read-only) |

### Runtime settings (Settings page or `/data/config.toml`)

| Setting | Default | Meaning |
|---|---|---|
| `models.chat` | `llama3.1:8b` | Ollama model for synthesis, tagging, chat |
| `models.embed` | `nomic-embed-text` | Ollama embedding model (768-dim) |
| `threshold_semantic_edge` | `0.75` | Min cosine similarity for a semantic edge |
| `retag_shortlist` | `150` | Max notes the re-tag job asks the LLM about |
| `scan_interval_sec` | `60` | Watcher rescan interval |
| `scan_batch_limit` | `50` | Max files ingested per scan pass (rest continues next pass) |
| `chat_top_k` | `8` | Passages retrieved per chat answer |
| `chunk_chars` / `chunk_overlap` | `2000` / `200` | Retrieval chunking |

### Ollama tuning (compose.yml)

Tuned for a 6GB GPU: `OLLAMA_CONTEXT_LENGTH=8192`, `OLLAMA_KV_CACHE_TYPE=q8_0`,
`OLLAMA_NUM_PARALLEL=1`. See [Efficiency notes](#efficiency-notes).

## Usage examples

### Trigger a scan

```bash
curl -X POST localhost:8000/api/scan -H 'content-type: application/json' -d '{}'
```

### Search

```bash
curl -X POST localhost:8000/api/search -H 'content-type: application/json' \
  -d '{"query":"graphene raman 2D band","tags":["materials"]}'
```

### Chat with citations

```bash
curl -X POST localhost:8000/api/chat -H 'content-type: application/json' \
  -d '{"message":"What 2D/G ratio indicates monolayer graphene? Cite your source."}'
```

### Connect an LLM via MCP

Run inside the running stack so it shares the database:

```jsonc
// mcp config (Claude Desktop, OpenCode, …)
"second-brain": {
  "command": "docker",
  "args": ["compose", "-f", "compose.yml", "exec", "-T", "brain",
           "python", "-m", "app.mcp_server"]
}
```

Tools: `search`, `read_note`, `get_by_path`, `list_tags`, `backlinks`, `note_context`.
Every call is audit-logged as `mcp_call`.

### API

The REST API under `/api` powers the UI and is the simplest way to script the brain:
`/scan`, `/jobs`, `/files`, `/notes`, `/notes/drill`, `/graph`, `/search`, `/tags`,
`/review`, `/chat`, `/audit` (JSONL/CSV export), `/organize`, `/settings`, `/stats`, `/health`.
Browse the interactive docs at **http://localhost:8000/docs** (FastAPI OpenAPI).

## Architecture

```
┌─────────────┐   :ro    ┌────────────────────────── brain container ──────────────────────────┐
│ your folder │──────────▶  watcher ──▶ scanner (sha256 diff) ──▶ extractors (pdf/docx/html/   │
└─────────────┘          │                                                        md/txt/ocr) │
                         │   ──▶ chunker ──▶ SQLite (WAL, FTS5, sqlite-vec)                   │
                         │   ──▶ Ollama (chat + embed) ──▶ notes / vault/*.md / edges / tags  │
                         │                                                                     │
                         │   FastAPI  ◀──  React SPA (graph, notes, search, chat, review,     │
                         │   /api        audit, settings)        / (static, gzip)              │
                         │   stdio MCP server (mcp_server.py)                                  │
                         └─────────────────────────────────────────────────────────────────────┘
   volumes: /data/db (brain.db) · /data/vault (markdown notes) · /data/organized (opt. copies)
```

- **backend/** — Python 3.12, FastAPI, SQLite + FTS5 + sqlite-vec, Ollama client.
- **frontend/** — React + Vite + TypeScript, plain CSS, three runtime deps
  (react, react-router-dom, react-force-graph-2d).
- One note per source file (`level 0`); drilled "idea" notes (`level 1`) under it.
- Edges: explicit wikilinks + top-k semantic neighbors, rebuilt after each ingest batch.

## Efficiency notes

Tuned for resource-constrained inference (measured on 6-core CPU + 6GB GTX 1660 Ti):

- **GPU offload** — `q8_0` KV cache + explicit 8192 context + single parallel slot put ~70% of
  the 8B model on the GPU (~18 tok/s vs ~7 before). The remaining CPU share is the VRAM wall.
- **Boot warmup** — both models load into VRAM at container start; no cold first request.
- **SQLite** — WAL + `synchronous=NORMAL` + 256MB mmap + `executemany` batch inserts.
- **Transfer** — GZipMiddleware: a 5KB graph payload ships as ~700B over the wire.
- **OCR** — tesseract `--psm 6` (uniform-block mode, ~30% faster on PDF pages).
- **Frame budgeting** — scans ingest at most `scan_batch_limit` files per pass; the rest
  continues on the next pass. Interrupted files self-heal automatically (hash-gated, so
  indexed files are never reprocessed).

## Troubleshooting

| Symptom | Fix |
|---|---|
| `ollama` health check fails | `docker compose logs ollama`; ensure models pulled (`make models`) |
| First request is slow | Boot warmup loads models for ~30s after container start; wait or `curl /api/health` |
| Scan reports `error` on a file | Check `docker logs brain-app` for the extractor error; the file auto-retries on the next scan |
| GPU not used | You're on the CPU compose file — use `make up-gpu`; verify `nvidia-container-toolkit` is installed |
| Tag re-tag job is slow | It asks the LLM about up to `retag_shortlist` notes; lower it, or narrow the tag description |
| Port already in use | Edit the published port in `compose.yml` (`8000:8000`) |
| Rebuild after code changes | `make up-gpu` (rebuilds both stages) — your `/data` volume (brain, vault) is preserved |

## Development

See [CONTRIBUTING.md](CONTRIBUTING.md). In short:

```bash
make verify        # offline unit + smoke gates (no LLM needed)
make lint          # ruff check + format check
./scripts/verify_e2e.sh   # live gates against a running stack
```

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
[sqlite-vec](https://github.com/asg017/sqlite-vec), [react-force-graph](https://github.com/vasturiano/react-force-graph),
and the SQLite FTS5 module.

Architecture
============

Big picture
-----------

One Docker Compose stack, three moving parts:

.. code-block:: text

   ┌────────────┐   REST + SPA    ┌──────────────────────────────┐
   │  browser   │ ──────────────► │  brain (FastAPI, uvicorn)    │
   └────────────┘                 │  app/routes.py  app/main.py  │
                                  │        │                     │
   ┌────────────┐   MCP stdio     │  jobs/pipeline threads       │
   │  LLM host  │ ──────────────► │  app/mcp_server.py           │
   │ (Claude,   │                 └──────┬───────────────────────┘
   │  OpenCode) │                        │ SQLite (WAL) + sqlite-vec
   └────────────┘                 ┌──────▼───────┐   ┌────────────────┐
                                  │  /data/…     │   │ ollama         │
                                  │  brain.db    │   │ llama3.1:8b    │
                                  │  vault/      │   │ embeddinggemma │
                                  └──────────────┘   └────────────────┘

The brain container is self-contained apart from Ollama (LLM + embeddings). All
knowledge lives in one SQLite database per project, with vectors in sqlite-vec
virtual tables alongside the relational tables.

Repository layout
-----------------

.. code-block:: text

   backend/app/         the brain service (FastAPI + SQLite + MCP); see the module map
   backend/tests/       offline gates: test_core.py (unit) + smoke_pipeline.py (pipeline)
   frontend/src/        React SPA (pages/, components/, api.ts)
   docs/                this site (Sphinx: tutorial, architecture, self-evolution, API)
   scripts/             operator tools: verify_e2e.sh, mcp_config.py, bench_sqlite.py
   compose.yml          the brain (models from the shared GPU ollama, ../ollama)
   papers/              demo corpus for quick starts
   .github/workflows/   CI (tests, lint, docs, image) + release automation

Module map (``backend/app/``)
-----------------------------

===================== ==================================================================
module                responsibility
===================== ==================================================================
``main``              FastAPI app: middleware (project scoping), SPA mount
``routes``            every REST endpoint (API router)
``config``            settings from env + per-project settings table, enum-validated
``db``                SQLite access: per-thread connections, migrations, vec load
``identity``          projects, source folders, the /data layout
``brains``            named-brain registry (brains.toml) for multi-graph setups
``pipeline``          ingestion: scan -> extract -> chunk -> embed -> summarize -> validate
``refine``            refinement phase: note vs source, verdict + staged refined summary
``domain``            deterministic corpus map (documents, facets, connections)
``adapt``             usage signals -> self-evolving usage edges (see self-evolution)
``retrieval``         hybrid search: FTS + vector, reciprocal-rank fusion
``tags``              tag vocabulary, auto-tagging with dedup and pending queue
``review``            review queue (confirm/reject suggestions, undo)
``chat``              LLM chat over the graph, session persistence
``jobs``              background job registry, progress, cancellation
``ollama_client``     one HTTP client for Ollama, chat + embeddings
``mcp_server``        MCP stdio server: tools + resources, one process per brain
``audit``             append-only audit log
``organize``          suggested file organization (advisory, apply-on-command)
``ingest/scanner``    folder walk, hashing, change detection, .brainignore
``ingest/extractors`` text + metadata per file type (pdf, docx, html, md, txt)
``ingest/chunker``    passage segmentation for embeddings
``ingest/notes``      document-note synthesis (LLM title/summary)
``ingest/drill``      facet breakdown of a document into labelled parts
``ingest/linker``     edge building: links, similar notes, cross-document
===================== ==================================================================

Ingestion pipeline
------------------

For every new or changed file:

1. **scan** — walk registered folders, hash contents, skip unchanged files.
2. **extract** — pull text + metadata (dates, titles) per file type.
3. **chunk** — segment into passages sized for the embedding model.
4. **embed** — batched embedding calls (failed embeds mark the file, they never
   block the rest).
5. **note** — one document note per file (LLM title + summary).
6. **validate** — refinement phase: the note is checked against its source text and
   stamped ``validated | questionable | refuted`` with issues; a refined summary is
   staged for review, never auto-applied.
7. **drill** — facet breakdown into parts (``idea``, ``method``, …) for files with
   enough substance; parts cross-link each other.
8. **link** — edges: explicit links, similar-note links, and cross-document links with
   quote/page evidence; rebuilt wholesale so no stale edges survive.

Request lifecycle
-----------------

1. ``main.user_ctx`` middleware scopes every ``/api`` request to a project via the
   ``X-Brain-Project`` header (identity tagging, not auth — run on a trusted net).
2. A route handler in ``routes.py`` validates input and calls one domain module.
3. ``db.conn()`` hands the call a per-thread SQLite connection (opened once,
   reused; nested uses share one transaction).
4. Responses are gzip-compressed above 1 KB.

Storage layout
--------------

.. code-block:: text

   /data/
     db/global.db            projects, folders, jobs
     users/<project>/brain.db    notes, files, edges, tags, vectors, chat
     users/<project>/vault/      generated artifacts
     users/<project>/uploads/    writable upload target
     brains.toml             optional registry of named brains

Self-evolution
--------------

The graph is never stale by design: links are rebuilt after every ingest, after
every drill, and by a periodic ``evolve`` job. Embedding failures heal on a
backoff loop instead of blocking ingestion.

It also adapts to *usage*: searches, note reads and LLM citations leave signals
that forge ``usage`` edges between notes people keep engaging with together, with
recency decay so abandoned patterns dissolve again. See :doc:`self-evolution`.

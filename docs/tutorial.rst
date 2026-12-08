Tutorial: from a pile of papers to a literature review
======================================================

This walkthrough takes a folder of research papers to a citation-ready literature
review, using the built-in web UI and an MCP-connected LLM. Budget ~30 minutes the
first time (most of it is model downloads and ingestion).

Prerequisites
-------------

- Docker with the Compose plugin (8 GB RAM recommended; a GPU helps but is optional)
- about 10 GB of disk for the models
- an MCP-capable LLM client (Claude Desktop, OpenCode, …) for the writing steps —
  everything before that works in the browser alone

Step 1 — start the stack
------------------------

.. code-block:: bash

   make up        # brain — models come from the shared box ollama (../ollama)
   make models    # pulls llama3.1:8b + embeddinggemma-2:440m into ollama

Open http://localhost:8000 — the sidebar switches between Graph, Notes, Search,
Chat, Tags, Files, Audit and Settings. The dropdown at the top of the sidebar
picks the active **project** (an isolated knowledge graph; see Step 7).

Step 2 — get the papers in (bulk)
---------------------------------

Two ways, both read-only over your originals:

- **UI**: *Files* → *upload* and multi-select every PDF. Each upload enqueues a job.
- **Folder**: mount a directory read-only in ``compose.yml`` (``/sources``) and run
  a scan (``make scan`` or the *scan* button). Only new or changed files are
  processed — everything is content-hashed, so re-scanning a 500-paper folder is
  cheap. Duplicates across folders are detected and reported.

For every paper the pipeline: extracts text and metadata, chunks it, embeds the
chunks, writes one **document note** (title + summary), and automatically
**drills** it into labelled parts:

================  =========================================================
facet             what it captures
================  =========================================================
``idea``          the core claims and concepts
``method``        how the work is done (models, algorithms, apparatus)
``metric``        numbers: results, benchmarks, measurements
``result``        reported outcomes and findings
``related-work``  what the paper positions itself against
``claim``         assertions worth citing or challenging
``question``      open questions the paper leaves
================  =========================================================

Richer papers get more parts; scanned PDFs without a text layer need OCR (not
bundled — see :doc:`architecture`).

Step 3 — understand the domain
------------------------------

The one-call orientation is ``GET /api/domain`` (or the MCP tool
``domain_overview``, same payload):

.. code-block:: bash

   curl -s localhost:8000/api/domain | python3 -m json.tool | head -40

It answers, without any LLM call: which documents exist and when they are from,
how the corpus breaks down by facet, what the key ideas are, which documents are
connected to which (with the quotes and pages that prove it), and the tag
vocabulary. In the UI, the *Map* page shows the same corpus with:

- **Communities** — cluster summaries with member notes and typed relations
- **Neighborhood** — typed relation sentences with evidence quotes + find-path
- **Outline** — a collapsible document → idea tree with summaries
- **Local graph** — a radial ego network per note (click to re-center)

Step 4 — find the connections (the lit-review engine)
-----------------------------------------------------

*Search* runs hybrid full-text + vector search (reciprocal-rank fusion). Open any
note to see its **connections**: every other note it relates to, each with both
passages quoted and their page numbers — the evidence you would put in a
``related work`` citation.

Try the review loop: *Review* hands you queued tag suggestions one at a time
(confirm / reject / undo). Confirmed tags feed clustering and search filters.

For idea exploration, drill your own synthesis note (``POST /api/notes/drill`` on
any selected notes) — the same facet breakdown applies to your own writing.

Step 5 — write with an LLM over MCP
-----------------------------------

Generate client config for every registered graph:

.. code-block:: bash

   python scripts/mcp_config.py --command "docker exec -i brain-app python -m app.mcp_server"

Paste the ``mcpServers`` output into your MCP client. The client now holds a
tool-reachable brain: ``domain_overview`` (orientation), ``search``, ``read_note``,
``list_notes`` (filter by facet), ``get_by_path``, ``list_tags``, ``backlinks``,
``find_connections``, ``note_context``, ``list_brains``, plus the resources
``brain://manifest``, ``brain://notes``, ``brain://domain``.

A productive first prompt is always orientation, then work:

.. code-block:: text

   Use domain_overview, then find_connections on the three most central papers.
   Draft a related-work section on <topic>, citing only sources that the graph
   links, with the quotes as evidence.

Because ``find_connections`` returns quotes and pages, the model cites what the
graph actually found instead of inventing references.

Step 6 — iterate
----------------

The graph evolves: every ingest, drill and tag change triggers link rebuilding,
and a periodic job keeps healing anything an offline model call missed. Re-run
``domain_overview`` after a new batch of uploads and the map has grown. It also
adapts to *how it is used*: searches, reads and LLM citations forge ``usage``
edges between notes people keep using together, and those edges fade when
attention moves on (see :doc:`self-evolution`).

Step 7 — projects and multiple graphs
-------------------------------------

- **Projects** (sidebar switcher, ``/api/projects``, ``X-Brain-Project`` header)
  isolate work: each project has its own notes, tags, graph and chats.
- **Named brains** (``/data/brains.toml``) register whole knowledge graphs — for
  example a project repo alongside your papers — and an LLM reaches each one with
  ``python -m app.mcp_server --brain <name>``. ``list_brains`` shows every
  registered graph and its stats.

See :doc:`architecture` for the storage layout and :doc:`api` for every endpoint.

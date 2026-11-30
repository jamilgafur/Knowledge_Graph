Efficiency notes
================

The codebase is optimized the way early console games were: every byte and every
cycle is budgeted, hot paths are measured before and after, and nothing is added
that a benchmark cannot justify. ``scripts/bench_sqlite.py`` reproduces the
database numbers below.

Storage engine
--------------

SQLite connection setup (``db.conn()``) applies three pragmas, measured on a
synthetic brain-shaped corpus (5,000 notes, 50,000 evidence-carrying edges, the
two hottest query shapes, 200 warm iterations). Absolute numbers vary by machine;
the delta between rows is the claim:

====================================================  ==========  ===========
pragma stack                                          median       p95
====================================================  ==========  ===========
defaults (pre-change)                                 21.06 ms    21.44 ms
``temp_store=MEMORY``                                 20.96 ms    21.56 ms
``+ mmap_size=256MB``                                 15.27 ms    15.41 ms
``+ synchronous=NORMAL`` (as shipped)                 15.31 ms    15.43 ms
====================================================  ==========  ===========

- **mmap 256MB** — reads come from mapped memory instead of read syscalls: the
  ~27% hot-query win. This is the RAM-vs-latency trade the stack makes; lower
  ``mmap_size`` if the box is tight.
- **temp_store=MEMORY** — sort/join scratch stays in RAM, so a query that spills
  never opens or fsyncs a temp file. Neutral on medians, removes the I/O spikes.
- **synchronous=NORMAL** — safe under WAL, skips most fsyncs on the write path.
- **WAL** — readers never block the writer (``schema.sql``).
- **One connection per thread, reused** — opening a connection and loading the
  vec extension per query was the hot-path cost; nested uses share one
  transaction. Think pooled DMA buffers: allocate once, reuse forever.

Ingestion and API
-----------------

- **Hash-based change detection** — a rescan reads hashes, never reprocesses
  unchanged files; a 500-paper folder that has not changed costs one hash pass.
- **Batched embeddings** — chunks go to the embedder in batches, and a failed
  embed marks the file instead of blocking the rest of the corpus.
- **GZip over 1 KB** — graph and notes payloads compress ~5x in flight.
- **Lazy imports** — heavy extractors load per file type on demand.

Frontend
--------

Route-level code splitting (``React.lazy``): the first paint loads the shell plus
the active page, and the force-graph library ships only on the Graph page.

===================================  ===========  ==============
bundle (production, vite)            before        after
===================================  ===========  ==============
initial shell JS                      426 KB       186 KB
per-page chunks                       (none)       0.3–6 KB
force-graph lib                       in shell     210 KB, Graph page only
===================================  ===========  ==============

Container
---------

- **Multi-stage build** — the node build stage never reaches the runtime image.
- **Digest-pinned bases** — reproducible builds, no surprise layers.
- **``pip --no-cache-dir --no-compile``** — the runtime sets
  ``PYTHONDONTWRITEBYTECODE=1``, so pip's ``.pyc`` files were dead weight:
  dropping them took the image from 871 MB to 794 MB (-9%).
- **Non-root, one process** — uvicorn runs a single worker; SQLite is the
  concurrency layer (WAL), no extra process pool to feed.

Reproducing
-----------

.. code-block:: bash

   python scripts/bench_sqlite.py          # database pragmas
   cd frontend && npm run build            # bundle sizes
   docker build -f backend/Dockerfile -t brain . && docker images brain

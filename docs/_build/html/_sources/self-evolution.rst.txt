Self-evolution: how the brain grows and adapts
==============================================

The brain evolves along two axes, and both are automatic:

1. **New information** — every uploaded file grows the graph: extraction →
   embedding → document note → automatic facet breakdown (idea, method, metric,
   related-work, …) → link rebuilding. The graph gets denser as the corpus does.
2. **Usage** — every search, note read, LLM citation and MCP read leaves a
   lightweight signal, and the signals forge and dissolve connections between
   notes. The graph gets shaped by attention.

The usage loop
--------------

.. code-block:: text

   searches · note reads · chat citations · MCP reads
        │  app/adapt.record()   one row per note per event
        ▼
   signals table (kind, note, session, event, timestamp)
        │  app/adapt.adapt()  on the evolve job (10 min) + POST /api/graph/evolve
        ▼
   usage edges  ── attention fades ──►  edges dissolve again

What ``adapt()`` does, deterministically (signals in, edges out):

- **co-engagement pairs** — notes surfaced together by the same search query or
  cited in the same chat turn form a pair. Each search call / chat turn is one
  event; a pair becomes a ``usage`` edge only after **two** shared events, because
  one co-occurrence is noise.
- **recency decay** — attention halves every 7 days. A pair that keeps getting
  co-engaged grows its weight; one that goes quiet loses it.
- **forgetting** — every ``adapt()`` rebuilds ``usage`` edges wholesale from the
  signals inside the 30-day window and prunes signals twice that old. Edges that
  attention abandoned disappear: the graph both grows *and* forgets.
- **bounded** — at most 200 usage edges, so attention patterns annotate the
  content graph and never crowd it out.

Where you see it
----------------

- **Graph page** — ``usage`` is an edge-kind toggle alongside wikilink/semantic:
  usage edges appear between notes people keep using together.
- **Domain map** (``GET /api/domain`` / MCP ``domain_overview``) — a ``usage``
  block: the notes currently being used most (with view/search/cite counts) and
  the queries pulling them up. This is the "what is hot right now" orientation
  on top of the static corpus map.
- **Audit log** — each ``evolve`` records signal/edge counts
  (``edges_rebuilt`` event).

Signals are captured at the interaction surfaces (REST, chat, MCP) and are
plain local rows — nothing leaves the machine.

New information adapts the graph too
------------------------------------

Ingestion is the other half. When new uploads land:

- their chunks get embeddings and link to whatever they are similar to —
  including weeks-old notes, which gain fresh connections without being touched;
- the automatic facet breakdown gives each paper the same vocabulary (idea,
  method, metric, …) so new and old notes interlink structurally;
- link rebuilding runs wholesale after every ingest and drill, so stale edges
  never survive a change;
- the periodic ``evolve`` job re-heals anything an offline model call missed.

Tuning knobs (``app/adapt.py``): ``WINDOW_DAYS`` (30), ``HALF_LIFE_DAYS`` (7),
``MIN_CO`` (2), ``MAX_EDGES`` (200). The signal kinds and their weights live in
``KINDS`` (a citation counts double a view).

Reproducing the loop locally
----------------------------

.. code-block:: bash

   # use the search endpoint twice, then evolve, then look at the domain map
   curl -s localhost:8000/api/search -H 'content-type: application/json' \
     -d '{"query": "attention mechanism"}' > /dev/null
   curl -s -X POST localhost:8000/api/graph/evolve
   curl -s localhost:8000/api/domain | python3 -m json.tool | sed -n '/"usage"/,/^  ]/p'

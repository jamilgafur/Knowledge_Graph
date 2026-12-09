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

- **Map page** — ``used-together`` relations show up in the Neighborhood view alongside
  link/similar/related: notes people keep using together are linked.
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
- the periodic ``evolve`` job re-heals anything an offline model call missed;
- after every drill, a relation-extraction pass writes **typed triples**
  (subject —predicate→ object) between the document and its parts. Predicates
  are self-composing: the model sees the relation kinds the corpus already uses
  and reuses one or mints a new ``snake_case`` kind, so the ontology grows with
  the corpus. Dangling subjects/objects are dropped — links never dangle.

The slow loop: consolidation
----------------------------

Once a day (``POST /api/graph/consolidate`` to run it now), a heavier pass runs
while the graph is idle — the equivalent of a sleep-consolidation cycle:

- **communities** — label propagation clusters densely connected notes; each
  cluster (size ≥ 2) becomes a row in the ``communities`` table with an
  LLM-written label and summary (the biggest 8 per run; the rest fall back to
  member titles). This is the *global* layer: MCP ``list_communities`` and the
  ``communities`` block of the domain map answer thematic questions across the
  whole corpus instead of single-fact lookups.
- **link prediction** — Adamic-Adar finds note pairs that share neighbors but
  have no direct edge; one batched LLM call judges which are real, and the
  confirmed ones are written as ``guessed`` edges (``is_inferred=1``, evidence
  records the shared neighbors and the rationale). Guessed edges are rewritten
  wholesale each run: a bad guess never survives the next consolidation.

Typed and committed edges survive the wholesale rebuilds of the computed kinds
(``link``/``similar``/``related``/``used-together``), which only replace their own.

Writing facts from a conversation
---------------------------------

With ``BRAIN_MCP_WRITES=1`` the MCP server also advertises ``commit_memory``,
so an LLM client can write a fact it learned mid-conversation into the graph
(subject/object become notes on first mention, the edge is audited, and a
repeat commit raises ``confidence`` instead of duplicating). Off by default:
the read-only MCP contract holds unless the operator opts in.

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

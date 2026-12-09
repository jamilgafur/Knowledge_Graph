second-brain
============

A self-contained knowledge graph for research papers. Point it at a folder of PDFs
and it extracts, summarizes and links everything on its own: every paper is broken
down into facets (ideas, methods, metrics, related work), connected to the other
papers by vector similarity *with the quotes and page numbers to prove it*, and
exposed to any MCP-capable LLM for literature review, idea exploration and writing.

.. toctree::
   :maxdepth: 2
   :caption: Contents

   tutorial
   architecture
   self-evolution
   performance
   api

What it does
------------

- **Ingests in bulk** — upload or mount a folder of papers; each file is hashed and
  only new or changed files are processed. Originals are never touched.
- **Breaks papers down** — an automatic drill produces parts labelled ``idea``,
  ``method``, ``metric``, ``result``, ``related-work``, ``claim``, ``question``.
- **Finds cross-document connections** — chunk-level vector search with both quotes
  and page numbers as evidence, plus explicit ``[[...]]`` links and tag links.
- **Evolves** — links are rebuilt after every ingest and on a periodic job.
- **Speaks MCP** — one stdio server per knowledge graph; tools and resources for
  search, notes, and a deterministic ``domain_overview`` map of the corpus.
- **Multiple projects** — each project (and each registered brain) is an
  independent graph; an LLM can be pointed at each by name.

Indices
-------

* :ref:`genindex`
* :ref:`modindex`

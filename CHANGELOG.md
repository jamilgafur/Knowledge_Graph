# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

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

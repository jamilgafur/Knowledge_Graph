# Contributing to second-brain

Thanks for your interest! second-brain is a small, deliberate codebase: it runs on modest
hardware, keeps dependencies minimal, and treats the audit trail as a first-class feature.
Please keep pull requests in that spirit.

## What we want

- Fixes and features that respect the invariants below.
- Tests that fail when the behavior breaks — this repo's gates are plain scripts, not a
  framework. Follow the existing style.
- No new dependencies without a reason stated in the PR. The current footprint is small on
  purpose.

## Core invariants (do not break)

1. **Source folders are read-only.** Nothing may write under a folder root
   (`BRAIN_SOURCES_ROOT`). All derived data lives in `BRAIN_DATA_DIR`
   (`users/<slug>/vault|organized`, global `db/`).
2. **User scope is the connection.** Per-user state lives in `/data/users/<slug>/brain.db`,
   resolved from `identity.current_user`; only users/folders/jobs live in `global.db`
   (via `db.gq/gone/grun`). Never add cross-Database joins — scope by which DB opens.
   Background threads must set `identity.current_user` explicitly (threads don't
   inherit the request context).
3. **Every LLM call goes through `app/ollama_client.chat()` / `embed()`** so the
   `llm_runs` table stays complete. Never call Ollama directly.
4. **Every mutation of brain state calls `app/audit.audit()`** (ingest, tags, retag,
   review, settings, chat, organize, MCP tool calls).
5. **Long-running work is a `jobs.submit()` job** — never inline in a request handler.
6. **Paths crossing a trust boundary are resolved and checked** to stay inside their
   root: folder rel paths under the sources root (`identity.add_folder`), file rel
   paths under their folder root (`organize.safe_source`).

### Conventions

- One level-0 note per source file; slug from title via `notes.unique_slug`.
- Note hierarchy: `notes.level` 0 (file) or 1 (drilled idea, `parent_id` set); level-1
  notes are created only by `ingest/drill.py`; re-drilling replaces them (idempotent);
  drilled notes inherit the parent's applied tags.
- `note_tags.pending=1` = model proposal awaiting review; `pending=0` = applied
  (`actor` says who: `user` or the model name).
- Edges are rebuilt (delete + recompute) after each ingest batch — keep it that way.
- Config is per-user TOML at `users/<slug>/config.toml` over shared `/data/config.toml`;
  `config.patch()` validates keys against `DEFAULTS`; when writing TOML, scalar keys must
  be written before `[table]` headers.
- sqlite-vec must be loaded into **every new connection** (`db.conn()` handles it).
- Review (swipe) cards: pending proposals first, then LLM suggestions; every swipe records
  to `review_history` with a snapshot for exact undo, and to `audit_log`.

### Performance invariants (measured on a 6-core CPU + 6GB GPU — don't regress)

- Ollama env (shared `../ollama/compose.yaml`): `OLLAMA_CONTEXT_LENGTH=8192`,
  `OLLAMA_KV_CACHE_TYPE=q8_0`,
  `OLLAMA_NUM_PARALLEL=1` (8B model fully on GPU, ~30 tok/s).
- SQLite: WAL + `synchronous=NORMAL` + 256MB mmap on every connection; `executemany`
  for batch inserts.
- JSON responses go through GZipMiddleware; OCR uses tesseract `--psm 6`.
- Scans are frame-budgeted by `scan_batch_limit`; `scanner.diff` re-targets files with
  `status != 'indexed'` so crashed scans self-heal on the next pass.

## Local setup

You only need Docker — all checks run in containers (no Python/Node on the host required):

```bash
git clone https://github.com/jgafur/second-brain.git
cd second-brain
make up        # brain — models come from the shared box ollama (../ollama)
```

### Running the same checks CI runs

| Check | Command | What it does |
|---|---|---|
| All offline gates | `make verify` | tests + lint + frontend build + docs |
| Unit + smoke tests | `make test` | Chunker/scanner/diff/drill-parsing logic, then extraction → DB → FTS → vector pipeline (no LLM) |
| Lint + format | `make lint` | `ruff check` (incl. the D1 docstring gate) + `ruff format --check` on the backend |
| Frontend type + build | `make fe-build` | `tsc --noEmit` + `vite build` |
| Docs | `make docs` | Sphinx build with warnings-as-errors (tutorial, architecture, API reference) |
| Live e2e gates | `./scripts/verify_e2e.sh` | Against a running stack: scan → search → tag/retag → chat citations → audit |

CI runs exactly these (plus dependency audits and the Docker image build), so green locally
means green in the pipeline.

## Development loop

```bash
make up                     # rebuild + start (your /data volume is preserved)
docker logs -f brain-app    # watch
```

- Backend: `backend/app/` (FastAPI). Run a single gate: `docker run --rm -v "$PWD/backend:/app" -w /app python:3.12-slim sh -c "pip install -q -r requirements.txt >/dev/null && python tests/test_core.py"`.
- Frontend: `frontend/src/`. The build stage compiles it into the image; for fast iteration
  use `npm run dev` in `frontend/` (vite proxies `/api` to `:8000`).
- **Never** add writes under the source mount. The read-only contract is the product.

## Pull request checklist

- [ ] `make verify` passes (tests + lint + frontend + docs)
- [ ] New behavior has a gate (test, e2e check, or an explicit `shortcut:` comment naming its limit)
- [ ] Public functions/classes carry a docstring that adds information (ruff D1 enforces presence; the docstrings feed the Sphinx API reference and OpenAPI)
- [ ] New user-facing setting: added to `config.DEFAULTS` + `public_settings()` + Settings page
- [ ] New LLM purpose strings are descriptive (they appear in `llm_runs.purpose`)
- [ ] README/docs updated if conventions or user-visible behavior changed
- [ ] No new dependencies (or a justification in the PR description)
- [ ] CHANGELOG.md updated under `Unreleased`

## Branch protection & releases

Branch protection is configured on the repository (required checks: `backend`, `frontend`,
`docker`; pull-request review before merge; no force-pushes to `main`).

Releases are cut by tagging: `git tag v0.2.0 && git push origin v0.2.0`. The
[release workflow](.github/workflows/release.yml) creates the GitHub Release automatically.
Keep the `CHANGELOG.md` `Unreleased` section current so release notes have content.

## Security

Please do **not** open public issues for security vulnerabilities — see
[SECURITY.md](SECURITY.md).

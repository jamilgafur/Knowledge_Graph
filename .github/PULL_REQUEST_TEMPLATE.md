## What this changes

<!-- One or two sentences: what is different after this PR, and why. -->

## Type

- [ ] Bug fix (regression in documented behavior)
- [ ] New feature (add to ROADMAP.md? link the issue)
- [ ] Docs
- [ ] Performance / tuning (include before/after numbers)
- [ ] Dependency change (justification required — footprint is small on purpose)

## Checklist

- [ ] `make verify` passes (unit + smoke gates)
- [ ] `make lint` passes (ruff check + format)
- [ ] `make fe-build` passes (frontend typecheck + build) — if frontend touched
- [ ] Live behavior verified with `./scripts/verify_e2e.sh` — if behavior changed
- [ ] New risky logic has a test that fails when it breaks
- [ ] New user-facing setting: `config.DEFAULTS` + `public_settings()` + Settings page
- [ ] Core invariants respected (see CONTRIBUTING.md: read-only source, LLM via client, mutations audited, jobs for long work)
- [ ] CHANGELOG.md updated under `Unreleased`

## Evidence

<!-- Test output, screenshots of the UI, before/after numbers for perf work. -->

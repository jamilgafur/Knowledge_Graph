#!/usr/bin/env bash
# Live gates against a running stack: health -> scan -> search -> tag/retag -> chat.
# Usage: ./scripts/verify_e2e.sh [base_url]   (default http://localhost:8000)
set -euo pipefail
BASE="${1:-http://localhost:8000}"
ok=0
say() { printf '  ok %s\n' "$1"; ok=$((ok+1)); }
die() { printf 'FAIL: %s\n' "$1" >&2; exit 1; }

health=$(curl -sf "$BASE/api/health") || die "health endpoint"
say "health: $health"

job=$(curl -sf -X POST "$BASE/api/scan" -H 'content-type: application/json' -d '{}' | python3 -c 'import sys,json;print(json.load(sys.stdin)["job_id"])')
say "scan submitted ($job)"
for i in $(seq 1 600); do
  st=$(curl -sf "$BASE/api/jobs/$job")
  status=$(echo "$st" | python3 -c 'import sys,json;print(json.load(sys.stdin)["status"])')
  [ "$status" = "done" ] && break
  [ "$status" = "error" ] && die "scan errored: $st"
  sleep 2
done
say "scan done"

stats=$(curl -sf "$BASE/api/stats")
python3 - "$stats" <<'PY'
import json, sys
s = json.loads(sys.argv[1])
assert s["files"] > 0 and s["notes"] > 0 and s["chunks"] > 0, f"empty brain: {s}"
assert s["llm_runs"] > 0 and s["audit_events"] > 0, "audit trail not recording"
PY
say "stats: $stats"

hits=$(curl -sf -X POST "$BASE/api/search" -H 'content-type: application/json' -d '{"query":"graphene raman"}')
[ "$(echo "$hits" | python3 -c 'import sys,json;print(len(json.load(sys.stdin)))')" -gt 0 ] || die "search empty"
say "search returns results"
echo "$hits" | python3 -c 'import sys,json;h=json.load(sys.stdin)[0];print("   top:",h["title"],"|",h["path"],"p",h["page"])'

tag=$(curl -sf -X POST "$BASE/api/tags" -H 'content-type: application/json' \
      -d '{"name":"materials","description":"Notes about materials science, graphene, spectroscopy"}')
rj=$(echo "$tag" | python3 -c 'import sys,json;print(json.load(sys.stdin)["retag_job_id"])')
say "tag created, retag job $rj"
for i in $(seq 1 900); do
  status=$(curl -sf "$BASE/api/jobs/$rj" | python3 -c 'import sys,json;print(json.load(sys.stdin)["status"])')
  [ "$status" = "done" ] && break
  [ "$status" = "error" ] && die "retag errored"
  sleep 3
done
tagged=$(curl -sf "$BASE/api/tags" | python3 -c 'import sys,json;t=[x for x in json.load(sys.stdin) if x["name"]=="materials"][0];print(t["note_count"])')
say "retag done: materials -> $tagged notes"

ans=$(curl -sf -X POST "$BASE/api/chat" -H 'content-type: application/json' \
      -d '{"message":"What 2D/G ratio indicates monolayer graphene? Cite your source."}')
echo "$ans" | python3 -c '
import sys, json
r = json.load(sys.stdin)
assert r["citations"], "no citations in: " + r["answer"][:200]
c = r["citations"][0]
print("  ok chat answered with citation ->", c["path"], "p", c["page"])
'

audit_rows=$(curl -sf "$BASE/api/audit?limit=5" | python3 -c 'import sys,json;print(json.load(sys.stdin)["total"])')
say "audit trail: $audit_rows events"

echo
echo "E2E PASSED ($ok gates)"

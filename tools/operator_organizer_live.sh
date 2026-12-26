#!/bin/sh
# Operator-controlled first-turn organizer evaluation. Private synthetic state;
# explicit account/billing confirmation; no provider or mutation retries here.
set +x
set -eu
umask 077
[ "$#" -eq 4 ] || [ "$#" -eq 5 ] || { echo 'Usage: sh tools/operator_organizer_live.sh EXPECTED_MANIFEST_SHA256 ORGANIZER_ARCHIVE CASE_LIMIT PACE_SECONDS [FINALIZED_PRIOR_BUNDLE]' >&2; exit 2; }
expected=$1; archive=$2; limit=$3; pace=$4
prior=${5:-}
case "$expected" in *[!0-9a-f]*|'') echo 'Invalid manifest digest.' >&2; exit 2;; esac
[ "${#expected}" -eq 64 ] || exit 2
case "$limit" in *[!0-9]*|'') echo 'Invalid case limit.' >&2; exit 2;; esac
case "$pace" in *[!0-9]*|'') echo 'Invalid pacing.' >&2; exit 2;; esac
[ "$limit" -ge 1 ] && [ "$limit" -le 40 ] && [ "$pace" -ge 1 ] && [ "$pace" -le 3600 ] || { echo 'Use 1–40 cases and 1–3600 seconds between cases.' >&2; exit 2; }
[ "${TWIGGY_GROQ_FREE_TIER_CONFIRMED:-}" = YES ] || { echo 'Verify model access, limits and the no-paid-billing condition first.' >&2; exit 2; }
[ -n "${GROQ_API_KEY:-}" ] || { echo 'GROQ_API_KEY is unavailable in the operator environment.' >&2; exit 2; }
ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd -P)
archive=$(realpath "$archive")
[ -f "$archive" ] || { echo 'Organizer archive unavailable.' >&2; exit 2; }
case "$archive" in "$ROOT"/*) echo 'Keep the organizer archive outside the source tree.' >&2; exit 2;; esac
PY=${TWIGGY_OPERATOR_PYTHON:?Set TWIGGY_OPERATOR_PYTHON to the verified interpreter}
SITE=${TWIGGY_OPERATOR_SITE_PACKAGES:?Set TWIGGY_OPERATOR_SITE_PACKAGES to the verified dependency tree}
RUNTIME=${TWIGGY_OPERATOR_RUNTIME_DIR:?Set TWIGGY_OPERATOR_RUNTIME_DIR to the verified runtime}
PRIVATE=${TWIGGY_PRIVATE_EVIDENCE_DIR:?Set TWIGGY_PRIVATE_EVIDENCE_DIR to an owner-only directory}
[ -x "$PY" ] && [ -d "$SITE" ] && [ -d "$PRIVATE" ] || { echo 'Verified runtime or private evidence directory unavailable.' >&2; exit 2; }
[ "$(stat -c %u "$PRIVATE")" = "$(id -u)" ] && [ "$(stat -c %a "$PRIVATE")" = 700 ] || { echo 'Private evidence directory must be owner-only.' >&2; exit 2; }
cd "$ROOT"
[ "$(sha256sum source-manifest.sha256 | cut -d ' ' -f 1)" = "$expected" ] || { echo 'Source manifest fingerprint mismatch.' >&2; exit 2; }
sha256sum -c source-manifest.sha256 --quiet
/usr/bin/python3 "$RUNTIME/verify_private_runtime.py" "$RUNTIME"
/usr/bin/python3 "$RUNTIME/verify_tree.py" "$SITE" "$RUNTIME/python-site-packages.sha256"
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$SITE" "$PY" -m tools.check_locked_dependencies
unset TWIGGY_GROQ_FALLBACK_PROVIDER TWIGGY_RECOVERY_REFERENCE TWIGGY_PLANNED_RECOVERY_PILOT TWIGGY_CITY_DISCOVERY_MAX_CANDIDATES TWIGGY_DEV_DB TWIGGY_CATALOG_SOURCE TWIGGY_MCP_URL OPENAI_API_KEY OPENAI_MODEL
TWIGGY_PROVIDER=groq; GROQ_MODEL=openai/gpt-oss-120b; PYTHONDONTWRITEBYTECODE=1; PYTHONNOUSERSITE=1; PYTHONPATH="$SITE:$ROOT"; NO_PROXY='127.0.0.1,localhost'
no_proxy=$NO_PROXY
export TWIGGY_PROVIDER GROQ_MODEL PYTHONDONTWRITEBYTECODE PYTHONNOUSERSITE PYTHONPATH NO_PROXY no_proxy
bundle=$(mktemp -d "$PRIVATE/phase-a2-organizer-live.XXXXXXXX")
printf 'Private evidence directory: %s\n' "$bundle"
printf '%s\n' "$expected" > "$bundle/source-manifest-sha256.txt"
printf '%s\n' "$GROQ_MODEL" > "$bundle/configured-model.txt"
sha256sum "$archive" | cut -d ' ' -f 1 > "$bundle/archive-sha256.txt"
server=
finish() {
  status=$?
  trap - EXIT HUP INT TERM
  if [ -n "$server" ]; then kill "$server" 2>/dev/null || true; wait "$server" 2>/dev/null || true; fi
  source_ok=0
  sha256sum -c source-manifest.sha256 --quiet || source_ok=1
  source_after=$(sha256sum source-manifest.sha256 | cut -d ' ' -f 1) || source_after=unavailable
  [ "$source_after" = "$expected" ] || source_ok=1
  printf '%s\n' "$source_ok" > "$bundle/source-after.exit"
  printf '%s\n' "$source_after" > "$bundle/source-after-sha256.txt"
  [ "$source_ok" -eq 0 ] || status=1
  archive_after=$(sha256sum "$archive" | cut -d ' ' -f 1) || archive_after=unavailable
  printf '%s\n' "$archive_after" > "$bundle/archive-after-sha256.txt"
  [ "$archive_after" = "$(cat "$bundle/archive-sha256.txt")" ] || status=1
  /usr/bin/python3 "$RUNTIME/verify_tree.py" "$SITE" "$RUNTIME/python-site-packages.sha256" > "$bundle/runtime-after.log" 2>&1 || status=1
  printf '%s\n' "$status" > "$bundle/runner.exit"
  printf 'Runner exit status: %s. Inspect all private outcomes; exit status is not an accuracy score.\n' "$status"
  exit "$status"
}
trap finish EXIT
trap 'exit 130' INT
trap 'exit 143' HUP TERM
"$PY" - <<'PY' > "$bundle/model-discovery.txt"
import os, sys, httpx
try:
    r=httpx.get('https://api.groq.com/openai/v1/models',
                headers={'Authorization':'Bearer '+os.environ['GROQ_API_KEY']}, timeout=20)
    ok=r.status_code==200 and any(isinstance(x,dict) and x.get('id')==os.environ['GROQ_MODEL']
                                 for x in r.json().get('data',[]))
except Exception:
    ok=False
if not ok:
    print('Configured model discovery failed; no evaluation was started.')
    sys.exit(1)
print('Configured model appeared in the authenticated account model list.')
PY
"$PY" -m tools.import_organizer "$archive" --output "$bundle/import-audit.json" --database "$bundle/catalog.sqlite3" --availability listed > "$bundle/import.log" 2>&1
if [ -n "$prior" ]; then
  ids=$("$PY" -m tools.organizer_resume "$prior" "$PRIVATE" "$expected" "$archive" "$limit")
else
  ids=$("$PY" - "$archive" "$limit" <<'PY'
from evals.organizer_discovery import load_cases
import sys
cases=load_cases(sys.argv[1])[:int(sys.argv[2])]
if len(cases)!=int(sys.argv[2]): raise SystemExit('Not enough cases in archive')
print(','.join(str(case['id']) for case in cases))
PY
)
fi
port=$("$PY" -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1]); s.close()')
correlation=$("$PY" -c 'import secrets; print(secrets.token_hex(16))')
TWIGGY_DEV_DB="$bundle/catalog.sqlite3"; TWIGGY_CATALOG_SOURCE=organizer-v1; TWIGGY_MCP_URL="http://127.0.0.1:$port/mcp"
export TWIGGY_DEV_DB TWIGGY_CATALOG_SOURCE TWIGGY_MCP_URL
"$PY" -m tools.organizer_diagnostic_server --database "$TWIGGY_DEV_DB" --journal "$bundle/provider.jsonl" --archive "$archive" --ids "$ids" --correlation "$correlation" --port "$port" > /dev/null 2>&1 &
server=$!
"$PY" - "$port" <<'PY'
import sys,time,urllib.request
opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
for _ in range(100):
    try:
        with opener.open('http://127.0.0.1:'+sys.argv[1]+'/health',timeout=.5) as response:
            if response.status==200: break
    except OSError: time.sleep(.1)
else: raise SystemExit('Local application readiness failed.')
PY
"$PY" -m evals.organizer_tasks "$archive" --url "http://127.0.0.1:$port" --provider groq --ids "$ids" --limit 40 --inter-case-seconds "$pace" --output "$bundle/results.json" --diagnostics "$bundle/diagnostics.jsonl" --allow-loopback-http > "$bundle/summary.json"

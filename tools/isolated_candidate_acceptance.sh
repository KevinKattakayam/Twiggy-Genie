#!/bin/sh
# Execute only in a verified loopback-only container with /work read-only and
# /evidence an empty private writable mount. No live model calls are permitted.
set -eu
umask 077
cd /work
PYTHON=/opt/twiggy-env/bin/python
EVIDENCE=/evidence
SERVER_PID=
cleanup_server() {
  if [ -n "$SERVER_PID" ]; then
    kill "$SERVER_PID" 2>/dev/null || true
    wait "$SERVER_PID" 2>/dev/null || true
    SERVER_PID=
  fi
}
trap cleanup_server EXIT HUP INT TERM
test "$(id -u)" -ne 0
test -d "$EVIDENCE"
test -z "$(ls -A "$EVIDENCE")"
"$PYTHON" -m tools.loopback_namespace_probe
"$PYTHON" -m tools.check_locked_dependencies
command -v node >/dev/null
command -v google-chrome >/dev/null
node -e 'if(typeof WebSocket!=="function")process.exit(1)'
run() {
  name=$1; shift
  if /usr/bin/time -f 'elapsed_seconds=%e max_rss_kib=%M' "$@" >"$EVIDENCE/$name.log" 2>&1; then
    printf '0\n' >"$EVIDENCE/$name.exit"
  else
    code=$?; printf '%s\n' "$code" >"$EVIDENCE/$name.exit"; exit "$code"
  fi
}
seed() {
  dir=$1; mkdir -m 700 "$dir"
  "$PYTHON" -m tools.import_catalog --format json \
    --mapping data/fixtures/independent_catalog/mapping.json \
    --restaurants data/fixtures/independent_catalog/restaurants.json \
    --dishes data/fixtures/independent_catalog/dishes.json \
    --source independent-synthetic-v1 --availability strict \
    --database "$dir/catalog.sqlite3" --audit "$dir/import-audit.json"
}
ready() {
  "$PYTHON" -c '
import time,urllib.request
opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
for _ in range(100):
    try:
        with opener.open("http://127.0.0.1:18884/ready",timeout=.5) as response:
            if response.status==200: break
    except OSError: time.sleep(.1)
else: raise SystemExit("Server readiness timed out")
'
}
run regression "$PYTHON" -m unittest discover -s backend/tests -q
run catalog-evaluation "$PYTHON" -m evals.generalization
run ranking-evaluation "$PYTHON" -m evals.recommendation_ranking
run flagship-connected "$PYTHON" -m tools.connected_flagship_acceptance --output "$EVIDENCE/flagship-connected" --port 18883
run recommendation-connected "$PYTHON" -m tools.connected_recommendation_acceptance --output "$EVIDENCE/recommendation-connected" --port 18885
seed "$EVIDENCE/flagship-browser"
"$PYTHON" -m tools.connected_flagship_acceptance --serve --output "$EVIDENCE/flagship-browser" \
  --database "$EVIDENCE/flagship-browser/catalog.sqlite3" --port 18884 >"$EVIDENCE/flagship-browser-server.log" 2>&1 &
SERVER_PID=$!
ready
TWIGGY_BROWSER_PYTHON="$PYTHON"; export TWIGGY_BROWSER_PYTHON
run flagship-browser node tools/browser_flagship_smoke.mjs http://127.0.0.1:18884 "$EVIDENCE/flagship-browser" "$EVIDENCE/flagship-browser/catalog.sqlite3"
cleanup_server
seed "$EVIDENCE/recommendation-browser"
TWIGGY_PROVIDER=demo TWIGGY_DEV_DB="$EVIDENCE/recommendation-browser/catalog.sqlite3" \
  TWIGGY_CATALOG_SOURCE=independent-synthetic-v1 TWIGGY_MCP_URL=http://127.0.0.1:18884/mcp \
  "$PYTHON" -m uvicorn backend.app:app --host 127.0.0.1 --port 18884 --no-access-log >"$EVIDENCE/recommendation-browser-server.log" 2>&1 &
SERVER_PID=$!
ready
run recommendation-browser node tools/browser_recommendation_smoke.mjs http://127.0.0.1:18884 "$EVIDENCE/recommendation-browser" "$EVIDENCE/recommendation-browser/catalog.sqlite3"
cleanup_server
printf '%s\n' 'All prepared bounded checks completed; evaluate each result and manifest before accepting.'

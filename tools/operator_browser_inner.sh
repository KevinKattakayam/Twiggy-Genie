#!/bin/sh
# Invoked only inside operator_browser_acceptance.sh's no-network namespace.
set -eu
umask 077
[ "$#" -eq 3 ] || exit 2
ROOT=$1
OUT=$2
NODE=$3
PY=${TWIGGY_OPERATOR_PYTHON:?Set TWIGGY_OPERATOR_PYTHON to the verified interpreter}
SITE=${TWIGGY_OPERATOR_SITE_PACKAGES:?Set TWIGGY_OPERATOR_SITE_PACKAGES to the verified dependency tree}
cd "$ROOT"
PYTHONDONTWRITEBYTECODE=1; PYTHONPATH="$SITE"; TWIGGY_BROWSER_PYTHON="$PY"; TWIGGY_CHROME=/usr/bin/google-chrome
export PYTHONDONTWRITEBYTECODE PYTHONPATH TWIGGY_BROWSER_PYTHON TWIGGY_CHROME
server=
cleanup() { if [ -n "$server" ]; then kill "$server" 2>/dev/null || true; wait "$server" 2>/dev/null || true; fi; }
trap cleanup EXIT HUP INT TERM
seed() {
  dir=$1; mkdir -m 700 "$dir"
  "$PY" -m tools.import_catalog --format json --mapping data/fixtures/independent_catalog/mapping.json \
    --restaurants data/fixtures/independent_catalog/restaurants.json --dishes data/fixtures/independent_catalog/dishes.json \
    --source independent-synthetic-v1 --availability strict --database "$dir/catalog.sqlite3" --audit "$dir/import-audit.json" > "$dir/import.log"
}
ready() {
  "$PY" -c 'import time,urllib.request
for _ in range(100):
 try:
  if urllib.request.urlopen("http://127.0.0.1:18884/ready",timeout=.5).status==200: break
 except OSError: time.sleep(.1)
else: raise SystemExit("Application readiness timed out")'
}
seed "$OUT/flagship"
"$PY" -m tools.connected_flagship_acceptance --serve --output "$OUT/flagship" --database "$OUT/flagship/catalog.sqlite3" --port 18884 > "$OUT/flagship/server.log" 2>&1 & server=$!
ready
"$NODE" tools/browser_flagship_smoke.mjs http://127.0.0.1:18884 "$OUT/flagship" "$OUT/flagship/catalog.sqlite3" > "$OUT/flagship/browser.log" 2>&1
cleanup;server=
seed "$OUT/recommendation"
TWIGGY_PROVIDER=demo TWIGGY_DEV_DB="$OUT/recommendation/catalog.sqlite3" TWIGGY_CATALOG_SOURCE=independent-synthetic-v1 TWIGGY_MCP_URL=http://127.0.0.1:18884/mcp \
  "$PY" -m uvicorn backend.app:app --host 127.0.0.1 --port 18884 --no-access-log > "$OUT/recommendation/server.log" 2>&1 & server=$!
ready
"$NODE" tools/browser_recommendation_smoke.mjs http://127.0.0.1:18884 "$OUT/recommendation" "$OUT/recommendation/catalog.sqlite3" > "$OUT/recommendation/browser.log" 2>&1
cleanup;server=
echo 'Browser scripts completed; inspect both private results and screenshots.'

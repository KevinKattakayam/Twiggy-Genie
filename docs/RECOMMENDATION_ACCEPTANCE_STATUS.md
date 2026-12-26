> **Historical snapshot:** This document records a prepared acceptance plan for an earlier revision. Later connected checks exist, but this text is not current-candidate acceptance evidence. Consult the current release evidence and limitations before relying on it.

# Ordinary recommendation acceptance: prepared, not executed

The dedicated runners in this revision are bounded checks, not full Phase A2
acceptance. They use independently mapped synthetic fixtures and actual local
application, SQLite and MCP paths. The prepared connected scenario now includes
a stricter Jain requirement, preservation of an unaffected selection, reviewed
repair, stale checkout rejection and an authenticated server-restart resume.
The prepared browser scenario includes page refresh and the same bounded repair
flow, but not server restart and re-authentication. Neither has been executed,
so those are intended assertions rather than evidence of success. Other
refinement forms remain outside their scope. They must not be substituted for
the missing full workflow or for advanced flagship acceptance. The connected
runner labels successful bounded execution `PARTIAL_PASS`; the browser runner
records its missing coverage in `not_covered`.

Run the following only inside a separately established, operator-authorized
loopback-only network namespace or container. Both runners fail before starting
work if the network preflight does not pass. The image or environment must
already contain the locked Python dependencies; the browser check also needs
an installed Chrome, Node with `WebSocket` support, and the browser runtime
libraries. Do not pull images or install packages as part of this procedure.
Outputs are private disposable evidence outside the source tree.

Connected bounded check, from the project directory inside that environment:

```sh
umask 077
TWIGGY_EVIDENCE="$(mktemp -d /tmp/twiggy-recommendation.XXXXXXXX)"
/opt/twiggy-env/bin/python -m tools.loopback_namespace_probe
/opt/twiggy-env/bin/python -m tools.connected_recommendation_acceptance \
  --output "$TWIGGY_EVIDENCE/connected" --port 18885
```

Browser bounded check, from the project directory inside the same kind of
isolated environment. The server uses the demo provider and a disposable
synthetic database. The trap terminates only the server started below. Chrome
owns a temporary profile which the browser runner removes after exit.

```sh
umask 077
TWIGGY_BROWSER_EVIDENCE="$(mktemp -d /tmp/twiggy-recommendation-browser.XXXXXXXX)"
/opt/twiggy-env/bin/python -m tools.loopback_namespace_probe
/opt/twiggy-env/bin/python -m tools.import_catalog --format json \
  --mapping data/fixtures/independent_catalog/mapping.json \
  --restaurants data/fixtures/independent_catalog/restaurants.json \
  --dishes data/fixtures/independent_catalog/dishes.json \
  --source independent-synthetic-v1 --availability strict \
  --database "$TWIGGY_BROWSER_EVIDENCE/catalog.sqlite3" \
  --audit "$TWIGGY_BROWSER_EVIDENCE/import-audit.json"
env -i PATH=/usr/bin:/bin HOME="$TWIGGY_BROWSER_EVIDENCE" TWIGGY_PROVIDER=demo \
  TWIGGY_DEV_DB="$TWIGGY_BROWSER_EVIDENCE/catalog.sqlite3" \
  TWIGGY_CATALOG_SOURCE=independent-synthetic-v1 \
  TWIGGY_MCP_URL=http://127.0.0.1:18885/mcp NO_PROXY='*' \
  /opt/twiggy-env/bin/python -m uvicorn backend.app:app --host 127.0.0.1 \
  --port 18885 --no-access-log >"$TWIGGY_BROWSER_EVIDENCE/server.log" 2>&1 &
TWIGGY_SERVER_PID=$!
trap 'kill "$TWIGGY_SERVER_PID" 2>/dev/null || true; wait "$TWIGGY_SERVER_PID" 2>/dev/null || true' EXIT
/opt/twiggy-env/bin/python -c '
import time, urllib.request
for _ in range(100):
    try:
        with urllib.request.urlopen("http://127.0.0.1:18885/ready", timeout=.5) as response:
            if response.status == 200: break
    except OSError: time.sleep(.1)
else: raise SystemExit("Server readiness timed out")
'
TWIGGY_BROWSER_PYTHON=/opt/twiggy-env/bin/python node tools/browser_recommendation_smoke.mjs \
  http://127.0.0.1:18885 "$TWIGGY_BROWSER_EVIDENCE" "$TWIGGY_BROWSER_EVIDENCE/catalog.sqlite3"
```

Do not interpret a failed command as acceptance. No unisolated fallback is
authorized. Neither runner generates the frozen
before-and-after source manifests required for independent acceptance.

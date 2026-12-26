# Targeted current-revision allergen acceptance

Operator-run only after reviewing changes and confirming account quota. This
uses a fresh independent synthetic catalog, not organizer records. Expected
behavior is deterministic, with no provider completion. If routing regresses,
the configured provider could be called; do not run without quota approval.
No orders are placed and no cart is edited. The first chat is bound to the
existing private single-session diagnostic collector; the second is inspected
through its structured event stream. Keep all outputs and cookies private.

Terminal 1 (stop any server using port 18886 first):

```bash
cd "$TWIGGY_PROJECT_DIR"
set -eu
: "${GROQ_API_KEY:?Export the existing Groq credential privately first}"
umask 077
RUN_DIR="$(mktemp -d /tmp/twiggy-allergen-check.XXXXXXXX)"
export RUN_DIR
/tmp/twiggy-env/bin/python - <<'PY'
import json,os
from pathlib import Path
root=Path('data/fixtures/independent_catalog'); out=Path(os.environ['RUN_DIR'])
dishes=json.loads((root/'dishes.json').read_text())
dish=next(x for x in dishes if x['sku']=='nl-200')
assert dish['label']=='Chili Tofu Noodles' and 'soy' in dish['allergen_tags']
dish['label']='Chili Tofu Noodles (Regular)'
(out/'synthetic-dishes.json').write_text(json.dumps(dishes))
PY
/tmp/twiggy-env/bin/python -m tools.import_catalog --format json \
  --mapping data/fixtures/independent_catalog/mapping.json \
  --restaurants data/fixtures/independent_catalog/restaurants.json \
  --dishes "$RUN_DIR/synthetic-dishes.json" --source independent-synthetic-v1 \
  --availability strict --audit "$RUN_DIR/import-audit.json" --database "$RUN_DIR/catalog.sqlite3"
BASE="$HOME/twiggy-private-evidence"
POINTER="$(mktemp "$BASE/.allergen-pointer.XXXXXXXX")"
printf '%s\n' "$RUN_DIR" > "$POINTER"
mv -f "$POINTER" "$BASE/current-allergen-check-path"
CORRELATION="$(/tmp/twiggy-env/bin/python -c 'import secrets; print(secrets.token_hex(16))')"
export TWIGGY_DEV_DB="$RUN_DIR/catalog.sqlite3" TWIGGY_CATALOG_SOURCE=independent-synthetic-v1
export TWIGGY_PROVIDER=groq TWIGGY_MCP_URL=http://127.0.0.1:18886/mcp GROQ_MODEL=openai/gpt-oss-120b
/tmp/twiggy-env/bin/python -m tools.live_intent_diagnostic_server \
  --database "$TWIGGY_DEV_DB" --journal "$RUN_DIR/provider.jsonl" \
  --correlation "$CORRELATION" --port 18886
```

Terminal 2, after server readiness:

```bash
cd "$TWIGGY_PROJECT_DIR"
set -eu
umask 077
RUN_DIR="$(cat "$HOME/twiggy-private-evidence/current-allergen-check-path")"
curl -fsS -c "$RUN_DIR/cookies" -H 'X-Twiggy-Request: 1' -H 'Content-Type: application/json' \
  -d '{"city":"Jaipur","diet":"veg","allergens":["soy"],"budget":500}' \
  http://127.0.0.1:18886/api/genie/session > "$RUN_DIR/session.json"
curl -fsS -b "$RUN_DIR/cookies" -H 'X-Twiggy-Request: 1' -H 'Content-Type: application/json' \
  -d '{"message":"I want Chili Tofu Noodles"}' http://127.0.0.1:18886/api/genie/chat > "$RUN_DIR/variant.sse"
curl -fsS -b "$RUN_DIR/cookies" -H 'X-Twiggy-Request: 1' -H 'Content-Type: application/json' \
  -d '{"message":"Noodles food, I am allergic to soy"}' http://127.0.0.1:18886/api/genie/chat > "$RUN_DIR/cuisine.sse"
curl -fsS -b "$RUN_DIR/cookies" http://127.0.0.1:18886/api/genie/state > "$RUN_DIR/state.json"
export RUN_DIR
/tmp/twiggy-env/bin/python - <<'PY'
import json,os
from pathlib import Path
from evals.organizer_tasks import parse_events
p=Path(os.environ['RUN_DIR'])
a=parse_events((p/'variant.sse').read_text()); b=parse_events((p/'cuisine.sse').read_text())
rows=[json.loads(line) for line in (p/'provider.jsonl').read_text().splitlines()]
state=json.loads((p/'state.json').read_text())
assert any(x.get('event')=='allergen_request_guard' and x.get('reason')=='ALLERGEN_MATCH' for x in rows)
assert not any(x.get('event') in ('provider_completion','provider_failure') for x in rows)
assert not a.get('error') and not b.get('error')
for events in (a,b):
    dishes=[d for event in events.get('recommendations',[]) for r in event.get('restaurants',[]) for d in r.get('matching_dishes',[])]
    assert any(d.get('id')=='nl-201' for d in dishes)
    assert all(d.get('id')!='nl-200' and isinstance(d.get('allergens'),list) and 'soy' not in d['allergens'] for d in dishes)
assert state['cart']['items']==[] and state['cart']['cart_version']==0 and state['order_id'] is None
print('PASS: synthetic variant conflict, compatible cuisine candidate, unchanged cart and no order')
print('First turn had deterministic guard and no recorded provider completion; inspect second turn separately.')
PY
```

The journal covers only the first turn. The second is expected to be
deterministic, but this journal cannot independently prove that; an absence of
errors or a token count alone is not proof of provider provenance. Stop the
server with Ctrl-C. Do not publish the private files or reuse the cookies.

For these examples, set `TWIGGY_PROJECT_DIR` to the reviewed local source directory. Historical results are not current deployment acceptance.

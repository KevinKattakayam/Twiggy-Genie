# Catalog adapters

Commerce, policy, MCP and Genie use one normalized restaurant/dish model.
`tools.import_organizer` remains the organizer-v1 source adapter. For another
source, `tools.import_catalog` accepts JSON arrays or a CSV file pair and an
explicit JSON mapping. Source names, city names and enum values are not
restricted to organizer-v1 vocabularies.

The normalized dish fields are `id`, `restaurant_id`, `name`, `kind`
(`veg`, `egg`, `meat`, or `unknown`), `jain_friendly`, `allergens`,
`price_paise`, `prep_minutes`, `spice_level`, `rating`, `available`, and
`availability_source`. Restaurants have `id`, `name`, `city`, `cuisine`,
`open`, optional `rating`, `latitude`, `longitude`, `open_hours`, and `dishes`.
Missing allergen arrays remain `null`; an explicit empty array remains empty.
Missing and invalid spice, coordinates, preparation and opening hours are
reported by the private import audit and remain unknown in the usable record.
Invalid IDs, required restaurant status, dish identity, references and prices
are rejected. Unknown availability fails closed unless the operator chooses
the visible `--availability listed` simulator assumption. This never changes
explicitly false or invalid availability.

Example with the independent, invented fixture (not organizer or real data):

```sh
umask 077
RUN_DIR=/tmp/twiggy-independent-catalog
mkdir -m 700 "$RUN_DIR"
python3 -m tools.import_catalog \
  --format json \
  --mapping data/fixtures/independent_catalog/mapping.json \
  --restaurants data/fixtures/independent_catalog/restaurants.json \
  --dishes data/fixtures/independent_catalog/dishes.json \
  --source independent-synthetic-v1 --availability strict \
  --audit "$RUN_DIR/import-audit.json" \
  --database "$RUN_DIR/catalog.sqlite3"
```

Run that database through the same app and MCP server by selecting it
explicitly at startup:

```sh
TWIGGY_DEV_DB="$RUN_DIR/catalog.sqlite3" \
TWIGGY_CATALOG_SOURCE=independent-synthetic-v1 \
TWIGGY_PROVIDER=demo TWIGGY_MCP_URL=http://127.0.0.1:8001/mcp \
python3 -m uvicorn backend.app:app --host 127.0.0.1 --port 8001 --workers 1
```

The startup check rejects a missing or differently sourced selected database;
it does not fall back to the bundled fixture. Import and audit outputs are
create-only files so repeated imports cannot overwrite a previous run or
database. Availability and ETA remain simulation/listing facts, never live
stock or delivery promises.

## Disposable connected typed-workflow smoke

`tools.independent_connected_smoke` exercises the independent catalog through
actual authenticated Genie HTTP endpoints, including reviewed allocation,
synthetic stock disruption, reviewed repair and separate simulated checkout.
It directly changes availability in the supplied SQLite database, so use a
fresh disposable database and never point it at a shared or organizer DB. It
requires the deterministic demo provider, an empty users table and loopback.
It does not exercise natural-language meal extraction or a browser. For example,
with the isolated server from the commands above running and the project virtual environment activated:

```sh
python -m tools.independent_connected_smoke \
  --url http://127.0.0.1:8001 --database "$RUN_DIR/catalog.sqlite3"
```

The runner restores the simulated catalog change in a `finally` block, but a
force-killed process can interrupt restoration. Discard the database after use.

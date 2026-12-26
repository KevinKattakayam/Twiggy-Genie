# Isolated PostgreSQL workflow pilot

`backend/postgres_workflow_pilot.py` is an isolated experiment, not the Genie application storage backend. It uses system `libpq`, bound parameters and a separate `twiggy_workflow_pilot` schema. It exercises owner-scoped workflow records, transactional lease acquisition and fencing, one unresolved provider reservation at a time, cancellation and reported or unknown usage. Estimates are not a monetary billing limit. A reservation with no observed outcome remains charged and blocks subsequent admission.

The pilot does not implement account authentication, cart and order storage, group checkout, external merchant operations, provider-level quotas or independent disaster recovery. It is not a migration from SQLite and must not be used with a production database. The test creates persistent synthetic rows; use a disposable database and remove it after the test.

With a separately provisioned disposable PostgreSQL instance and a trusted local connection string, run:

```sh
TWIGGY_PG_PILOT_TEST_DSN='<disposable local DSN>' python3 -m unittest backend.tests.test_postgres_workflow_pilot -q
```

The tests require permission to access the PostgreSQL socket and system `libpq`. No live provider, external billing or production data is involved. PostgreSQL acceptance is limited to this pilot's tested paths; the application remains SQLite-backed.

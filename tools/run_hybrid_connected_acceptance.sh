#!/bin/sh
# Entrypoint for the existing independently isolated /runtime environment.
# The operator must mount a verified source snapshot read-only at /work and a
# new private writable directory at /evidence. No isolation fallback exists.
set -eu
umask 077
expected=${1:?Supply the exact source manifest SHA-256}
case "$expected" in *[!0-9a-f]*|'') echo 'Invalid source fingerprint' >&2; exit 2;; esac
test "${#expected}" -eq 64
cd /work
test "$(id -u)" -ne 0
test ! -w /work
test -d /evidence
test -z "$(ls -A /evidence)"
/runtime/preflight.sh backend
/opt/twiggy-env/bin/python -c 'import hashlib,sys; from tools.source_manifest import manifest; assert hashlib.sha256(manifest().encode()).hexdigest()==sys.argv[1], "Source fingerprint mismatch"' "$expected"
run() {
  name=$1; shift
  if /usr/bin/time -f 'elapsed_seconds=%e max_rss_kib=%M' "$@" >"/evidence/$name.log" 2>&1; then
    printf '0\n' >"/evidence/$name.exit"
  else
    code=$?; printf '%s\n' "$code" >"/evidence/$name.exit"; exit "$code"
  fi
}
run scoped-focused /opt/twiggy-env/bin/python -m unittest -q \
  backend.tests.test_conflict_diagnosis backend.tests.test_pareto_repair backend.tests.test_meal_intent backend.tests.test_intent_graph \
  backend.tests.test_scoped_repair_evaluation backend.tests.test_connected_scoped_acceptance \
  backend.tests.test_provider_resilience_27 backend.tests.test_provider_orchestration_29 backend.tests.test_provider_fallback_30 backend.tests.test_provider_continuation_31 backend.tests.test_workflow_context_32 backend.tests.test_cart_operation_33 backend.tests.test_cart_lifecycle_34 backend.tests.test_direct_mcp_lifecycle_35 backend.tests.test_http_concurrency_27 backend.tests.test_receipt_boundaries_26
run hybrid-connected /opt/twiggy-env/bin/python -m tools.connected_hybrid_optimization_acceptance \
  --output /evidence/scoped-connected --port 18887 --expected-manifest-sha256 "$expected" --spice-only

run evaluation-registry /opt/twiggy-env/bin/python -m evals.registry_27

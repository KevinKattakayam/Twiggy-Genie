#!/bin/sh
# Run only inside an operator-established isolated container.
set -eu
umask 077
cd /work
/runtime/preflight.sh backend
run() {
  name=$1; shift
  printf 'STAGE %s\n' "$name" >&2
  if /usr/bin/time -f 'elapsed_seconds=%e max_rss_kib=%M' "$@" >"/evidence/$name.log" 2>&1; then
    printf '0\n' >"/evidence/$name.exit"
  else code=$?; printf '%s\n' "$code" >"/evidence/$name.exit"; exit "$code"; fi
}
run recommendation-focused /opt/twiggy-env/bin/python -m unittest backend.tests.test_recommendation_assurance backend.tests.test_intent_graph -q
run recommendation-graph-connected /opt/twiggy-env/bin/python -m tools.connected_recommendation_graph_acceptance --output /evidence/recommendation-graph-connected --port 18885

#!/bin/sh
# Operator-side Linux runner. It never falls back to an unisolated regression.
set -eu
cd "$(dirname "$0")/.."
: "${TWIGGY_TEST_PYTHON:?Set TWIGGY_TEST_PYTHON to the isolated Python executable}"
[ -x "$TWIGGY_TEST_PYTHON" ] || { echo "TWIGGY_TEST_PYTHON is not executable" >&2; exit 2; }
export TWIGGY_TEST_PYTHON
exec unshare --user --map-root-user --net sh -eu -c '
  /usr/sbin/ip link set dev lo up
  env -i PATH=/usr/bin:/bin HOME=/nonexistent TWIGGY_PROVIDER=demo NO_PROXY="*" TWIGGY_TEST_PYTHON="$TWIGGY_TEST_PYTHON" \
    "$TWIGGY_TEST_PYTHON" -m tools.loopback_namespace_probe
  exec env -i PATH=/usr/bin:/bin HOME=/nonexistent TWIGGY_PROVIDER=demo NO_PROXY="*" TWIGGY_TEST_PYTHON="$TWIGGY_TEST_PYTHON" \
    /usr/bin/time -f "elapsed_seconds=%e max_rss_kib=%M" \
    "$TWIGGY_TEST_PYTHON" -m unittest discover -s backend/tests -q
'

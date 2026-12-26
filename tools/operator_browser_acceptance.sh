#!/bin/sh
# Bounded local-Chrome acceptance; fails closed if network isolation or Chrome
# sandboxing is unavailable. Never adds --no-sandbox or starts live inference.
set +x
set -eu
umask 077
[ "$#" -eq 1 ] || { echo 'Usage: sh tools/operator_browser_acceptance.sh EXPECTED_SOURCE_MANIFEST_SHA256' >&2; exit 2; }
expected=$1
case "$expected" in *[!0-9a-f]*|'') echo 'Invalid manifest digest.' >&2; exit 2;; esac
[ "${#expected}" -eq 64 ] || exit 2
ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd -P)
SITE=${TWIGGY_OPERATOR_SITE_PACKAGES:?Set TWIGGY_OPERATOR_SITE_PACKAGES to the verified dependency tree}
RUNTIME=${TWIGGY_OPERATOR_RUNTIME_DIR:?Set TWIGGY_OPERATOR_RUNTIME_DIR to the verified runtime}
PRIVATE=${TWIGGY_PRIVATE_EVIDENCE_DIR:?Set TWIGGY_PRIVATE_EVIDENCE_DIR to an owner-only directory}
PY=${TWIGGY_OPERATOR_PYTHON:?Set TWIGGY_OPERATOR_PYTHON to the verified interpreter}
NODE=$(command -v node || true)
[ -x /usr/bin/bwrap ] && [ -x /usr/bin/google-chrome ] && [ -n "$NODE" ] && [ -x "$NODE" ] && [ -d "$SITE" ] || { echo 'Bubblewrap, local Chrome, Node or the isolated runtime is unavailable.' >&2; exit 2; }
"$NODE" -e 'if(Number(process.versions.node.split(".")[0])<22) process.exit(1)' || { echo 'Node 22 or newer is required for browser acceptance.' >&2; exit 2; }
[ "$(stat -c %u "$PRIVATE")" = "$(id -u)" ] && [ "$(stat -c %a "$PRIVATE")" = 700 ] || { echo 'Private evidence directory must be owner-only.' >&2; exit 2; }
cd "$ROOT"
[ "$(sha256sum source-manifest.sha256 | cut -d ' ' -f 1)" = "$expected" ] || { echo 'Source fingerprint mismatch.' >&2; exit 2; }
sha256sum -c source-manifest.sha256 --quiet
/usr/bin/python3 "$RUNTIME/verify_private_runtime.py" "$RUNTIME"
/usr/bin/python3 "$RUNTIME/verify_tree.py" "$SITE" "$RUNTIME/python-site-packages.sha256"
bundle=$(mktemp -d "$PRIVATE/phase-a2-local-browser.XXXXXXXX")
printf 'Private evidence directory: %s\n' "$bundle"
status=0
env -i HOME=/tmp PATH=/usr/bin:/bin NO_PROXY='*' TWIGGY_OPERATOR_PYTHON="$PY" TWIGGY_OPERATOR_SITE_PACKAGES="$SITE" /usr/bin/bwrap --die-with-parent --unshare-net \
  --ro-bind / / --dev /dev --proc /proc --tmpfs /tmp --dir "$(dirname "$SITE")" \
  --ro-bind "$SITE" "$SITE" --bind "$bundle" "$bundle" --chdir "$ROOT" \
  /bin/sh "$ROOT/tools/operator_browser_inner.sh" "$ROOT" "$bundle" "$NODE" >"$bundle/runner.log" 2>&1 || status=$?
sha256sum -c source-manifest.sha256 --quiet || status=1
/usr/bin/python3 "$RUNTIME/verify_tree.py" "$SITE" "$RUNTIME/python-site-packages.sha256" || status=1
printf 'Browser acceptance exit status: %s. Inspect private results and screenshots.\n' "$status"
exit "$status"

#!/bin/sh
# Operator-controlled synthetic pilot. No credentials or raw provider responses
# are written by this wrapper. Verify account/model limits before confirming.
set +x
set -eu
umask 077
if [ "$#" -lt 1 ] || [ "$#" -gt 2 ]; then echo 'Usage: tools/operator_groq_pilot.sh EXPECTED_SOURCE_MANIFEST_SHA256 [intent|allocation|repair|full]' >&2; exit 2; fi
expected=$1
mode=${2:-intent}
case "$mode" in
  intent) mode_flag=--intent-only ;;
  allocation) mode_flag=--allocation-only ;;
  repair) mode_flag=--repair-only ;;
  full) mode_flag= ;;
  *) echo 'Invalid pilot mode.' >&2; exit 2 ;;
esac
case "$expected" in *[!0-9a-f]*|'') echo 'Invalid manifest digest.' >&2; exit 2;; esac
[ "${#expected}" -eq 64 ] || { echo 'Invalid manifest digest.' >&2; exit 2; }
[ "${TWIGGY_GROQ_FREE_TIER_CONFIRMED:-}" = YES ] || { echo 'Verify the account/model limits and no-paid-billing condition, then set TWIGGY_GROQ_FREE_TIER_CONFIRMED=YES.' >&2; exit 2; }
[ -n "${GROQ_API_KEY:-}" ] || { echo 'GROQ_API_KEY is not available in the operator environment.' >&2; exit 2; }
ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd -P)
PY=${TWIGGY_OPERATOR_PYTHON:?Set TWIGGY_OPERATOR_PYTHON to the verified interpreter}
RUNTIME=${TWIGGY_OPERATOR_RUNTIME_DIR:?Set TWIGGY_OPERATOR_RUNTIME_DIR to the verified runtime}
SITE=${TWIGGY_OPERATOR_SITE_PACKAGES:?Set TWIGGY_OPERATOR_SITE_PACKAGES to the verified dependency tree}
PRIVATE=${TWIGGY_PRIVATE_EVIDENCE_DIR:?Set TWIGGY_PRIVATE_EVIDENCE_DIR to an owner-only directory}
[ -x "$PY" ] && [ -d "$SITE" ] && [ -d "$PRIVATE" ] || { echo 'Verified runtime or private evidence directory unavailable.' >&2; exit 2; }
[ "$(stat -c %u "$PRIVATE")" = "$(id -u)" ] && [ "$(stat -c %a "$PRIVATE")" = 700 ] || { echo 'Private evidence directory must be owner-only.' >&2; exit 2; }
cd "$ROOT"
[ "$(sha256sum source-manifest.sha256 | cut -d ' ' -f 1)" = "$expected" ] || { echo 'Source manifest fingerprint mismatch.' >&2; exit 2; }
sha256sum -c source-manifest.sha256 --quiet
/usr/bin/python3 "$RUNTIME/verify_private_runtime.py" "$RUNTIME"
/usr/bin/python3 "$RUNTIME/verify_tree.py" "$SITE" "$RUNTIME/python-site-packages.sha256"
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$SITE" "$PY" -m tools.check_locked_dependencies
# The operator must separately verify this account's model access, limits and
# billing conditions. The pilot performs authenticated model discovery before
# inference and stops on quota, authentication, model or network failure.
unset TWIGGY_GROQ_FALLBACK_PROVIDER OPENAI_API_KEY OPENAI_MODEL
TWIGGY_PROVIDER=groq; GROQ_MODEL=openai/gpt-oss-120b; PYTHONDONTWRITEBYTECODE=1; PYTHONPATH="$SITE"
export TWIGGY_PROVIDER GROQ_MODEL PYTHONDONTWRITEBYTECODE PYTHONPATH
bundle=$(mktemp -d "$PRIVATE/phase-a2-groq-operator-pilot.XXXXXXXX")
printf 'Private evidence directory: %s\n' "$bundle"
printf '%s\n' "$expected" > "$bundle/source-manifest-sha256.txt"
printf '%s\n' "$GROQ_MODEL" > "$bundle/configured-model.txt"
printf '%s\n' "$mode" > "$bundle/mode.txt"
status=0
"$PY" -m tools.live_flagship_acceptance --output "$bundle/pilot" $mode_flag --confirm-free-tier >"$bundle/pilot.log" 2>&1 || status=$?
sha256sum -c source-manifest.sha256 --quiet || status=1
[ "$(sha256sum source-manifest.sha256 | cut -d ' ' -f 1)" = "$expected" ] || status=1
/usr/bin/python3 "$RUNTIME/verify_tree.py" "$SITE" "$RUNTIME/python-site-packages.sha256" || status=1
printf 'Pilot exit status: %s. Inspect the private evidence and actual mode.\n' "$status"
exit "$status"

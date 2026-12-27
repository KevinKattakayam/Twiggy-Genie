#!/bin/sh
# Guarded invocation of the existing connected evaluator; private evidence only.
set +x
set -eu
umask 077
[ "$#" -eq 5 ] || [ "$#" -eq 6 ] || { echo 'Usage: sh tools/operator_organizer_journeys.sh MANIFEST ARCHIVE LIMIT PACE_SECONDS PROFILE_BUDGET_RUPEES [PRIVATE_PLAN]' >&2; exit 2; }
expected=$1; archive_input=$2; limit=$3; pace=$4; budget=$5; plan=${6:-}
case "$expected" in *[!0-9a-f]*|'') echo 'Invalid manifest.' >&2; exit 2;; esac
[ "${#expected}" -eq 64 ] || exit 2
for n in "$limit" "$pace" "$budget"; do case "$n" in *[!0-9]*|'') echo 'Invalid numeric argument.' >&2; exit 2;; esac; done
[ "$limit" -ge 1 ] && [ "$limit" -le 40 ] && [ "$pace" -ge 1 ] && [ "$pace" -le 3600 ] && [ "$budget" -le 10000000 ] || { echo 'Argument outside supported bounds.' >&2; exit 2; }
case_ids=${TWIGGY_ORGANIZER_CASE_IDS:-}
if [ -n "$case_ids" ]; then
 set -f
 case_count=0; seen_ids=' '
 for case_id in $case_ids; do
  case "$case_id" in *[!0-9]*|'') echo 'Invalid case ID.' >&2; exit 2;; esac
  case "$seen_ids" in *" $case_id "*) echo 'Duplicate case ID.' >&2; exit 2;; esac
  seen_ids="$seen_ids$case_id "; case_count=$((case_count+1))
 done
 set +f
 [ "$case_count" -ge 1 ] && [ "$case_count" -le "$limit" ] || { echo 'Invalid selected case count.' >&2; exit 2; }
fi
[ "${TWIGGY_GROQ_FREE_TIER_CONFIRMED:-}" = YES ] && [ -n "${GROQ_API_KEY:-}" ] && [ -n "${GROQ_MODEL:-}" ] || { echo 'Configure the key and model, and confirm account limits and no-paid-billing conditions.' >&2; exit 2; }
ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd -P)
[ -f "$archive_input" ] && [ ! -L "$archive_input" ] || { echo 'Archive must be a regular non-symlink file.' >&2; exit 2; }
archive=$(realpath -e "$archive_input")
case "$archive" in "$ROOT"/*) echo 'Keep the organizer archive outside the source tree.' >&2; exit 2;; esac
[ -f "$archive" ] || exit 2
PY=${TWIGGY_OPERATOR_PYTHON:?Set verified interpreter}; SITE=${TWIGGY_OPERATOR_SITE_PACKAGES:?Set verified dependency tree}; RUNTIME=${TWIGGY_OPERATOR_RUNTIME_DIR:?Set verified runtime}; PRIVATE=${TWIGGY_PRIVATE_EVIDENCE_DIR:?Set private evidence directory}
[ -x "$PY" ] && [ -d "$SITE" ] && [ -d "$PRIVATE" ] || exit 2
[ ! -L "$PRIVATE" ] || { echo 'Evidence directory must not be a symlink.' >&2; exit 2; }
PRIVATE=$(realpath -e "$PRIVATE")
case "$PRIVATE" in "$ROOT"|"$ROOT"/*) echo 'Keep evidence outside the source tree.' >&2; exit 2;; esac
[ "$(stat -c %u "$PRIVATE")" = "$(id -u)" ] && [ "$(stat -c %a "$PRIVATE")" = 700 ] || { echo 'Evidence directory must be owner-only.' >&2; exit 2; }
if [ -n "$plan" ]; then
 [ -f "$plan" ] && [ ! -L "$plan" ] || { echo 'Plan must be a regular non-symlink file.' >&2; exit 2; }
 plan=$(realpath -e "$plan")
 case "$plan" in "$ROOT"|"$ROOT"/*) echo 'Keep the private plan outside the source tree.' >&2; exit 2;; esac
 plan_mode=$(stat -c %a "$plan")
 [ "$(stat -c %u "$plan")" = "$(id -u)" ] && [ $((0$plan_mode & 077)) -eq 0 ] || { echo 'Plan must be owner-only.' >&2; exit 2; }
fi
cd "$ROOT"
[ "$(sha256sum source-manifest.sha256 | cut -d ' ' -f 1)" = "$expected" ] || { echo 'Source manifest mismatch.' >&2; exit 2; }
sha256sum -c source-manifest.sha256 --quiet
/usr/bin/python3 "$RUNTIME/verify_private_runtime.py" "$RUNTIME"
/usr/bin/python3 "$RUNTIME/verify_tree.py" "$SITE" "$RUNTIME/python-site-packages.sha256"
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$SITE" "$PY" -m tools.check_locked_dependencies
unset TWIGGY_GROQ_FALLBACK_PROVIDER OPENAI_API_KEY OPENAI_MODEL
PYTHONDONTWRITEBYTECODE=1; PYTHONNOUSERSITE=1; PYTHONPATH="$SITE:$ROOT"; NO_PROXY='127.0.0.1,localhost'; no_proxy=$NO_PROXY
export PYTHONDONTWRITEBYTECODE PYTHONNOUSERSITE PYTHONPATH NO_PROXY no_proxy
bundle=$(mktemp -d "$PRIVATE/organizer-journeys.XXXXXXXX")
printf 'Private evidence directory: %s\n' "$bundle"
archive_before=$(sha256sum "$archive" | cut -d ' ' -f 1)
finish() {
 status=$?
 trap - EXIT HUP INT TERM
 sha256sum -c source-manifest.sha256 --quiet || status=1
 [ "$(sha256sum source-manifest.sha256 | cut -d ' ' -f 1)" = "$expected" ] || status=1
 [ "$(sha256sum "$archive" | cut -d ' ' -f 1)" = "$archive_before" ] || status=1
 /usr/bin/python3 "$RUNTIME/verify_tree.py" "$SITE" "$RUNTIME/python-site-packages.sha256" > "$bundle/runtime-after.log" 2>&1 || status=1
 printf '%s\n' "$status" > "$bundle/runner.exit"
 printf 'Runner exit status: %s; inspect private results and indeterminate cases.\n' "$status"
 exit "$status"
}
trap finish EXIT
trap 'exit 130' INT
trap 'exit 143' HUP TERM
"$PY" - <<'PY' > "$bundle/model-discovery.txt"
import os,sys,httpx
try:
    response=httpx.get('https://api.groq.com/openai/v1/models',headers={'Authorization':'Bearer '+os.environ['GROQ_API_KEY']},timeout=20)
    ok=response.status_code==200 and any(isinstance(item,dict) and item.get('id')==os.environ['GROQ_MODEL'] for item in response.json().get('data',[]))
except Exception:
    ok=False
if not ok:
    print('Configured model discovery failed; no evaluation was started.');sys.exit(1)
print('Configured model appeared in the authenticated account model list.')
PY
set -- "$archive" --provider groq --output "$bundle/results" --expected-manifest-sha256 "$expected" --limit "$limit" --pace "$pace" --profile-budget "$budget" --confirm-free-tier
case "${TWIGGY_ORGANIZER_CAPTURE_PRIVATE:-}" in
 YES) set -- "$@" --capture-private-observations --capture-private-questions;;
 '') ;;
 *) echo 'Set TWIGGY_ORGANIZER_CAPTURE_PRIVATE to YES to retain owner-only observations.' >&2; exit 2;;
esac
if [ -n "$plan" ]; then set -- "$@" --plan "$plan"; fi
set -f
for case_id in $case_ids; do set -- "$@" --case-id "$case_id"; done
set +f
"$PY" -m evals.organizer_journeys "$@" > "$bundle/summary.log" 2>&1

# Bounded ordinary-commerce candidate: independent acceptance procedure

This candidate is not accepted by virtue of this document. Its bounded workflow
is a literal vegetarian/Jain dish search with a supported optional allergen
exclusion, quantity confirmation, explicit review of order requirements,
independently checked recommendation, reviewed cart selection, stricter
reviewed order diet, bounded repair with independent whole-cart revalidation,
and separate checkout approval. Owner-bound request recovery issues fresh
candidate evidence. The repair search handles at most four portions and a
bounded set of candidates. It cannot guarantee globally optimal replacements.

General typed conversational refinement, many clarification forms, broader
explicit dish-class/cuisine/ETA combinations, universal grounding of legacy
free-form responses and broad ranking validation remain outside this contract.
The advanced meal-allocation flagship remains a separate acceptance gate. None
of the connected or Chrome procedures below has been executed in this session.

## Source and evidence boundaries

`tools.source_manifest` fingerprints executable source, tests, migrations,
frontend, synthetic fixtures, configuration templates and relevant project
documentation. It excludes private inputs, databases, real credentials, local
environments, evidence and research originals. It deliberately excludes the
private-adjacent `docs/ORGANIZER_DATA.md` and historical
`docs/RELEASE_CANDIDATE_2026-12-22.md`. This is a source integrity fingerprint,
not a signature or proof of an accepted result. The protected checkpoint's
`source-manifest.sha256` is the expected file list and hashes.

Do not modify the workspace during the independent run. Supply an existing,
trusted local image with the locked dependencies at `/opt/twiggy-env/bin/python`,
Node with WebSocket support, Chrome, and `/usr/bin/time`. No compatible image
has been identified in this session. Do not pull one or use an unrestricted
fallback. The host user must be non-root and allowed to use its Docker daemon.
See [network audit](PHASE_A2_NETWORK_AUDIT.md) for the read-only image preflight.

From the project directory, set `TWIGGY_CHECKPOINT` to the private checkpoint
path reported for the candidate and `TWIGGY_EXISTING_IMAGE` to the already
available compatible local image. The following preserves evidence privately,
checks the entire workspace before and after, runs only in a no-network
container, uses a credential-free allowlisted test snapshot, and records the
container exit status even on failure:

```sh
set -eu
umask 077
test "$(id -u)" -ne 0
: "${TWIGGY_CHECKPOINT:?Set the private candidate checkpoint path}"
: "${TWIGGY_EXISTING_IMAGE:?Set the existing compatible local image}"
docker image inspect "$TWIGGY_EXISTING_IMAGE" >/dev/null
TWIGGY_ACCEPTANCE="$(mktemp -d "$HOME/twiggy-private-evidence/phase-a2-acceptance.XXXXXXXX")"
/tmp/twiggy-env/bin/python -m tools.source_manifest >"$TWIGGY_ACCEPTANCE/source-before.sha256"
cmp "$TWIGGY_CHECKPOINT/source-manifest.sha256" "$TWIGGY_ACCEPTANCE/source-before.sha256"
sha256sum "$TWIGGY_ACCEPTANCE/source-before.sha256"
/tmp/twiggy-env/bin/python -m tools.prepare_isolated_test_source --output "$TWIGGY_ACCEPTANCE/test-source"
mkdir -m 700 "$TWIGGY_ACCEPTANCE/results"
set +e
docker run --rm --pull=never --network=none --cap-drop=ALL --read-only \
  --security-opt=no-new-privileges --user "$(id -u):$(id -g)" \
  --tmpfs /tmp:rw,nosuid,nodev,size=512m,mode=1777 \
  --mount "type=bind,src=$TWIGGY_ACCEPTANCE/test-source,dst=/work,readonly" \
  --mount "type=bind,src=$TWIGGY_ACCEPTANCE/results,dst=/evidence" \
  --workdir /work --entrypoint /bin/sh "$TWIGGY_EXISTING_IMAGE" -eu -c '
    exec env -i PATH=/usr/bin:/bin HOME=/tmp TWIGGY_PROVIDER=demo \
      PYTHONDONTWRITEBYTECODE=1 NO_PROXY="*" /bin/sh tools/isolated_candidate_acceptance.sh
  ' >"$TWIGGY_ACCEPTANCE/container.log" 2>&1
TWIGGY_ACCEPTANCE_EXIT=$?
set -e
printf '%s\n' "$TWIGGY_ACCEPTANCE_EXIT" >"$TWIGGY_ACCEPTANCE/container.exit"
/tmp/twiggy-env/bin/python -m tools.source_manifest >"$TWIGGY_ACCEPTANCE/source-after.sha256"
set +e
cmp "$TWIGGY_CHECKPOINT/source-manifest.sha256" "$TWIGGY_ACCEPTANCE/source-after.sha256"
TWIGGY_CHECKPOINT_MATCH=$?
cmp "$TWIGGY_ACCEPTANCE/source-before.sha256" "$TWIGGY_ACCEPTANCE/source-after.sha256"
TWIGGY_STABLE_MATCH=$?
set -e
printf '%s\n' "$TWIGGY_CHECKPOINT_MATCH" >"$TWIGGY_ACCEPTANCE/checkpoint-match.exit"
printf '%s\n' "$TWIGGY_STABLE_MATCH" >"$TWIGGY_ACCEPTANCE/stable-match.exit"
find "$TWIGGY_ACCEPTANCE" -type f ! -name evidence.sha256 -print0 | sort -z | xargs -0 sha256sum >"$TWIGGY_ACCEPTANCE/evidence.sha256"
printf 'Private evidence: %s\n' "$TWIGGY_ACCEPTANCE"
test "$TWIGGY_ACCEPTANCE_EXIT" -eq 0
test "$TWIGGY_CHECKPOINT_MATCH" -eq 0
test "$TWIGGY_STABLE_MATCH" -eq 0
```

The container script runs, in order: isolation preflight and exact dependency
version check; full backend regression; independent catalog and ranking
evaluations; `tools.connected_flagship_acceptance`; the bounded
`tools.connected_recommendation_acceptance`; `tools/browser_flagship_smoke.mjs`;
and `tools/browser_recommendation_smoke.mjs`. Each has a private log and exit
file. The connected recommendation runner reports `PARTIAL_PASS` because other
refinement forms and browser acceptance are outside its own scope; review its
`not_covered` list and the browser results. Browser runners capture desktop and
mobile screenshots and clean up their own Chrome processes. The full script
stops at the first failed prerequisite or check; a missing exit file means that
check did not run. Do not infer success from a later or historical run.

The exact per-runner arguments and separate manual browser startup procedure
are in [recommendation acceptance status](RECOMMENDATION_ACCEPTANCE_STATUS.md)
and [flagship acceptance](CONNECTED_FLAGSHIP_ACCEPTANCE.md). Any failed
preflight, nonzero exit, unmatched before/after manifest, missing browser
cleanup, unexpected errors or incomplete required evidence blocks acceptance.
Do not overwrite this evidence when investigating a failed candidate.

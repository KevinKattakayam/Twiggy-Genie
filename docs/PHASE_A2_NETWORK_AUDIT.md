# Regression network audit

This audit concerns the repository's current test code, not an independently
verified claim about arbitrary future tests. The previous escalated regression
was rejected by automatic approval review. No escalation or alternate execution
has been used to bypass that decision.

The provider URL lines printed by HTTPX in the sandbox regression were emitted
for in-process mock transports, not evidence of external requests. Specific
paths inspected:

* `test_groq.py`, `test_groq_provider_errors.py`, `test_source_diagnostics.py`,
  `test_ordinary_allergen_guard.py` and `test_organizer_private_diagnostics.py`
  use `httpx.MockTransport` or patched provider functions. The provider
  identifier checks in `test_source_diagnostics.py` supply synthetic response
  identifiers through `MockTransport` to `groq.complete`.
* `test_genie_guards.py` patches the OpenAI client with a fake client or an
  HTTPX `MockTransport`; the Groq tests in `test_genie.py` likewise patch its
  provider client while using the real local MCP server. `test_meal_groq_workflow.py`
  patches the completion function.
* `test_availability_check.py` uses mock transports for its example HTTPS
  origins. `test_genie_session_probe.py` and `test_live_intent_diagnostics.py`
  use HTTPX ASGI transports. These transports dispatch in process.
* `test_dev_api.py`, `test_genie.py`, and `test_mcp_integration.py` use local
  HTTP. The latter two launch Python server subprocesses; the browser-facing
  test servers explicitly select the demo provider. MCP integration uses the
  official SDK. `test_organizer_import.py` launches a local import subprocess
  against synthetic data, not an organizer evaluation.

A code audit alone cannot constrain arbitrary subprocesses or future test
changes. `tools/run_isolated_regression.sh` is a proposed **operator-side**
Linux runner: it creates a fresh user and network namespace, activates only
loopback, clears the inherited environment, selects the demo provider, and
requires `tools.loopback_namespace_probe.py` to see only `lo`, demonstrate
local HTTP, and get immediate no-route errors for IPv4 and IPv6 documentation
addresses before running the suite. The namespace encloses child processes as
well. The suite's actual MCP integration tests then exercise local MCP. The
script has no unisolated fallback. It requires Linux user namespaces and `ip`;
if unavailable, it fails instead of running a regression. It does not access
credentials or call provider APIs.

The runner and preflight have **not** been executed in this sandbox. Therefore
local HTTP/MCP and blocked external connectivity have not yet been demonstrated
inside that namespace, and no isolated full-regression result is claimed. The
operator may run `tools/run_isolated_regression.sh` from the project directory
when appropriate. Successful execution is not a frozen-revision acceptance
unless accompanied by the required before-and-after source manifests.

## Operator namespace failure and read-only investigation

The operator reported `unshare: write failed /proc/self/uid_map: Operation not
permitted`; the runner stopped before regression. In the current assistant
sandbox, `kernel.unprivileged_userns_clone=1`,
`user.max_user_namespaces=2147483647`, and
`kernel.apparmor_restrict_unprivileged_userns=1`. The current process is under
an enforced `bwrap//&unpriv_bwrap` AppArmor profile and seccomp filtering with
no effective capabilities. These observations do not identify which policy
caused the operator's UID-map failure in the operator's execution environment.
No security setting was changed. Docker is installed, but its local API socket
was inaccessible in this session, so neither the daemon nor available local
images could be verified. There is no verified runnable container alternative
here.

An operator who already has an authorized Docker daemon and a trusted local
image containing the locked Python dependencies at `/opt/twiggy-env/bin/python`
can attempt the following from the project directory. No suitable local image
could be identified from this session: set `TWIGGY_EXISTING_IMAGE` to an
already available compatible image, or stop. The command checks image presence
without pulling. `prepare_isolated_test_source` copies only allowlisted source
and synthetic fixtures into a new owner-only directory: it does not mount the
working tree, credentials, organizer data, databases, or the Docker socket.
The snapshot manifest covers test inputs, not the complete frozen revision.
`--network=none`, a non-root UID, dropped capabilities, a read-only root and
separate writable temporary storage are required. The preflight and dependency
imports must pass before tests start. This command is prepared, not executed
or verified here, and is not a frozen-revision acceptance.

Read-only operator preflight (no image is pulled):

```sh
docker info --format 'server={{.ServerVersion}}'
docker image ls --format '{{.Repository}}:{{.Tag}} {{.ID}}'
docker image inspect "$TWIGGY_EXISTING_IMAGE" --format '{{.Id}} {{.Architecture}}'
```

The listing does not establish compatibility. The isolated command below
compares every locked distribution version before running the regression.

```sh
set -eu
test "$(id -u)" -ne 0
: "${TWIGGY_EXISTING_IMAGE:?Set this to a trusted existing compatible local image}"
docker image inspect "$TWIGGY_EXISTING_IMAGE" >/dev/null
TWIGGY_TEST_ROOT="$(mktemp -d /tmp/twiggy-isolated.XXXXXXXX)"
/tmp/twiggy-env/bin/python -m tools.prepare_isolated_test_source --output "$TWIGGY_TEST_ROOT/source"
docker run --rm --pull=never --network=none --cap-drop=ALL --read-only \
  --security-opt=no-new-privileges --user "$(id -u):$(id -g)" \
  --tmpfs /tmp:rw,nosuid,nodev,size=512m,mode=1777 \
  --mount "type=bind,src=$TWIGGY_TEST_ROOT/source,dst=/work,readonly" \
  --workdir /work --entrypoint /bin/sh "$TWIGGY_EXISTING_IMAGE" -eu -c '
    test "$(id -u)" -ne 0
    env -i PATH=/usr/bin:/bin HOME=/tmp TWIGGY_PROVIDER=demo PYTHONDONTWRITEBYTECODE=1 NO_PROXY="*" \
      /opt/twiggy-env/bin/python -m tools.loopback_namespace_probe
    env -i PATH=/usr/bin:/bin HOME=/tmp PYTHONDONTWRITEBYTECODE=1 \
      /opt/twiggy-env/bin/python -c "import fastapi,httpx,mcp,pydantic,uvicorn,sqlite3"
    env -i PATH=/usr/bin:/bin HOME=/tmp PYTHONDONTWRITEBYTECODE=1 \
      /opt/twiggy-env/bin/python -m tools.check_locked_dependencies
    exec env -i PATH=/usr/bin:/bin HOME=/tmp TWIGGY_PROVIDER=demo PYTHONDONTWRITEBYTECODE=1 NO_PROXY="*" \
      /usr/bin/time -f "elapsed_seconds=%e max_rss_kib=%M" \
      /opt/twiggy-env/bin/python -m unittest discover -s backend/tests -q
  '
```

If the existing image, Docker access, required libraries, or preflight are
unavailable, stop rather than substituting an unrestricted regression. A
separately authorized operator environment with verified loopback-only
isolation is required for the socket-dependent tests.

The operator-side isolated regression wrapper requires `TWIGGY_TEST_PYTHON` to name an existing isolated Python executable. Namespace support and the loopback probe remain required; the wrapper does not fall back to an unisolated run.

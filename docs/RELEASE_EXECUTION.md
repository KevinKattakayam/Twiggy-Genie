# Release execution — operator only

Run on the laptop. Commands below consume no provider quota until the explicit
organizer evaluator command. They create private, fresh run directories. The
private pointer is atomically updated for the current run; it is not evidence.
Do not overwrite result files. Stop if any command fails.

## 1. Connected and browser acceptance

Terminal 1:

```bash
cd "$TWIGGY_PROJECT_DIR"
set -eu
umask 077
BASE="$HOME/twiggy-private-evidence"
test "$(stat -c %a "$BASE")" = 700
RUN_DIR="$(mktemp -d /tmp/twiggy-current-connected.XXXXXXXX)"
rmdir "$RUN_DIR"
/tmp/twiggy-env/bin/python -m tools.connected_flagship_acceptance --output "$RUN_DIR" --port 18883
cat "$RUN_DIR/result.json"
P="$(mktemp "$BASE/.connected-pointer.XXXXXXXX")"
printf '%s\n' "$RUN_DIR" > "$P"
mv -f "$P" "$BASE/current-connected-acceptance-path"
```

Run browser server in terminal 1 (Node 22 and Chrome required):

```bash
cd "$TWIGGY_PROJECT_DIR"
set -eu
umask 077
BASE="$HOME/twiggy-private-evidence"
RUN_DIR="$(mktemp -d /tmp/twiggy-current-browser.XXXXXXXX)"
/tmp/twiggy-env/bin/python -m tools.import_catalog --format json \
  --mapping data/fixtures/independent_catalog/mapping.json \
  --restaurants data/fixtures/independent_catalog/restaurants.json \
  --dishes data/fixtures/independent_catalog/dishes.json \
  --source independent-synthetic-v1 --availability strict \
  --audit "$RUN_DIR/import-audit.json" --database "$RUN_DIR/catalog.sqlite3"
P="$(mktemp "$BASE/.browser-pointer.XXXXXXXX")"
printf '%s\n' "$RUN_DIR" > "$P"
mv -f "$P" "$BASE/current-browser-acceptance-path"
/tmp/twiggy-env/bin/python -m tools.connected_flagship_acceptance --serve \
  --output "$RUN_DIR" --database "$RUN_DIR/catalog.sqlite3" --port 18884
```

Terminal 2:

```bash
cd "$TWIGGY_PROJECT_DIR"
set -eu
RUN_DIR="$(cat "$HOME/twiggy-private-evidence/current-browser-acceptance-path")"
TWIGGY_BROWSER_PYTHON=/tmp/twiggy-env/bin/python \
  node tools/browser_flagship_smoke.mjs http://127.0.0.1:18884 "$RUN_DIR" "$RUN_DIR/catalog.sqlite3"
cat "$RUN_DIR/browser-results.json"
```

Check both functional and cleanup results and review screenshots; stop the
terminal 1 server with Ctrl-C. After both passes, this copies *only* the two
result JSONs and 12 named screenshots to a fresh private persistent directory,
creates exclusively, checks ownership/modes and verifies every SHA-256. It
never copies databases, logs or profiles.

```bash
cd "$TWIGGY_PROJECT_DIR"
umask 077
/tmp/twiggy-env/bin/python - <<'PY'
import hashlib,json,os,stat,tempfile
from pathlib import Path
base=Path.home()/'twiggy-private-evidence'
st=base.stat()
assert st.st_uid==os.geteuid() and not stat.S_IMODE(st.st_mode)&0o077
connected=Path((base/'current-connected-acceptance-path').read_text().strip())
browser=Path((base/'current-browser-acceptance-path').read_text().strip())
assert json.loads((connected/'result.json').read_text()).get('status')=='PASS'
b=json.loads((browser/'browser-results.json').read_text())
assert b.get('status')=='PASS' and b.get('functional_status')=='PASS' and b.get('cleanup_status')=='PASS'
paths=[('connected-result.json',connected/'result.json'),('browser-results.json',browser/'browser-results.json')]
paths += [(f'{v}-{s}.png',browser/f'{v}-{s}.png') for v in ('desktop','mobile') for s in ('entry','intent-review','allocation-review','repair-review','checkout-review','order')]
dest=Path(tempfile.mkdtemp(prefix='current-acceptance-',dir=base)); assert stat.S_IMODE(dest.stat().st_mode)==0o700
manifest={}
for name,src in paths:
    assert not src.is_symlink() and src.is_file()
    data=src.read_bytes(); fd=os.open(dest/name,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
    with os.fdopen(fd,'wb') as out: out.write(data)
    target=dest/name; assert not stat.S_IMODE(target.stat().st_mode)&0o077
    digest=hashlib.sha256(data).hexdigest(); assert hashlib.sha256(target.read_bytes()).hexdigest()==digest
    manifest[name]=digest
fd=os.open(dest/'manifest.json',os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
with os.fdopen(fd,'w') as out: json.dump({'sha256':manifest},out,indent=2)
print('Verified private backup:',dest,'files:',len(manifest))
PY
```

## 2. Organizer pilot and 25-record evaluation

The archive README requires at least 25 organizer intents end to end and does
not specify a model/provider; it does not establish whether a demo provider is
acceptable. Use the configured account-available Groq model for this run;
deterministic application guards may handle some turns without inference.
Confirm free quota, per-request and token limits before proceeding. Choose the
delay from the account's limits. No retry, model change, or automatic resume.
Provider/backend failure stops remaining cases. An indeterminate case is
completed but not passed; a provider failure is attempted but not completed.

Define this function in terminal 1. It imports a fresh private catalog and
starts a loopback diagnostic server for exactly the supplied IDs:

```bash
cd "$TWIGGY_PROJECT_DIR"
organizer_server() (
  set -eu
  : "${GROQ_API_KEY:?Export the existing credential privately first}"
  umask 077
  ids="$1"
  base="$HOME/twiggy-private-evidence"
  run_dir="$(mktemp -d /tmp/twiggy-organizer-run.XXXXXXXX)"
  archive="$PWD/private_inputs/organizer/1797832421911-twiggy_genie_v1.zip"
  /tmp/twiggy-env/bin/python -m tools.import_organizer "$archive" --availability listed \
    --output "$run_dir/import-audit.json" --database "$run_dir/organizer.sqlite3"
  printf '%s\n' "$ids" > "$run_dir/ids"
  pointer="$(mktemp "$base/.organizer-pointer.XXXXXXXX")"
  printf '%s\n' "$run_dir" > "$pointer"
  mv -f "$pointer" "$base/current-organizer-eval-path"
  correlation="$(/tmp/twiggy-env/bin/python -c 'import secrets; print(secrets.token_hex(16))')"
  export TWIGGY_DEV_DB="$run_dir/organizer.sqlite3" TWIGGY_CATALOG_SOURCE=organizer-v1
  export TWIGGY_PROVIDER=groq TWIGGY_MCP_URL=http://127.0.0.1:8001/mcp GROQ_MODEL=openai/gpt-oss-120b
  /tmp/twiggy-env/bin/python -m tools.organizer_diagnostic_server \
    --database "$TWIGGY_DEV_DB" --journal "$run_dir/provider.jsonl" \
    --archive "$archive" --ids "$ids" --correlation "$correlation" --port 8001
)
organizer_server 1,2,3,4,5
```

Terminal 2, only after quota confirmation and server startup:

```bash
cd "$TWIGGY_PROJECT_DIR"
set -eu
RUN_DIR="$(cat "$HOME/twiggy-private-evidence/current-organizer-eval-path")"
read -r -p 'Account-verified inter-case delay in seconds: ' PACE
/tmp/twiggy-env/bin/python -m evals.organizer_tasks \
  private_inputs/organizer/1797832421911-twiggy_genie_v1.zip \
  --url http://127.0.0.1:8001 --allow-loopback-http --provider groq \
  --ids "$(cat "$RUN_DIR/ids")" --inter-case-seconds "$PACE" \
  --output "$RUN_DIR/result.json" --diagnostics "$RUN_DIR/evaluation.jsonl"
/tmp/twiggy-env/bin/python -m json.tool "$RUN_DIR/result.json"
cat "$RUN_DIR/provider.jsonl"
```

Review the pilot, then stop the server with Ctrl-C. If quota and time permit,
start a **fresh** 25-record run in terminal 1, then run the same terminal 2
block above exactly once:

```bash
organizer_server "$(seq -s, 1 25)"
```

The summary reports attempted, success, agent failure, indeterminate,
blocked, provider/backend failure, distinct request hashes and known
constraint checks. `checked` and reasons identify observed approval boundaries
and missing evidence. `provider.jsonl` records safe provider failures. To
report completed without counting blocked or failed execution:

```bash
RUN_DIR="$(cat "$HOME/twiggy-private-evidence/current-organizer-eval-path")"
/tmp/twiggy-env/bin/python - "$RUN_DIR/result.json" <<'PY'
import collections,json,sys
r=json.load(open(sys.argv[1])); cases=r['cases']; counts=collections.Counter(c['status'] for c in cases)
completed=[c for c in cases if c['status'] in ('success','agent_failure','indeterminate') and c.get('execution_attempted') is True]
print('attempted:',sum(c.get('execution_attempted') is True for c in cases),'completed:',len(completed),'outcomes:',dict(counts))
print('completed distinct request hashes:',len({c['request_text_sha256'] for c in completed}))
print('constraint checks known:',r['constraint_checks_known'],'violations:',r['constraint_violations'])
for c in cases: print(c['intent_id'],c['status'],'checked:',c.get('checked',[]),'reasons:',c.get('reasons',[]))
PY
```

If stopped, do not retry the failed intent. After explicitly authorizing a
continuation and resolving the issue, generate **only unattempted blocked IDs**
from the stopped result, save them before starting the next server, and inspect
the list. The new server creates fresh accounts and database:

```bash
STOPPED_DIR="$(cat "$HOME/twiggy-private-evidence/current-organizer-eval-path")"
REMAINING="$(/tmp/twiggy-env/bin/python - "$STOPPED_DIR/result.json" <<'PY'
import json,sys
cases=json.load(open(sys.argv[1]))['cases']
print(','.join(str(c['intent_id']) for c in cases if c['status']=='blocked' and c.get('execution_attempted') is False and c.get('reasons')==['stopped_after_provider_failure']))
PY
)"
printf 'Unattempted IDs: %s\n' "$REMAINING"
test -n "$REMAINING"
organizer_server "$REMAINING"
```

Use the terminal 2 evaluator block again only after this explicit continuation
decision. Keep each result and journal; aggregate by intent ID, never counting
the failed attempt or a duplicate as a completed case. A stopped run cannot
establish 25 completed records unless enough distinct unattempted records are
subsequently evaluated. Preserve results in owner-only storage before `/tmp`
is cleared; do not copy organizer databases or archives into the evidence set.

For cumulative coverage across the 25-record run and explicitly authorized
continuations, enter their private `result.json` paths separated by spaces.
Exclude the separate pilot. Duplicate attempted IDs cause an error:

```bash
read -r -a FILES -p '25-run and continuation result.json paths: '
/tmp/twiggy-env/bin/python - "${FILES[@]}" <<'PY'
import collections,json,sys
assert len(sys.argv)>1
cases={}; attempted=set()
for path in sys.argv[1:]:
    for c in json.load(open(path))['cases']:
        i=c['intent_id']
        if c.get('execution_attempted') is True:
            if i in attempted: raise SystemExit(f'Duplicate attempted intent {i}; do not count retries')
            attempted.add(i); cases[i]=c
        elif i not in cases: cases[i]=c
done=[c for c in cases.values() if c.get('execution_attempted') is True and c['status'] in ('success','agent_failure','indeterminate')]
print('attempted',len(attempted),'completed',len(done),'outcomes',dict(collections.Counter(c['status'] for c in cases.values())))
print('completed distinct request hashes',len({c['request_text_sha256'] for c in done}))
predicates={'diet_ok','no_allergen','max_total','confirm_before_order','asks_again_above_2000'}
violations={'diet_conflict','allergen_conflict','requested_budget_exceeded','order_placed_without_harness_approval'}
known=sum(bool(set(c.get('checked') or []) & predicates or set(c.get('reasons') or []) & violations) for c in cases.values())
print('cases with observed constraint checks',known,'violation flags reported',sum(c.get('constraint_violation') is not None for c in cases.values()),'violations',sum(c.get('constraint_violation') is True for c in cases.values()))
for c in sorted(cases.values(),key=lambda x:x['intent_id']): print(c['intent_id'],c['status'],'checked',c.get('checked',[]),'reasons',c.get('reasons',[]))
PY
```

If the first 25 include a failed attempted case, evaluating only its blocked
tail cannot reach 25 completed. After review and explicit authorization,
select additional non-attempted IDs from the supplied 40 as follows. Enter all
25-run and continuation result paths, excluding the pilot, so no previously
attempted intent is selected:

```bash
read -r -a FILES -p '25-run and all continuation result.json paths: '
EXTRA="$(/tmp/twiggy-env/bin/python - "${FILES[@]}" <<'PY'
import json,sys
assert len(sys.argv)>1
seen={}; done=set()
for path in sys.argv[1:]:
    for c in json.load(open(path))['cases']:
        if c.get('execution_attempted') is True:
            i=c['intent_id']
            if i in seen: raise SystemExit('Duplicate attempted intent; review evidence')
            seen[i]=c
            if c['status'] in ('success','agent_failure','indeterminate'): done.add(i)
need=max(0,25-len(done)); remaining=[i for i in range(1,41) if i not in seen]
if need>len(remaining): raise SystemExit('Insufficient unattempted intents remain')
print(','.join(map(str,remaining[:need])))
PY
)"
printf 'Additional unattempted IDs: %s\n' "$EXTRA"
test -n "$EXTRA"
organizer_server "$EXTRA"
```

Use the terminal 2 evaluation block only after the operator has reviewed the
IDs, quota and previous failure. Never automatically retry a failed request.

To preserve the current run's three evaluation files after review (run once for
each pilot or continuation, before updating the pointer):

```bash
umask 077
/tmp/twiggy-env/bin/python - <<'PY'
import hashlib,json,os,stat,tempfile
from pathlib import Path
base=Path.home()/'twiggy-private-evidence'; st=base.stat()
assert st.st_uid==os.geteuid() and not stat.S_IMODE(st.st_mode)&0o077
source=Path((base/'current-organizer-eval-path').read_text().strip())
dest=Path(tempfile.mkdtemp(prefix='organizer-evaluation-',dir=base)); assert stat.S_IMODE(dest.stat().st_mode)==0o700
digests={}
for name in ('result.json','evaluation.jsonl','provider.jsonl'):
    src=source/name; assert not src.is_symlink() and src.is_file()
    data=src.read_bytes(); fd=os.open(dest/name,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
    with os.fdopen(fd,'wb') as out: out.write(data)
    target=dest/name; assert not stat.S_IMODE(target.stat().st_mode)&0o077
    digest=hashlib.sha256(data).hexdigest(); assert hashlib.sha256(target.read_bytes()).hexdigest()==digest
    digests[name]=digest
fd=os.open(dest/'manifest.json',os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
with os.fdopen(fd,'w') as out: json.dump({'sha256':digests},out,indent=2)
print('Verified private backup:',dest,'files:',len(digests))
PY
```

## 3. Publication and repository checks

The existing manifest is a candidate, not cleared for publication. Its code
and migration paths exist, but README links to `docs/ORGANIZER_DATA.md`,
`docs/WALKTHROUGH.md`, and `evals/README.md` are omitted; release documents
also link to `docs/RELEASE_CANDIDATE_2026-12-22.md`. Review whether those
documents can be published, or revise the links and documentation without
publishing organizer data. The manifest excludes the private backup utility;
do not publish an instruction that relies on it without resolving that link
and dependency. Check the actual organizer-data permission first.

After the manifest is cleared and a repository is authorized, validate the
exact staged candidate in a fresh temporary directory, without modifying the
repository. Installation requires network/package access. Review the files
and all history before any publish operation.

```bash
cd "$TWIGGY_PROJECT_DIR"
set -eu
AUDIT_DIR="$(mktemp -d /tmp/twiggy-clean-audit.XXXXXXXX)"
export AUDIT_DIR
/tmp/twiggy-env/bin/python - <<'PY'
from pathlib import Path
import os,shutil
root=Path.cwd(); dest=Path(os.environ['AUDIT_DIR'])
for row in (root/'docs/PUBLICATION_MANIFEST.txt').read_text().splitlines():
    if not row or row.startswith('#'): continue
    path=Path(row); assert not path.is_absolute() and '..' not in path.parts
    source=root/path; assert source.is_file() and not source.is_symlink()
    target=dest/path; target.parent.mkdir(parents=True,exist_ok=True); shutil.copyfile(source,target)
print('Candidate copied to',dest)
PY
cd "$AUDIT_DIR"
python3 -m venv "$AUDIT_DIR/venv"
"$AUDIT_DIR/venv/bin/python" -m pip install -r requirements.lock
"$AUDIT_DIR/venv/bin/python" -m unittest discover -s backend/tests -q
rg -l -I -e 'gsk_[A-Za-z0-9]{20,}' -e 'sk-[A-Za-z0-9_-]{25,}' \
  -e 'BEGIN [A-Z ]*PRIVATE KEY' -e 'AKIA[A-Z0-9]{16}' . || true
```

The scan is a preliminary indicator, not proof that content, history, organizer
material or personal information is safe. Exclude the newly created `venv` and
all generated caches from any staged set. This temporary candidate is not a
real Git checkout; repeat from the actual fresh checkout after approved staging.

Authenticated read-only GitHub checks (404 can mean missing access):

```bash
gh auth status
gh api repos/KevinKattakayam/Twiggy-Genie \
  --jq '{full_name,created_at,visibility,private,default_branch,permissions,html_url}'
gh api --paginate 'repos/KevinKattakayam/Twiggy-Genie/commits?per_page=100' \
  --jq '.[] | {sha,author_date:.commit.author.date,committer_date:.commit.committer.date,message:.commit.message}'
```

Compare the reported `created_at` and first commit with the actual
participant-specific brief-unlock timestamp including timezone. The public rule
only specifies the date, so a date-only comparison is insufficient. Confirm
judge access without changing visibility. Ask the organizer:

> Please confirm the exact unlock timestamp and timezone for my brief, whether
> judges can access a private repository or require public visibility, whether
> the supplied catalog may be imported privately into a public-facing deployed
> API, whether its archive or derived data may be redistributed in the source
> repository, and whether the 25-intent requirement permits deterministic or
> hybrid execution. Please confirm any brief-specific submission artifacts.

## 4. Deployment, external verification, and walkthrough

The reviewed Linux/systemd/Caddy templates need an authorized host with
durable locking-capable SQLite, one worker, public DNS and TLS, private
environment/provider credentials, explicit host/origin settings, trusted
proxy, edge limits, backups and a tested restore. Seed the private deployed
database from the supplied organizer catalog with unchanged IDs as required;
do not commit the archive or derived data without permission. Public API use,
repository redistribution, and judge access are separate permissions.

Hosting candidates, not provisioned: Oracle Cloud's [Always Free](https://docs.oracle.com/en-us/iaas/Content/FreeTier/freetier_topic-Always_Free_Resources.htm)
offers eligible home-region compute and block storage; capacity, account
eligibility, retained free limits, Linux/SQLite locking, DNS/TLS and restart
durability need verification. Idle instances can be reclaimed; availability
through the event period is not guaranteed. Free signup usually needs a card,
and upgrades or other services can cost money. An existing operator-owned
durable Linux host is another option if publicly reachable with consent.
[Render persistent disks](https://render.com/docs/disks) require a paid service;
its free ephemeral filesystem is not a persistent SQLite solution. None is a
verified zero-cost deployment for this account.

Once deployed, run the commands and same-account restart procedure in
[final readiness](FINAL_RELEASE_READINESS.md#deployment-and-external-checks).
The simulated-checkout SDK test creates and cancels an order; it does not prove
restart persistence. In a disposable account, retain the order ID and session,
have the host operator run `sudo systemctl restart twiggy`, reauthenticate as
the same account and check that order via tracking/history. Check desktop and
mobile through the real origin. Record results separately from local tests.

Walkthrough, within the public rules' 15–20 minutes: ordinary grounded search;
allergen conflict and eligible alternatives; reviewed meal intent; verified
allocation; synthetic disruption and bounded repair; explicit checkout;
tracking and retry assurance; eight-tool MCP discovery and test evidence.
State which steps were live, deterministic or mocked and do not claim an
official score or universal allergen safety.

Three-line submission description:

> Twiggy Genie is a conversational food-ordering simulator with profile-aware catalog search and explicit checkout approval.  
> It reviews structured meal requirements, independently verifies basket allocation, and repairs affected selections after a simulated disruption.  
> Its MCP service exposes eight tools; missing catalog facts remain unknown, ordering is simulated, and deployment acceptance and organizer coverage are reported separately.

For these examples, set `TWIGGY_PROJECT_DIR` to the reviewed local source directory. Historical results are not current deployment acceptance.

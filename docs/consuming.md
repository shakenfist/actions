# Consuming these actions

How to wire a repository up to the shared CI toolkit. For the input and
output surface of each action see [actions.md](actions.md); for how a
run flows through them see [ARCHITECTURE.md](https://github.com/shakenfist/actions/blob/main/ARCHITECTURE.md).

Everything here is resolved at `@main`. There are no version tags and no
release process, so whatever has landed in this repository is what your
next CI run gets.

## Adding Shaken Fist smoke CI to your repository

Two modes, depending on what "have I broken things?" means for your
repository. Both need a `[self-hosted, vm, debian-13]` runner.

**Mode 1 — your check is Shaken Fist's own smoke suite** (the component
you develop is deployed into the cluster and the standard suite
exercises it). This mode only tests YOUR change when your repository is
one of the components the deploy builds from a checkout — shakenfist,
client-python or agent-python. For any other repository it deploys pure
develop and your change is never exercised: use Mode 2 instead.

```yaml
jobs:
  smoke:
    uses: shakenfist/actions/.github/workflows/smoke-cluster.yml@main
    with:
      component: your-repo-name
      component_ref: ${{ github.sha }}
      tier: smoke
```

`test_kind` chooses the suite: `functional` (the default) or
`ansible-modules`. Any other value fails the job in its first steps,
before the deploy, with an "Unknown test_kind" annotation. Before that
check existed, a typo here deployed a full cluster, skipped every test,
and still passed.

Do **not** add `secrets: inherit`, here or when calling any other
reusable workflow in this repository. `smoke-cluster.yml` reads no
secret -- it reaches cluster nodes with the runner's on-disk key -- and
inheriting hands every secret your repository holds to a workflow called
at a moving `@main`. A reusable workflow here that needs a secret
declares it under `on.workflow_call.secrets`, and you pass that one by
name. The fleet
[reusable-workflow-secrets audit](https://github.com/shakenfist/development/blob/main/docs/audits/reusable-workflow-secrets.md)
reports a caller that inherits.

`smoke-cluster.yml` carries its own concurrency group, so callers do not
need one on the calling job. That group is merge-group aware: the
workflow inherits your event, and on `merge_group` your `github.ref` is
the per-attempt queue branch `gh-readonly-queue/<base>/pr-<N>-<SHA>`,
whose SHA GitHub mints afresh on every rebuild of the group. Keyed on
that alone, superseded merge groups were never cancelled and ran whole
clusters against the shared under-cloud
([shakenfist/kerbside#284](https://github.com/shakenfist/kerbside/issues/284)),
so the key now uses `github.event.merge_group.base_ref` in the queue.
That relies on your merge queue being serial — `max_entries_to_build: 1`,
which the fleet
[merge-queue-config audit](https://github.com/shakenfist/development/blob/main/docs/audits/merge-queue-config.md)
requires. If you raise it, several merge groups are live at once and
this key would cancel one the queue is still waiting on.

Only a run's first attempt takes that key. A "Re-run jobs" on an old
queue run keeps the `merge_group` event, and with it the base branch,
but it is not a queue build: with the shared key it would cancel the
entry the queue is building now, or be cancelled by it. A re-run
therefore keeps its own queue branch's group, through a
`github.run_attempt == '1'` test in the key.

In Mode 2 the concurrency group is yours to declare, and the same rule
applies to it, first-attempt test included:

```yaml
concurrency:
  group: >-
    ${{ github.workflow }}-<job>-${{
    github.event_name == 'merge_group' && github.run_attempt == '1'
    && format('merge_group-{0}', github.event.merge_group.base_ref)
    || github.ref }}
  cancel-in-progress: true
```

Replace `<job>` with the job's own id. Two jobs that kept the literal
placeholder would share a group and cancel each other.

A caller that invokes `smoke-cluster.yml` more than once on the same
ref -- a matrix of topologies, say -- passes a per-entry
`concurrency_key`, or the entries share a group and cancel each other.
**Keep that key to lower case letters, digits and dashes.** It is
embedded in the log bundle's artifact name, which forbids characters
like `/ \ : "`, and in the runner label the workflow binds its runner
with, which must match `^bind-[0-9]+-[0-9]+-[a-z0-9-]+$`. The label is
the stricter of the two, and its failure is the quieter: an upper-case
letter makes the binding malformed, no runner is ever started for the
job, and it waits for GitHub's 24 hour queue cancellation instead of
failing a step with a message.

The
[merge-group-cancellation audit](https://github.com/shakenfist/development/blob/main/docs/audits/merge-group-cancellation.md)
explains the rest of the pattern.

**Mode 2 — you want to run your own tests against a live cluster**
(nothing of yours is inside the cluster; you test your integration with
it). Add your own `actions/checkout` for your repository's test content
— setup-test-environment only checks out the Shaken Fist component
repositories:

```yaml
jobs:
  smoke:
    runs-on: [self-hosted, vm, debian-13, s-cluster]
    steps:
      - name: Setup test environment
        uses: shakenfist/actions/setup-test-environment@main

      - name: Build the smoke cluster
        id: cluster
        timeout-minutes: 90
        uses: shakenfist/actions/build-smoke-cluster@main

      - name: Run my tests against the cluster
        run: |
          # The cluster's API is on the primary; credentials are in
          # /etc/sf/sfrc on the cluster nodes. For example:
          ssh -i /srv/github/id_ci -o StrictHostKeyChecking=no \
              -o UserKnownHostsFile=/dev/null \
              debian@${{ steps.cluster.outputs.primary }} \
              '. /etc/sf/sfrc; /srv/shakenfist/venv/bin/sf-client node list'
```

The size element of that `runs-on` is not optional. The conductor takes
the runner size from the labels, and a `vm` runs-on which names none
falls back to the first entry in its size table -- `xs`, one vCPU and
2048 MB -- which is too small to drive the deploy. In Mode 1 the runner
is the reusable workflow's own, so the size is not yours to choose; in
Mode 2 the job is yours and so is the size.

### Runner sizes for jobs that build a cloud

A job that builds a cloud names `s-cloud` (a cloud on one node, such as
the `localhost` topology) or `s-cluster` (a multi-node cluster, such as
`slim-tier` or `slim-primary`) instead of `s`. Both have exactly the
footprint of `s` -- two vCPU and 4096 MB, enough for the runner to drive
the deploy -- because the cluster itself is built as separate instances.
What the token changes is where the job waits. The conductor reserves
capacity for each runner it starts at the largest demand of any job
waiting with the same image and size, because it cannot choose which of
those jobs the runner picks up. A cloud-building job waiting under plain
`s` therefore makes every lint runner on `s` reserve a whole cluster's
capacity, and the cluster jobs wait behind lint runners for capacity
they never use. Use the token in place of `s`, never alongside it, and
write it in lower case.

`smoke-cluster.yml` itself no longer names one of these tokens. It
binds a runner to each call instead: the job asks for a label unique to
that call, so the conductor starts a runner for it alone and reserves
capacity at that job's own measured demand rather than at the largest
demand in a shared pool. Its runner is still an `s` footprint, written
`bound-s`; what binding changes is the claim, not the machine. Mode 1
consumers need do nothing. The tokens above remain for a consumer's own
cloud-building jobs, which still pool. Binding one of those is
documented in shakenfist/private-ci `docs/capacity-claims.md`,
"Binding a job to its runner".

That job needs `s` because it builds wheels, installs a collection and
drives a whole ansible deploy from the runner. Its measured demand is
2.54-2.72 GB when it lands on a larger runner by accident. On `xs` it is
clamped to about 1.85 GB of 1927 MB usable, with no swap device: about
110 MB of headroom and no elasticity at all. The conductor's sizing
recommender cannot see that, because both its upsize triggers are
swap-based
([shakenfist/shakenfist#3696](https://github.com/shakenfist/shakenfist/issues/3696)).
`s`, two vCPU and 4096 MB, covers the 2.72 GB worst case with about a
third of the runner still free, and it is the recommender's own answer
rather than a guess: the same suites' accidental landings on `xl` all
generate downsize recommendations, and they all say `s`.

One footprint covers all three topologies because the widest deploy is
not the one it looks like. `slim-tier` is three nodes and `slim-primary`
five, and the measurements agree: the `slim-primary` jobs peak at
2678-2714 MB, while `slim-tier` sits at 2618 MB, below even some
single-node runs. The ceiling among the jobs routed through
`smoke-cluster.yml` is 2714 MB, the Ansible module tests. shakenfist's
node lifecycle job peaks slightly higher, at 2719 MB, but binds its own
runner, so it is sized in shakenfist's `functional-lanes.yml`.

The tokens exist only at `s`'s footprint: a cloud-building job whose
runner genuinely needs more than `s` keeps its plain size, and marks the
line with the measurement so that the `cloud-runner-size` consistency
criterion reports only the jobs that merely never asked. The marker
goes on the `runs-on:` line or the line immediately above it:

```yaml
runs-on: [self-hosted, vm, debian-13, m]  # audit-ok: cloud-runner-size -- peaks at 5.1 GB, measured 2026-12
```

The cluster's lifetime is the job: nothing tears it down explicitly, the
under-cloud reaper collects the test instances afterwards. The deploy
builds the shakenfist server and client wheels from the checkouts made
by setup-test-environment, so cross-repo changes must land in
dependency order.

### A cluster build can wait for capacity

The CI cluster may refuse an instance create because no node has room
at that moment. When it does, `build-smoke-cluster` and
`setup-kerbside-environment` wait for room rather than failing at
once. They give up after 30 minutes in total for a one-node build
(`localhost`, kerbside `all-in-one`). For a multi-node build they give
up after 10 minutes. A build that waits can take up to that much longer, so
leave room for it in your `timeout-minutes`. The 90 minutes in the
Mode 2 example above has room: a `localhost` build normally takes 6
to 7 minutes of it, deploy included. A build that runs out of time fails with
the cluster's own refusal message, followed by how long it waited. See
[Waiting for capacity](ansible.md#waiting-for-capacity).

### The headroom gate can fail a Mode 1 job

`smoke-cluster.yml` samples the cluster's spare capacity while the test
suite runs -- both `test_kind: functional` and `test_kind: ansible-modules`
are probed -- and prints a summary afterwards. That instrument
is deliberately unable to fail a build -- a probe which can fail the
thing it measures is measuring itself -- with one exception.

The summary ends in a verdict on the cluster's headroom: the ratio of
committed vCPU to the schedulable ledger, judged against a band fitted
to a distribution of past CI runs. When that verdict says the cluster
was outside the band and the job has opted in to the gate (see below),
the collection step exits non-zero and the job fails, with a message
saying so in as many words. Nothing else in the probe can do that:
every other failure it meets is logged and swallowed.

The distinction worth knowing when you see one is that this is not a
test failure and usually not about your change. It says the cluster the
suite ran on was the wrong size -- too tightly packed to schedule
reliably, or so empty that CI is paying for capacity it never uses. The
fix is a topology change in the fleet, not a change to your pull
request, so the useful response is to say so rather than to retry.

You will see it before you open the log: a band violation annotates the
run with "Cluster headroom outside the CI sizing band", which renders at
the top of the run summary.

The opposite case is annotated too. When the instrument itself fails --
no series was collected, the report or the verdict script is missing,
or the report exited for a reason other than the band -- the run carries
a "Headroom verdict withheld" warning, and a missing refusal census
carries "Refusal census not collected". Neither can fail your job. They
are there so that a run which measured nothing does not look like a
healthy one, and the step log says which failure it was. On a run that
failed before its tests -- a deploy that never finished, say -- the probe
never wrote a series, so the withheld warning appears beside the real
failure; it is a consequence of that failure, not a second one. A
component ref predating the headroom probe has neither probe nor report,
and is not annotated at all.

The gate is off unless you opt in, and it is ignored entirely for
`test_kind: ansible-modules`: that shape is probed, but no warn window has
measured it yet, so `smoke-cluster.yml` ands your `headroom_gate` with the
test kind rather than trusting a band that was never fitted to it. A
violation there is printed and annotated, never fatal.

Without the gate the verdict is still computed and printed, it just cannot
fail your job. Opt in only for a job shape a warn window has measured: the band is fitted in the
shakenfist repository against the shapes it has harvested, and this
workflow is consumed at `@main`, so there is no version of it you can
pin to instead. Opting in is one input:

```yaml
    with:
      component: your-repo-name
      component_ref: ${{ github.sha }}
      tier: full
      headroom_gate: true
```

An armed caller that wants to be able to switch the gate off without a
commit can pass an expression over a repository variable instead, as
shakenfist's merge matrix does with
`${{ vars.CI_HEADROOM_GATE != 'false' }}`: armed while the variable is
unset, disarmed by setting it to `false`. The expression has to evaluate
to a boolean -- `${{ vars.X }}` on its own is a string, and fails the
input's `type: boolean` validation before the job starts.

`tools/ci_headroom_verdict.sh` makes the decision, and both of its
guards fail towards not gating. A band violation is exit status 3 from
the report, and the report must name `BAND_VIOLATION_EXIT` in its source
before that status is believed: a report from an older component ref
need not implement the contract, and believing one costs a red job on an
innocent pull request, where the collection step's own version checks
(it greps the report's source before passing `--census-limit` or
`--waits`) cost at most a missing paragraph of log. A rename on either
side stops the gate loudly rather than gating on a coincidence. The
input reaches the script as `CI_HEADROOM_GATE`, which is off when unset,
empty or a recognisable negative (`0`, or `false`, `no` or `off` in
lower, title or upper case), so running the script by hand behaves like
a caller that never opted in, while anything else -- a typo included --
arms it. Because the workflow is consumed at `@main` and the under-cloud
can drift, an armed caller can turn red with nothing landing here;
`headroom_gate: false` in that caller is the one-line remedy.

Only Mode 1 is affected. Mode 2 builds its own cluster and never runs
the collection step.

The band, the numbers behind it and the evidence they were fitted to
live in
[PLAN-ci-cloud-sizing.md](https://github.com/shakenfist/shakenfist/blob/develop/docs/plans/PLAN-ci-cloud-sizing.md)
in the shakenfist repository, along with the report tool itself.

### What the headroom summary measures

The summary reports three instruments side by side and never merges them
into one number, because each misses what another sees, and a number
derived from all of them would hide which one produced it.

- The headroom **series** is what `tools/ci_headroom_launch.sh` starts: a
  poll of `/admin/resources` every few seconds through the test step. It
  shows a cloud sitting half empty, but it cannot see a scheduler
  refusal, which begins and ends between samples.
- The refusal **census** is the converse: a filtered Loki query, run on
  the primary, counting every candidate node the scheduler dropped, per
  stage, including on runs that pass. It reads Loki rather than the REST
  events API, whose routes are per object with no time filter, and
  because an instance refused with a 507 is queued for deletion and its
  events are hard deleted an hour later -- so the instances whose events
  matter most are the ones the API can no longer list.
- The **capacity waits** are the functional suite's own. Its
  `BaseTestCase.create_instance()` wrapper appends one JSON object per
  waited-out capacity refusal to `/srv/ci/traces/instance-waits.jsonl`,
  one line per wait so that concurrent stestr workers never coordinate.
  The file reaches the 90 day bundle through "Gather logs" like the rest
  of `/srv/ci/traces`; `tools/ci_headroom_collect.sh` copies it back only
  so that the wait summary is printed in the job log beside the others.

The census filter is a regular expression with five top-level
alternatives. The scheduler logs two stage forms: `schedule at stage X`
when candidates survived, and `schedule has no candidates at stage X,
aborting` when the stage exhausted them. The second is the refusal, and
it does not contain the first, so a substring filter on `schedule at
stage` would count refusals on healthy runs and drop every event behind a
507 -- exactly backwards. The other three are the capacity guard's audit
messages, which sit one layer below the stage check and are no substring
of the stage phrases or of each other. Without them the census never sees
the guard's own refusals, and its *Capacity guard census* section has
nothing to count however often the guard fires:

- `instance placement denied` is the ledger refusing a write.
- `placement admitted over namespace capacity claim` is a placement
  admitted over an advisory claim.
- `placement recorded despite exceeding capacity guard` is the forced
  ground-truth write: a placement which has already happened, recorded
  with the guard's enforcement off although the guard would have refused
  it. It matters more than its rarity suggests. Measured across 204 CI
  job-runs, a cluster's first 135 to 210 seconds (median 165) admit every
  placement unguarded, because `scheduler_node_capacity` has no rows
  until the reconciler's first pass, and the reconciler then records a
  node holding more than its own limit. That leaves the same end state as
  the forced write, and this event is the only thing which tells the
  defect from its lookalike.

The census cannot reuse the Loki dump that
`ansible/ci-gather-logs-loki.yml` puts in every bundle. That dump is taken
later, by "Gather logs", and is an unfiltered `{job="shakenfist"}` which
`tools/ci_loki_dump.py` caps at its newest 200000 entries, so on a busy run
it need not hold every refusal. Filtered, the census sits comfortably
inside Loki's default `max_entries_limit_per_query` of 5000 for a smoke
run: the guard messages are emitted once per placement, whereas the stage
events are emitted once per candidate node considered. A census holding
exactly that many entries is reported as possibly truncated rather than as
a complete count, which is the honest reading if that ever stops being
true.

### Deploy profiles

A deploy profile changes what the cluster deploys without any of the
change living here. It is a Jinja2 template in your checkout, named by
the `deploy_profile` input of `smoke-cluster.yml` (or
`build-smoke-cluster`, in Mode 2) as a path relative to
`GITHUB_WORKSPACE`:

```yaml
    with:
      component: shakenfist
      component_ref: ${{ github.sha }}
      topology: slim-tier
      deploy_profile: shakenfist/tools/ci-deploy-profiles/kerbside-slim-tier.yml.j2
```

The input is empty by default, and an empty input changes nothing: the
deploy command is the one it was before profiles existed.

The template renders against the topology facts the run wrote, never
against ansible, and an undefined name is an error rather than an empty
string. `nodes` maps each topology host name to its `name`,
`egress_ip`, `mesh_ip`, `is_hypervisor`, `is_network_node` and
`is_database_node`, so the primary's mesh address is
`{{ nodes.primary.mesh_ip }}`; `workspace` is the absolute
`GITHUB_WORKSPACE`. Host names come from the topology: `slim-tier` has
`primary`, `sf1` and `sf2`.

It must render to YAML with only these keys, all optional:

```yaml
groups:              # new inventory groups, by host name, with group vars
  kerbside:
    hosts: [sf2]
    vars:
      api_url: http://{{ nodes.primary.mesh_ip }}:13000
extra_vars:          # passed to site.yml after the fixed extra vars, so they win
  kerbside_url: http://{{ nodes.sf2.mesh_ip }}:13002
mariadb_sql: |       # run once with sudo mariadb on the primary, before the deploy
  CREATE DATABASE IF NOT EXISTS kerbside;
redeploy_check:      # deploy a second time; no matching unit may restart
  units: ['sf-*.service', 'kerbside-*.service']
test_env:            # exported into the test run; values are strings
  SF_CI_EXPECT_VDI_CONSOLE_PROXY: '1'
collections:         # installed beside Shaken Fist's collection, before the deploy
  - name: shakenfist.kerbside
    version: '>=0.8.0,<0.9.0'
```

`redeploy_check` runs the deploy a second time, with the same command
line less the `collections` install, inside `build-smoke-cluster`'s
deploy step, and fails that step if any matching unit restarted. Before
the second deploy,
`tools/ci-redeploy-check.py` records the systemd `InvocationID` of every
loaded unit matching a glob on every inventory host; afterwards it reads
them again and prints each unit as unchanged, new, restarted or
vanished. A restarted or vanished unit fails the step with an annotation
naming the unit and its host, and a new one is reported but allowed.
`InvocationID` changes on every start, including one systemd's own
`Restart=` made, so a crash-looping daemon cannot pass. A glob that
matches no unit on any host fails the check before the second deploy
rather than passing vacuously. A host that does not answer the first
time is skipped with a warning (slim-primary deliberately lists one that
never exists); one that answered then and not afterwards has vanished
units. The check runs straight after the first
deploy because later steps restart `sf-api` on purpose (the JWKS CA and
drain steps). The log shows each deploy's elapsed seconds; the second
costs roughly as long as the first, so check the build step's
`timeout-minutes` (90 in `smoke-cluster.yml`) has room.

`collections` installs ansible collections that `site.yml` needs but
Shaken Fist's collection does not carry, such as the role behind an
optional component. Each entry is an `ansible-galaxy` requirement with
a `name`, a `type` (`galaxy`, the default, `git`, `dir` or `file`) and
an optional `version`, and no other field. The deploy writes them to a
requirements file and runs `ansible-galaxy collection install -r` with
`--force` straight after installing Shaken Fist's collection, into the
same collections path, so `site.yml` finds both. That happens once:
`redeploy_check`'s second deploy runs against what the first installed.
A Galaxy entry takes a version range:

```yaml
collections:
  - name: shakenfist.kerbside
    version: '>=0.8.0,<0.9.0'
```

A `dir` entry installs a checkout's working tree, so a repository can
deploy the collection its own pull request changes. A `dir` or `file`
path must be absolute once rendered, because `ansible-galaxy` resolves a
relative path against the directory it runs in rather than the profile,
so build it from `workspace`:

```yaml
collections:
  - name: '{{ workspace }}/kerbside/ansible'
    type: dir
```

A `type: git` entry names the repository, either with the subdirectory
and ref in the name (`git+https://github.com/org/repo.git#/ansible,v1.2.3`)
or with the ref as `version`. Without `collections` nothing but Shaken
Fist's collection is installed, and the deploy commands are unchanged.

`test_env` is copied to the primary as a `0600` file and sourced after
`/etc/sf/sfrc` in the remote command that runs the suite, for both the
`functional` and `ansible-modules` test kinds, so a variable there wins
over one sfrc sets. Without a profile, or with no `test_env`, the remote
command is unchanged.

Anything else fails the deploy before it starts, with a "Deploy profile
rejected" annotation: an unknown key at any level, a host the topology
does not have, a group that already exists, a name the facts do not
define, or a collection without a name, with an unknown type, or with a
relative path. A profile may add groups but not change the ones the
inventory already has.

Extra vars and SQL usually carry credentials, even throwaway CI ones, so
they are written to `0600` files on the runner, the SQL reaches MariaDB
on stdin, and the log names variables but never shows their values.
`tools/ci-apply-deploy-profile.py`'s docstring is the full reference,
including the files it writes for later steps;
`tools/ci-redeploy-check.py`'s documents the restart check.

### What the log checks gate

The "Check logs" step runs `tools/ci_log_checks_loki.sh` on the primary,
where `build-smoke-cluster` installs a fresh Loki for each run. It fails
the job on any message from its forbidden lists, and prints, without
failing, the matches for its warning list. `tools/ci_log_checks.sh` is
the original gate, over a primary's `/var/log/syslog`, and the Loki
script reproduces its checks.

**The field contract.** Shaken Fist's daemons log structured JSON. The
Loki stream labels are exactly `{job="shakenfist", daemon=<daemon>,
host=<node>}`, and the line body carries `logger_name`, `ts`, `level`,
`pid`, `thread_name`, `message`, `exception_class`, `stack_trace`,
`module` and `function`, plus any `.with_fields()` keys. The checks
parse the line with `| json` and match the fields, never the raw line
with `|=`, which JSON-escaped quotes make brittle. The syslog script's
flat patterns that spanned the level column and the message ("ERROR
gunicorn", "ERROR sf") become a `level="ERROR"` match plus a message
match.

`shakenfist_utilities.logs.JsonFormatter.format()` ends with
`obj.update(extra_fields)`, so each `.with_fields()` key becomes a
top-level JSON key, and one named `message` overwrites the formatter's
own. That is why an event echo, whose log record's message is the
constant "Added event", can be matched on `message` at all. A value that
is itself a dict stays a nested object, though, and
`eventlog.add_event_multi()` passes the caller's extras under a key
named `extra`. Loki's `json` stage flattens nested objects with an
underscore, so an event's `extra.node_state` is the label
`extra_node_state`. This was verified rather than assumed: the record
the real formatter emits is

```json
{"message": "API query for node told node not ready",
 "extra": {"node_state": "error", "degraded_daemons": ["sf-queues"]}}
```

(other keys elided), and pushed into Loki 3.4.2, the release
`tools/ci-install-loki.sh` pins, `| json | extra_node_state != "error"`
drops it while `| json | node_state != "error"` drops nothing, because
`node_state` does not exist. `tests/test_ci_log_checks_loki.py` pins the
name and the LogQL with `curl` stubbed; only a smoke run exercises Loki
itself.

**Once stable.** Some messages are expected while the cluster starts and
forbidden after it settles. Loki has no line numbers to stand in for the
syslog script's "from line 1000", so the Loki checks anchor on time: the
earliest "Running cluster maintenance" line from `daemon="cluster"`. The
cluster maintainer logs it at the start of its first pass, which cannot
happen until a node has won the cluster lock and entered its elected
loop. If the marker is missing -- the cluster never elected, or the
message changed -- the anchor is the earliest Shaken Fist log line plus
60 seconds, and with no logs at all it is the start of the query window.

**The not-ready carve-out.** "API query for node told node not ready" is
forbidden once stable, except where the event's `node_state` is `error`:
the node resource health tests (issue 5089) drive a node into `error` on
purpose and assert that placement on it is refused. Any other state, or
none, still fails. Each script spells the message and the exempted state
itself, because `tools/run_remote` copies them to a node one at a time,
and `tests/test_ci_log_checks.py` holds the two in step. The syslog
script relies on the formatter's rendering, which is the same bytes Loki
gets, since the daemons' `SysLogHandler` carries the same
`JsonFormatter`: the key and value are double-quoted, and `json.dumps`'
`": "` separator is the optional space its pattern allows for.

No sibling once-stable pattern can re-flag the exempted line, for a
different reason in each script. In the syslog script it is structural:
"ERROR sf" is a flat-text pattern from the days of "LEVEL message"
lines, and a JSON line never puts the level next to the logger name, so
the event's level, which `eventlog.add_event_multi` chooses in the
shakenfist repository, does not matter. `test_error_level_line_is_still_exempt`
fails if that pattern is ever restructured to match parsed fields. In the
Loki script the same pattern already is parsed -- `level="ERROR"` and a
message containing "sf" -- so only the message's lack of an "sf"
substring keeps it off the exempted entry, a property of a string chosen
in another repository, which `NotReadySiblingPatternTest` pins. The
syslog filter is also line-wide where the Loki one tests the parsed
field, so a line that carried two nodes' states would be exempted by
one and counted by the other; no caller logs one, as the extras come from
a single node.

**What Loki cannot see.** Kernel lines (`apparmor="DENIED"`, segfaults),
an abseil or gRPC fatal on a daemon's stderr, and systemd's unit-state
lines never reach Loki, which carries only Shaken Fist's Python logs.
Shaken Fist keeps its state in MariaDB, so the syslog script's etcd
checks have no Loki successor.

The "Per-node system-level checks" step covers the rest:
`ansible/ci-node-checks.yml` runs `tools/ci_node_checks.sh` as root on
every node, and a failure on any reachable node fails the job. It reads
two things on each node, systemd's failed-unit list and this boot's
journal, and uses two scopes:

| Pattern | Origin | Read from |
|---|---|---|
| `apparmor="DENIED"` | kernel audit | the whole boot journal |
| `segfault` | kernel | the whole boot journal |
| `*** Check failure stack trace: ***` | abseil or gRPC C++ fatal | `sf-*` and `kerbside-*` unit journals |
| `State 'stop-sigterm' timed out. Killing.` | systemd | `sf-*` and `kerbside-*` unit journals |
| `Main process exited, code=exited` | systemd | `sf-*` and `kerbside-*` unit journals |
| `Failed with result 'exit-code'.` | systemd | `sf-*` and `kerbside-*` unit journals |

The systemd patterns are scoped to Shaken Fist's units because other
units, notably the distribution's dnsmasq, which Shaken Fist restarts as
networks come and go, routinely log a transient, self-recovered exit.
systemd records a unit's state messages in that unit's journal, so
`journalctl -u 'sf-*.service'` still catches a genuine `sf-database`
crash. The Kerbside SPICE proxy, which the `kerbside` deploy profile
installs, logs through Python logging to the journal and none of its
normal startup lines matches a pattern, so its units take the same
patterns, and a host without them has nothing for the globs to match.
Its `kerbside-api.service` restarts always, so a crash loop never shows
as a failed unit; any restart of a loaded Kerbside unit fails the check
instead.

A job whose name matches `*lifecycle*` kills and restarts nodes on
purpose, so for it the failed-unit, restart and unit-exit checks are
skipped. The kernel and C++ checks still run, since a segfault is a
fault whatever the job.

## Adding the mermaid diagram lint

Call `mermaid-lint-adopter.yml` as a job. Everything the lane needs --
the runner, the timeout, the concurrency group, the permissions, the
fork guard and the checkout -- is in the called workflow, so the caller
is its trigger and one `uses:` line. The runner travels with it as a
dependency rather than a convenience: the lane asks for the fleet's
self-hosted docker-capable pool, and a repository without access to it
sees the job queue until GitHub cancels it a day later rather than
fail, because a job with no matching runner never starts and
`timeout-minutes` does not cover queue time.

```yaml
name: Mermaid lint

permissions:
  contents: read

on:
  push:
    branches:
      - main
      - develop
    paths:
      - '**.md'
      # Whatever you called this file, so that editing the lane runs it.
      - '.github/workflows/mermaid-lint.yml'
      - 'tools/mermaid-lint-exclude'
      - '!REVIEWS.md'
  pull_request:
    paths:
      - '**.md'
      - '.github/workflows/mermaid-lint.yml'
      - 'tools/mermaid-lint-exclude'
      - '!REVIEWS.md'
  workflow_dispatch:

jobs:
  mermaid-lint:
    uses: shakenfist/actions/.github/workflows/mermaid-lint-adopter.yml@main
```

The `permissions:` block is the caller's to set, because a called
workflow can only narrow what the calling job gives it. The job here
narrows to `contents: read` and cannot escalate, so `contents: read`
is all the caller needs to grant.

Do not pass `secrets: inherit`: the action calls no API and its
checkout keeps no token, so an inherit hands every secret the
repository holds to a workflow in another one for no benefit.

Do not make the check required either. The trigger is path filtered, so
a pull request that touches no markdown never runs it, and a required
check that never runs stays pending forever -- the pull request cannot
merge and nothing says why. A fork's pull request skips the job for the
same reason by design, which is a skipped check rather than a passing
one. The lint is advisory: it fails the pull request visibly and blocks
nothing automatically.

The trigger is the caller's and cannot move here, because GitHub
resolves `on:` and its path filters in the repository the workflow file
sits in. That makes the path filter the one line a repository
legitimately adapts -- `shakenfist/shakenfist` excludes
`'!docs/components/**'`, a tree of generated pages -- and a later
pattern wins, so an exclusion goes last.

The lint reads every tracked markdown file on every run rather than the
changed ones, because a diagram can also be broken by a mermaid upgrade
that no diff touches. A repository with somebody else's documentation
vendored into it names that tree in `tools/mermaid-lint-exclude`, which
the checker reads from the caller's own checkout.

**An exclusion is written in two places.** GitHub Actions cannot read
`tools/mermaid-lint-exclude`, so a path added there is added to every
`paths:` list in the caller as well -- both of them when the caller has
a push trigger beside its pull_request one -- as `!path` or `!path/**`,
last. The two halves do different work: the file stops the checker
linting the tree, and the filter stops the lane running when only that
tree changed. Leaving the filter out lints the tree's siblings on a
change to it; leaving the file out lints the tree. See the mermaid-lint
section of [`actions.md`](actions.md) for why.

Keep `tools/mermaid-lint.sh`. It is not what CI runs -- it is the
wrapper that finds a clone of this repository and runs the same checker
by hand, which is the command `AGENTS.md` gives a developer -- and
`shakenfist/development` holds it to its template byte for byte, so
copy that file rather than editing one.

**The fleet audit does not recognise this shape yet.** The
`mermaid-lint-ci` criterion in `shakenfist/development` reads `uses:`
as a step and matches the action by name, and a repository calling this
workflow has no such step -- it has a job-level `uses:` of the workflow
instead. So the criterion reports that nothing lints the diagrams
there, and the weekly audit files an issue against a repository that
has in fact adopted correctly. The criterion change is tracked in
`shakenfist/development`; convert once it has landed rather than
before, and expect one audit issue in the window if it has not.

This repository's own `mermaid-lint.yml` is not this workflow and is
not a caller of it. It calls `./mermaid-lint` relatively, so that a
pull request here tests the checker it ships rather than the one
already published, and it carries two checks over files only this
repository has.

## Adding a bot-triggered workflow

`pr-bot-trigger` turns an `@shakenfist-bot` pull request comment into a
gated, authorized trigger for anything you want to run. Start from
[`templates/ci-review-automation/pr-retest.yml`](https://github.com/shakenfist/development/blob/main/templates/ci-review-automation/pr-retest.yml)
in `shakenfist/development` rather than writing one from scratch: it
is the reference caller, the `ci-review-automation` audit measures
copies of it, and this repository's own `pr-retest.yml` is an
unmodified copy.

Whatever you change in a copy, keep these:

* **A job-level `if:`** that requires a pull request comment, a
  commenter who is not a bot, and the phrase via `contains()`. The
  `contains()` is what stops every comment on every pull request from
  booking a runner, and the bot check stops a review that quotes a
  phrase back onto the pull request from firing it.
* **The fork guard, stated where the work happens.** The job that
  checks out, dispatches or pushes requires both `confirmed` and
  `same-repo` to be `'true'`, passed on through the trigger job's
  `outputs:`. The action already refuses forks, so this is redundant
  by design: a regression in the shared action cannot quietly widen
  what a copy runs.
* **Outputs reach shell through `env:`**, never as `${{ }}` inside a
  `run:` block. `pr-ref` is a branch name somebody else chose.
* **`timeout-minutes` on every job.** A trigger job is a few API calls, so
  anything long is a hang holding a runner.

See [pr-bot-trigger](actions.md#pr-bot-trigger) for what each output
means, and for `confirmed`, the single output that says the action
vouches for the rest.

## Adding the automated reviewer

Call `pr-auto-review.yml` as a job, gated on your test jobs via
`needs:`, and grant it the token scope it needs from the caller:

```yaml
jobs:
  automated_reviewer:
    needs: [lint, unit-tests]
    permissions:
      contents: read
      pull-requests: write
    uses: shakenfist/actions/.github/workflows/pr-auto-review.yml@main
```

Keep the `permissions:` block: the reviewer authenticates with
`github.token`, and that block is what gives the token its scope. As
with [every reusable workflow here](#adding-shaken-fist-smoke-ci-to-your-repository),
do not add `secrets: inherit`. The reviewer files no issues, so a
caller still granting `issues: write` can drop it; keeping it is
harmless, since the reusable workflow narrows what it is given.

The review job runs only for a `pull_request` event whose head branch
is in the calling repository, or one a maintainer has cleared (below).
Anything else skips it, silently and green: every other event the
calling workflow runs on -- `push`, `merge_group`, and
`workflow_dispatch`, which includes the run a retest request
dispatches.

A pull request is reviewed exactly once this way. The reviewer skips a
pull request the bot has already looked at unless `force` is set, and
this path deliberately does not set it, so deploy `pr-re-review.yml`
alongside or the fixes made in response to a review are never seen. The
shared templates for that and the other bot workflows live in
`shakenfist/development/templates/ci-review-automation/`.

One call per pull request needs nothing else. A caller that invokes
the reviewer more than once for the same pull request -- two sibling
jobs, or a matrix of them -- must pass a `concurrency_key` that
differs per invocation, as `smoke-cluster.yml` takes one, or the calls
share this workflow's concurrency group and the second cancels the
first. A reusable workflow cannot see its caller's job name, so the
caller is the only one that can tell them apart.

### Reviewing a contribution from outside the project

Off unless the caller asks for it:

```yaml
    uses: shakenfist/actions/.github/workflows/pr-auto-review.yml@main
    with:
      allow_external: true
```

With that, a pull request from a fork is reviewed once it carries the
`external-review-ok` label, which only somebody with write access to
the repository can apply. That label is the whole of the gate, and it
is deliberately a thing a maintainer does by hand: it records that a
person has read the change and is content for it to run here.

Three consequences worth knowing before turning it on.

**The caller's `needs:` is usually what skips the reviewer on a fork,
not this workflow.** A job whose dependency was skipped is skipped
itself, and the fork guards in a project's own CI mean several of
those dependencies skip on a fork pull request. Gate the reviewer on
the results it actually needs instead:

```yaml
    needs: [lint, unit-tests, smoke]
    if: >-
      always() && needs.lint.result == 'success'
      && needs.unit-tests.result == 'success'
      && needs.smoke.result != 'failure'
```

**Each new head is reviewed, where an internal pull request is
reviewed once.** A round normally ends with somebody commenting the
re-review trigger, which needs write access -- so a contributor
pushing fixes would otherwise have nothing look at them. The workflow
passes `review-scope: head` for a fork for that reason, and this is
also why the gate's cost is bounded: GitHub holds a workflow run from
an outside contributor until a maintainer approves it, so every review
in that loop is one somebody asked for by clicking approve.

**Until a publisher is live, nothing puts the review in front of the
contributor.** On a public repository a fork's `pull_request` run
holds a read-only `GITHUB_TOKEN` whatever `permissions:` the caller
grants, so the reviewer cannot post there at all -- and rather than
render a review and discard it, the workflow passes
`delivery: artifact` for a fork head and stages it. The review is
then in the run's `pr-review-bundle` artifact, which anybody with a
GitHub account can download, maintainer or not: it is not gated on
write access. What is missing is not access but notice. Nothing
comments, nothing links it, and the job is green, so in practice
nobody reads it unless a maintainer goes looking. The loop above
describes what a fork review costs and how often it runs, not what
reaches the pull request; deploying the publisher below is what carries
it across, and somebody has to do it by hand until then.

There is no way to ask for a *fresh* review of a fork's current head.
`pr-re-review.yml` refuses fork pull requests, and the automatic lane
will not review a head it has already reviewed. If a review ends
unusably -- a turn budget exhausted, say -- the next push draws
another, and that is the whole of the recovery.

What this does not change: the reviewer still reads with `Read`,
`Grep` and `Glob` in the checkout only, holds no token, and ignores
every settings file. What it does change is where it takes the
project's conventions from, and who the review is written for; see
[review-pr-with-claude](actions.md#review-pr-with-claude).

## Publishing a staged review

A refused or failed publish shows up only in the Actions tab of the
repository's default branch: the run is not one of the pull request's
checks, and the producing job has already reported a staged review as
posted. Watch this workflow's failures the way a nightly is watched,
not the way a pull request's checks are.

A review staged as an artifact is posted by a second workflow run,
raised after the one that produced it has finished. Until that lane is
deployed on a repository, a staged review stays in the artifact and
nothing carries it across.

Deploying it does more than rescue a fork's review. `pr-auto-review.yml`
asks [`review-delivery-mode`](actions.md#review-delivery-mode), on every
run, whether this repository has a live publisher watching the workflow
the reviewer is running in; where it has, every one of the repository's
own pull request reviews is staged too, and the comment arrives from the
publisher's run rather than from the reviewer's job. So landing the stub
changes where all of a repository's reviews come from, not just the ones
it could not post before.

The lane is in two halves, for a reason worth knowing before you
deploy it. The logic is this repository's
[`pr-review-publish.yml`](actions.md#the-publishing-workflow), a
reusable workflow that downloads the bundle and posts it. The trigger
cannot be: a `workflow_run` workflow fires only from a file on the
repository's own default branch, so each repository carries its own
small stub that names its CI workflow and calls ours.

Copy the stub from `templates/ci-review-automation/` in
`shakenfist/development`, alongside the other bot workflows, and change
the one thing it cannot know -- the name of your CI workflow -- as you
do for `pr-retest.yml`'s dispatch target. It looks like this:

```yaml
on:
  workflow_run:
    # The name of your CI workflow, as its `name:` spells it. This
    # cannot be an expression, so it is the one per-repository edit.
    workflows: ["CI"]
    types: [completed]
  workflow_dispatch:
    inputs:
      run_id:
        description: 'Run id of the review run to publish'
        required: true
        type: string

permissions:
  actions: read
  contents: read
  pull-requests: write
  issues: write

jobs:
  publish:
    if: >-
      github.event_name == 'workflow_dispatch' ||
      github.event.workflow_run.event == 'pull_request'
    uses: shakenfist/actions/.github/workflows/pr-review-publish.yml@main
    with:
      run_id: ${{ github.event.workflow_run.id || inputs.run_id }}
      event_head_sha: ${{ github.event.workflow_run.head_sha }}
```

Five things about that are load bearing:

* **The workflow name is matched literally, and a mismatch is quiet.**
  `review-delivery-mode` compares `workflows:` against the running
  workflow's `name:` character for character -- `Functional Tests` is
  not `Functional tests`. A stub naming the wrong one looks deployed,
  never fires, and leaves the repository on `inline` delivery: nothing
  goes red, nothing is staged, and the only place it is said is the
  reviewer job's own summary. Check it there after the stub merges.
* **No `branches:` filter on the trigger.** A fork's head branch is
  named whatever the contributor chose, and a filter on branch names
  would skip exactly the pull requests this exists for. The job's
  `if:` gates on the *event* the producing run was for instead.
* **The caller grants all four scopes.** A called workflow cannot hold
  more than its caller does, and `actions: read` is the one that is
  easy to leave out: naming any scope at all sets every unnamed one to
  none, and the bundle is downloaded through the Actions API.
* **It runs whatever the producing run concluded.** A reviewer job
  that staged a bundle and then failed is the case this was built for,
  so there is no `conclusion` check.
* **The stub must be on the default branch before it fires.** That is
  what the `workflow_dispatch` is for: it is the only way to exercise
  the lane, by passing the run id of a review run by hand, while the
  stub is still on a pull request.

Most runs stage no bundle, so most of these runs post nothing and
finish green, with the job summary saying which path they took. See
[publish-pr-review](actions.md#publish-pr-review) for what the
publisher validates before it posts, and what it refuses.

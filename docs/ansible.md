# The CI playbooks

The `ansible/` directory contains playbooks used by CI workflows for
provisioning and configuring test infrastructure. They are invoked by
the composite actions rather than run directly; `build-smoke-cluster` is
the main caller.

- **ci-image.yml**: Builds CI base images with pre-installed packages.
- **ci-dependencies.yml**: Downloads and caches VM images and GitHub action archives.
- **ci-instar-testdata.yml**: Builds the instar-testdata cache disk; see
  [The instar-testdata disk](#the-instar-testdata-disk).
- **ci-topology-\*.yml**: Provisions multi-node test clusters.
- **ci-gather-logs-loki.yml**: Collects logs from test nodes after runs,
  plus a dump of the cluster's central Loki; see
  [Gathering logs](#gathering-logs). `smoke-cluster.yml` and shakenfist's
  functional tests both run it.
- **ci-gather-logs.yml**: The pre-Loki version of the above, kept beside it.

`ci-topology-*.yml` is where the shape of the under-cloud is chosen:
`localhost` for the single-node smoke case, `slim-primary` and
`slim-tier` for multi-node. Each writes a JSON facts file which
`tools/ci-make-inventory.py` turns into the deploy inventory, so one
code path covers every node count.

`slim-primary` is a 4 vCPU / 4 GiB primary and five 4 vCPU hypervisors,
sf-1 to sf-5. The hypervisors' RAM is `sf_node_ram_mb` at the top of
the playbook: 8 GiB since October 2026, as a trial down from 12 GiB so
that three of shakenfist's slim-primary merge queue jobs can fit on the
under-cloud at once rather than two. Three fit only when sfcbr has more
than about 177,000 MiB claimable, which is the upper part of its usual
range; below that, two still do. The measurements behind it and what
would end the trial follow.

The trial reaches every caller of `slim-primary`, not only shakenfist's
merge queue: the canary and any other repository or branch that builds
the topology get 8 GiB nodes on their next run, since a merge to `main`
is a deploy. No caller can opt out, so if one starts OOM-killing guests,
the fix is a commit here putting `sf_node_ram_mb` back to 12288.
`slim-tier`'s nodes stay at 12 GiB, as do those of
`ci-topology-slim-primary-released.yml`, which no workflow runs.

**The measurements.** shakenfist's 140 slim-primary functional test runs
of 2026-10-12 to 2026-10-18 (28 per job) built 700 sf-N nodes, 686 of
which have RSS samples. The highest host-side RSS each of those reached
had a median of 5.5 GiB, a p90 of 6.9 GiB and a maximum of 8.1 GiB; two
nodes went above 8 GiB, both in the Debian 13 cluster job. That RSS
includes the nested guests and the node's own page cache, and the cache
shrinks to fit a smaller node. Five nodes at 12 GiB allocate 69,632 MiB
per run with the primary and the runner, which the conductor claims on
sfcbr at 1.2x, 83,559 MiB; against sfcbr's roughly 170,000-190,000 MiB of
claimable memory only two jobs fit at once. At 8 GiB the allocation is
49,152 MiB and the claim 58,983 MiB, and three claims need 176,949 MiB.
The conductor sizes the claim from the last 14 days of runs, so the
claim follows `sf_node_ram_mb` about two weeks after it changes.

Inside the nested cloud this halves guest headroom: a plain hypervisor
idles with about 4.4 GiB free above its 2 GiB reservation, and sf-1, the
network node, has about 2.5 GiB above a reservation clamped to half the
node. That still fits node lifecycle's two 1 GiB guests pinned to every
hypervisor, sf-1 included, but not by much. The trial is judged against
that week on whether three slim-primary jobs actually run at once on
sfcbr, allowing for days when claimable memory is below 177,000 MiB,
whether merge groups finish sooner once the claim has followed, and
whether the smoke tests' pass rate and duration hold. `slim-tier` is
left out of it deliberately: its nodes reach 11.4 GiB.

## Instance readiness

Every playbook that creates instances waits for them before using them,
and that wait is in two parts.

The cheap part is the familiar `wait_for` on port 22 with
`search_regex: OpenSSH`. It only proves sshd is listening and has emitted
a banner, which is enough to fail fast on a guest that never booted, and
nothing more than that. sshd answers early in boot; cloud-init then
regenerates the host keys and restarts sshd, so a connection landing in
that window is dropped with "connection refused". On a busy hypervisor
that window is wide enough to be hit regularly.

`ci-image.yml` wraps that wait in `tasks/wait-for-ssh-with-refloat.yml`,
for a failure the wait alone cannot recover from. The 2026-07-19
nightly image build investigation found that roughly a fifth of
instance creations on the shared ci-images network never became
reachable on their floating IP within the wait window, while the guest
itself was healthy: the in-guest agent was up and sshd was listening.
Removing and re-adding the floating IP rebuilds the veth pair, DNAT
rule and ARP state on the network node, so on a timeout the task file
logs diagnostics, defloats, refloats and waits once more. A builder with
no floating IP (`float_builder` false) has nothing to rebuild, and there
the timeout is fatal.

The real gate is `ansible/tasks/wait-for-cloud-init.yml`, imported by a
short play targeting the freshly created hosts:

```yaml
- name: Wait for instances to finish cloud-init
  hosts: allsf
  gather_facts: false
  tasks:
    - import_tasks: tasks/wait-for-cloud-init.yml
```

It establishes a real authenticated connection by running `ssh ...
/bin/true` against the host, retrying until it succeeds or until 300
seconds have passed, and then runs `cloud-init status --wait` with `raw`,
which blocks until cloud-init reaches a terminal state. Both steps absorb
a slow hypervisor without a magic sleep. The exit code is deliberately
ignored -- the gate exists to wait out the cloud-init window, not to
assert cloud-init succeeded, and a genuinely broken guest produces a
better error in the tasks that follow.
`--wait` has no timeout of its own, so it is capped with `timeout 600`
rather than being allowed to consume the whole workflow budget.

Nothing in the gate runs a module on the target, and that is the point of
its present shape. A module arrives as a wrapper needing Python 3.9 or
newer on the managed node, and the oVirt lane's guest is Rocky 8, whose
`python3` is 3.6. The gate used to be `wait_for_connection`, whose probe
is the `ping` module, so on that guest it spent its whole 300s timeout
failing to parse its own wrapper and reported `timed out waiting for ping
module test: 'ping'` -- against a guest which was answering ssh the entire
time. It took the kerbside merge queue down for six consecutive runs
(shakenfist/kerbside#446). Readiness is an ssh question, so the gate asks
it over ssh and keeps working on any guest we can log into, not only on
the ones Ansible can still manage.

The probe is a `command` delegated to the controller rather than a `raw`
task with `until`, because retries do not apply to an unreachable host:
Ansible drops that host on the first attempt and the play moves on, which
would step over the sshd restart window silently.

Its retry loop is inside the command, under a single `timeout`, rather
than being Ansible's `until`/`retries`. `until` bounds how many attempts
are made, not how long they take, and the two only agree while a failed
attempt costs nothing. A refused connection does return instantly, but
the attempt this gate exists for is the other kind -- a loaded hypervisor
where sshd accepts and is then slow, a guest mid-bounce dropping rather
than refusing -- and that attempt runs to its cap. Sixty of those would
have been 35 minutes against the 300 seconds the budget below is written
around. A wall-clock bound is what `wait_for_connection` gave us, so the
probe keeps one.

`tests/test_ansible_readiness.py` asserts each half of this -- that the
gate opens an authenticated ssh connection, that the probe is bounded and
does retry, that its command carries no newline (a folded block scalar
keeps the newline on any line indented past its first, and in a shell
script that ends the command early), and that every module the gate runs
is either `raw`, an action plugin, or delegated to localhost.

The probe returns on the first connection that authenticates, which is
usually the sshd that is about to be restarted, so the `cloud-init status`
command can itself land in the bounce. Both attempts run with
`ignore_unreachable`, and the first is retried once behind a second
probe, so the gate cannot fail the play with the flake it exists to
remove. Because both attempts are failure tolerant, the result may carry
no return code at all; the log line that reports it defaults every field
it interpolates, and names the missing return code rather than printing a
bare "unknown" -- that case means the gate returned without waiting for
anything. The two attempts register separately and a `set_fact` picks the
one that ran: registering both under one name meant the skipped retry
overwrote the real result, and every healthy gate reported itself as one
that never ran.

Budget for the slow path when reading a timeout. One gate can spend
about twenty minutes on one host -- 300s waiting for a connection, an
unreachable attempt, 300s waiting for the replacement sshd, then the
600s cap in the retry. That figure is per fork batch rather than per
play: nothing here sets `forks`, so Ansible's default of five applies,
and the largest topology puts six hosts in `allsf`, which is two
batches.

The topology playbooks are the ones that run under a GitHub timeout.
`build-smoke-cluster` invokes `ci-topology-<topology>.yml`, which
imports the gate once, under the 90 minute `timeout-minutes` on that
step in `smoke-cluster.yml`. `ci-image.yml` and `ci-image-desktop.yml`
import the gate twice each, but nothing in this repository invokes
them -- they are driven by conductor, with no GitHub timeout over them.
On the normal path, where cloud-init has already finished by the time
SSH answers, the gate costs seconds either way.

The gate matters even where nothing SSHes in directly afterwards: on the
image build and topology playbooks it stops Ansible's package tasks from
fighting cloud-init for the dpkg lock.

New playbooks that create instances should follow the same pattern. Put
the readiness play immediately after the provisioning play, before the
first play that does real work on the new hosts.
`tests/test_ansible_readiness.py` enforces this: it parses every YAML
file under `ansible/`, works out which plays create instances, and fails
if any of them is not followed by a readiness play that both imports the
gate and targets the hosts that play added. Matching on hosts rather
than on position is what makes a partially gated playbook fail: the two
image playbooks each build two independent instances, so a gate play
copied without changing its `hosts:` would otherwise pass. That
check exists because the invariant cannot be tested any other way before
merge -- the fabric is not available on a dev host -- and because it has
already been broken once, when only one of twelve provisioning paths
grew the gate.

## Waiting for capacity

The CI cluster sometimes refuses an instance create because no node
has room at that moment. Without a wait, that refusal fails the build.
The topology and kerbside playbooks wait for room instead, with
`sf_instance`'s `capacity_wait` option. The option is described in
[shakenfist's Ansible guide](https://github.com/shakenfist/shakenfist/blob/develop/docs/user_guide/ansible.md).
It replays two kinds of refusal, and no others:

- a 507 that the server marked `transient`;
- a preflight abort for capacity, on a create awaited to boot (`await`) or
  only to placement (`await_placement`).

Replays are at least a minute apart. Before each replay, the module
deletes the refused instance record, so the replay can reuse the name.

Each playbook gives the whole run one budget, `capacity_wait_budget`,
in seconds:

| Playbook | `capacity_wait_budget` |
|---|---|
| `ci-topology-localhost.yml` | 2400 |
| `kerbside-single-node.yml` | 1800 |
| `proxmox-single-node.yml` | 1800 |
| `ci-topology-slim-tier.yml` | 600 |
| `ci-topology-slim-primary.yml` | 600 |
| `kerbside-multi-node.yml` | 600 |
| `kerbside-multi-node-2.yml` | 600 |

`ci-topology-localhost.yml` has the longest budget, and it is the one to
be careful with, because `localhost` is `smoke-cluster.yml`'s default
`topology`. Every caller which omits that input provisions through this
playbook, so its consumers are not one lane but four:

| Consumer | Runs on | Gates |
|---|---|---|
| shakenfist `smoke_collection` | every pull request touching code | no (excludes `merge_group`) |
| client-python `functional_matrix` | pull requests **and `merge_group`** | yes, the merge queue |
| this repository's `canary.yml` | every push to `main` | no, post-merge |
| shakenfist `debian-13-localhost` | weekly | no |

Only the last names the topology explicitly. So a bigger number here is
not free, and "it only costs a weekly job" is not an argument available
to it: one consumer holds a merge queue entry for the duration, and
everything behind that entry waits with it.

Three of those four rows name workflows in other repositories, and
nothing here notices when one of them starts or stops passing
`topology`, so the table is a snapshot taken on 2026-11-09. Re-derive
it by grepping the fleet for callers of `smoke-cluster.yml` and
checking which omit the input: a caller which omits it provisions
through this playbook.

What makes a longer wait worth having anyway is that it costs nothing
until the cluster has already refused -- on a cluster with room there is
no wait at all -- and when there is no room the choice is between
failing a change for something which is not its fault and taking longer
to pass it. On 2026-11-08 the weekly lane spent its whole 1800 second
budget over 27 refusals at the `sufficient_idle_memory` stage and gave
up 25 seconds before the merge queue clusters ahead of it released their
memory (shakenfist/shakenfist#4741). 2400 covers that contention window
while adding only ten minutes to the worst case a gating consumer can
suffer. It is a margin chosen rather than measured: 1825 would have
passed that run, and one incident cannot say whether 2400 is generous.
So if a lane ever exhausts 2400, read that as the contention window
having grown rather than as this number being wrong, and take it to
shakenfist/actions#245 rather than bumping it again -- a bigger shared
number costs the gating consumer most, and the ceiling below has little
left to give. `tools/ci_headroom_collect.sh`'s wait trace is not the
evidence for any of this: it records the waits the functional suite's
own creates made inside the smoke cluster, not under-cloud topology
refusals.

The ceiling is not patience but `smoke-cluster.yml`'s 90 minute
`timeout-minutes` on "Build the smoke cluster", which the wait shares
with everything else in that step: the cloud-init readiness gate
described above, whose slow path is the about-twenty-minutes figure that
section gives; the deploy, about 8 minutes; a second deploy when the
caller's profile sets `redeploy_check`; and about 6 minutes of
collection install, inventory generation, schedulable wait and base
image import, measured on a run which waited for no capacity at all.
Against the 90 minutes that leaves:

| Budget | Wait + gate + deploy + rest | Spare | With `redeploy_check` |
|---|---|---|---|
| 1800 | 30 + 20 + 8 + 6 = 64 min | 26 min | 72 min, 18 spare |
| 2400 | 40 + 20 + 8 + 6 = 74 min | 16 min | 82 min, 8 spare |
| 3600 | 60 + 20 + 8 + 6 = 94 min | **over** | 102 min, over |

So 3600 does not fit at all once the gate's own documented slow path is
counted, and 2400 is the largest round number which still leaves room
for a `redeploy_check` profile. A step timeout kills the job with no
capacity diagnosis at all, which is a worse failure than the refusal it
would replace, so that margin is the point of the number rather than a
detail of it.

Two things this number does not express. The waiting job is itself a VM
on the same under-cloud (`runs-on: [self-hosted, bound-debian-13,
bound-s, "bind-..."]`) and the conductor holds its runner claim for the
whole wait, so a refused build pins under-cloud capacity during exactly
the contended window other pending jobs are queued in. A bigger number
is therefore not free, but since `smoke-cluster.yml` bound its runner
the cost of it falls on the job which chose it rather than on a pool:
the claim is the job's own, sized at its own observed peak, instead of
setting the claim of every other job that shared `s-cloud`. The
conclusion survives the change, for the narrower reason. And instance
shape is not what sets this playbook apart -- `kerbside-single-node.yml`
creates an identically sized instance (`vcpus: 12`, `memory: 16384`) and
stays at 1800. What distinguishes this one is how many workflows reach
it by default.

Those four consumers do not want the same thing: a weekly lane nobody is
waiting on can afford to wait an hour, and a merge queue entry would
rather fail fast and be re-enqueued. One number in the playbook cannot
serve both, which is why the budget belongs with the caller. See
shakenfist/actions#245.

`proxmox-single-node.yml` waits for a different reason to
`ci-topology-localhost.yml`: not many consumers, but no second chance.
Its one instance is smaller than a topology primary (4 vCPU and 8192
MB against 12 and 16384), and the cluster refuses it at
`sufficient_idle_memory` all the same when the merge queue is holding
memory -- and until this, the first refusal failed the run. Both legs
of the weekly substrate matrix died that way on 2026-12-20, on a
transient 507 this wait would have replayed -- and that lane exists to
catch upstream Proxmox drift, so a red run for a reason which is not
drift is worse than a slow one (shakenfist/actions#326). The create is
awaited to boot, so no `await_placement` probe is involved. 1800 fits
well inside the lane's own 90 minute `timeout-minutes`: a successful
deploy is 8 to 10 minutes, so the worst case is 30 minutes of wait, 10
of `await_timeout` and that deploy, leaving about half an hour spare.
`deploy-proxmox-on-shakenfist` exposes no input for the budget, so a
consumer's lane gets this number too. No budget here has been sized
against a measurement, this one included: each is a first estimate,
and re-sizing them waits on the refusal measurement private-ci's
`PLAN-placeable-claims` will produce.

No other playbook waits. `ci-topology-localhost-released.yml`,
`ci-topology-localhost-upgrade.yml` and
`ci-topology-slim-primary-released.yml` still fail on the first
refusal. No workflow runs them, so a change there would go untested.
The image-build playbooks (`ci-image.yml`, `ci-image-desktop.yml`,
`ci-dependencies.yml`, `ci-instar-testdata.yml`) are left out too.
They belong to private-ci's ci-images builder, which holds its own
capacity claim, so adopting the wait there is that builder's change.
`tests/test_capacity_wait.py` holds the table above to the playbooks,
and checks that each create is counted by the task straight after it.

The fact `sf_capacity_waited` holds the total spent so far. It starts at
0 in the play's first `set_fact`. After each create, the playbook adds
the `capacity_waited.seconds` that `sf_instance` returned. Each create
passes what is left of the budget, `capacity_wait_budget -
sf_capacity_waited`, as its `capacity_wait`, and never less than 0.
The budget counts only seconds spent waiting, not time since the play
started. `kerbside-multi-node-2.yml` creates and boots eight instances
in turn. A deadline set when the play started would have run out on
those boots, and the last instances would get no wait at all. The
kerbside playbooks keep this count in `kerbside-create-instance.yml`,
which they include once per instance. The two `slim-*` topologies do
the same with `tasks/create-topology-node.yml`, included in a loop over
the `topology_nodes` list in their vars. Because `sf_capacity_waited`
is a fact, its total carries over from one include to the next. A loop
over a bare `sf_instance` task would not work: no other task runs
between the items of a loop, so every create would see the same
`sf_capacity_waited` and be handed the whole budget.

The `slim-*` worker nodes are awaited to placement with
`await_placement`, not to boot. An unawaited create returns before the
scheduler has run preflight, so the wait cannot see a capacity abort,
and the build would fail at the SSH banner wait instead
(shakenfist/actions#207). Awaiting placement lets the wait *see* the
abort within seconds; the replay itself follows at the next replay
interval, which is at least a minute later, as above. The boots still
overlap and the readiness play waits for them. A node awaited only to
placement gets a 300 second `await_timeout`.

`tasks/create-topology-node.yml` passes the option only when
`tools/probe-await-placement.py` says the installed collection has it
(shakenfist/shakenfist#4746). The probe gives one of three answers --
`yes`, `no`, or `unknown` when it could not find out -- and only `yes`
passes the option, so a probe that failed is not read as a collection
without the option. Otherwise the option is left out and a shakenfist
checkout without it still builds, but without the replay.

That matters enough to be visible without anyone reading a green log,
so the `Build infrastructure` step of `build-smoke-cluster` asks the
same script and raises a GitHub Actions warning annotation, with a
different title for each of the two degraded answers. The topology play
also reports the answer, but only as a `debug` line, which reaches no
callback and no play recap however it is worded -- which is why the
annotation exists.

After each create, the play prints the module's whole `log` and its
`capacity_waited`, because Ansible itself prints the log only when the
task fails, and a node refused for capacity and then successfully
replayed is the case most worth seeing. Note that this means the
module's full log is published to the build log: a line added to
`sf_instance` which printed a create parameter rather than naming it
would be published from here. At the time of writing it names them --
`ssh_key`, `user_data` and `namespace` are logged by key, not value.

It prints the whole log rather than selecting lines from it, because
the wording is shakenfist/shakenfist's to change, and a filter here
would be an allow-list over prose this repository does not own. A
`placed|placement` filter both dropped the refusal and replay lines it
was meant to surface and would have published any later line that
happened to use one of those words. Checked against the module, every
optional parameter is logged by name only (`Instance dirty: <key> has
changed`), and only `name`, `cpu`, `ram` and the disk and video
specifications have their values printed.

To change the budget, set it as an extra var:
`--extra-vars capacity_wait_budget=N`. Setting it to 0 turns the wait
off. No action input sets this, so CI runs use the values in the table.
`kerbside-create-instance.yml` sends no `capacity_wait` at all when the
calling play sets no budget, or sets it to 0. So a play outside CI that
includes the file behaves as it did before. The same applies to a
homelab overlay that imports `kerbside-single-node.yml` and passes
`capacity_wait_budget=0`. Either kind of play still works with a
collection that does not have the option.

**Worst case.** A single create can take `capacity_wait` plus its
`await_timeout`, which is 600 seconds in every one of these playbooks,
or 300 for a `slim-*` node awaited only to placement.
The capacity clock and the boot clock are separate. The wait ends
when the cluster accepts the create, and the boot then gets its full
`await_timeout`. A whole run can spend at most its budget waiting, on
top of its usual time. So the build step of a `localhost` smoke
cluster can take up to 40 minutes longer than before, and a
`kerbside-single-node.yml` build up to 30. That step, deploy included,
normally takes 6 to 7 minutes: that was the median and maximum over
successful shakenfist pull request runs in October 2026. For
`localhost` that is no longer comfortably under the 90 minute
`timeout-minutes` on the step in `smoke-cluster.yml`, which is why
that budget carries a ceiling table of its own above; read it before
raising the number again. The multi-instance `slim-*` builds take 9 to
12 minutes, plus at most 10 minutes of waiting.
When the budget runs out, the task fails with the server's last
refusal message, followed by how long it waited. So a log search for
the server's text still finds the failure.

**The collection must have the option.** Each topology and kerbside
playbook passes `capacity_wait`, so it needs a `shakenfist.shakenfist`
collection that has the option. Against an older collection, the first
create fails with "Unsupported parameters for
(shakenfist.shakenfist.sf_instance) module: capacity_wait".
`tools/install-collection.sh` builds the collection from the job's
shakenfist checkout. That checkout is `develop` in every repository
except shakenfist. shakenfist's own jobs check out the event's ref,
which for a pull request is its merge with `develop`. So the shakenfist
change that added the option had to reach `develop` before these
playbooks could pass it. A re-run of a shakenfist pull request's
older run builds that run's original merge commit. If that commit
predates the option, the re-run fails as shown above. Pushing to the
pull request again builds a new merge commit, which fixes it.

## Installing the collection reaches galaxy.ansible.com

The collection tarball is local, but its dependencies are not:
`shakenfist.kerbside` among them comes from Galaxy on every install.
Galaxy answers HTTP 500 often enough to have failed merge groups on
changes that could not cause it (shakenfist/shakenfist#4632). So
`install-collection.sh` and `deploy-collection.sh` install through
`tools/ansible-galaxy-retry.sh`, which retries a failure whose output
looks like the network or the server, up to four attempts 15, 30 and 60
seconds apart. Anything else fails at once with ansible-galaxy's own
status. That covers a bad requirements file, a missing tarball and an
unresolvable dependency. `tests/test_ansible_galaxy_retry.py` holds that
line with a fake `ansible-galaxy`. One install is not wrapped yet:
smoke-cluster.yml's ansible module tests install the collection on the
primary node, where the wrapper is not shipped (#206).

## The mesh interface

Multi-node topologies give each node a second NIC on a private mesh
network, and configure it from ansible rather than from the Shaken Fist
network definition. Both halves of that are deliberate.

The instance is created with no address on that interface:

```yaml
networkspecs:
  - network_uuid={{identifier}},address=10.0.0.10
  - network_uuid={{meshnetwork['meta']['uuid']}},address=none
```

`address=none` is there because cloud-init will otherwise sometimes pick
the mesh interface as the default route, which breaks egress. So the
address is assigned afterwards, once cloud-init has finished, and the MTU
is written by hand because there is no lease to learn it from.

Nothing else in the system configures that interface. `ci-make-inventory.py`
keys the mesh NIC as `eth1`, and `build-smoke-cluster` reads the primary's
mesh address to point `mariadb_host` and `loki_url` at it, so a node whose
mesh interface never comes up does not fail here -- it fails later, in the
deploy, when nodes cannot reach the database.

### Choosing a renderer

Three tools can do the configuring, and which one applies is **detected
from the guest, not inferred from its Debian release**:

| `mesh_style` | Selected when | Writes |
|---|---|---|
| `ifupdown` | Debian 10 or 11 | `/etc/network/interfaces.d/60-sf-mesh-net` |
| `netplan` | `/usr/sbin/netplan` exists | `/etc/netplan/99-sfci.yaml` |
| `networkd` | it does not | `/etc/systemd/network/05-sfci-eth1.network` |

The `ifupdown` arm names its two releases explicitly rather than testing
`version < 12`. On testing and sid `ansible_distribution_version` is
`n/a` or a codename, `| int` turns that into 0, and 0 is less than 12 --
so a networkd-only image would have been sent to the ifupdown arm. Both
those releases are frozen, so the list cannot go stale.

The `05-` prefix is load bearing. systemd-networkd applies only the
**first** `.network` file, in lexical order, whose `[Match]` fits a link,
and cloud-init writes `10-cloud-init-<nic>.network` on an image it
renders with the networkd backend. A higher-numbered file would lose that
race silently: `networkctl` reports success having re-applied cloud-init's
file, and the node comes up with no mesh address.

Nothing renames the interface. Every CI image boots with `net.ifnames=0
biosdevname=0` (`build.sh` in shakenfist/images), so the mesh NIC is
already `eth1` -- which is what `networkctl reconfigure` is given, and
what `tools/ci-make-inventory.py` hands the deploy as `node_mesh_nic`. A
`.network` file could not rename it anyway; that needs a `.link` file and
a udev re-trigger, which is no use on a link that already exists.

### Proving it worked

One ungated task after the arms retries `ip -o addr show eth1` until the
mesh address appears. It is the only thing that proves *any* arm did what
it claimed, and there are three ways to need it: a file that lost the
lexical race, a link that is not called `eth1`, and `networkctl
reconfigure`, which returns when the request is queued rather than when
the address is configured. All three otherwise end as a healthy-looking
play and a deploy that cannot reach MariaDB.

The netplan and systemd-networkd templates configure the same interface
and are kept in step by hand; `tests/test_mesh_interface.py` checks they
have not drifted on the MTU, on the variables they interpolate, or on the
rule that neither may set a default route. The block is also triplicated
across the three slim topologies, so the tests compare the copies and
fail if a fix reached only some of them. Moving it into an included task
file would remove the duplication outright and is the better answer; it
has not been done here.

This used to be a version test -- "Debian 12 or newer, therefore netplan"
-- and that is worth knowing about because of how it failed. The trixie CI
image ships systemd-networkd and no netplan, on purpose: trixie dropped
ifupdown from the default install, so cloud-init uses the networkd
renderer, and `elements/debian-13-extras/finalise.d/81-networkd` in
shakenfist/images enables it. When the CI under-cloud default moved to
Debian 13, the version test still said netplan, and every multi-node lane
failed with `Destination directory /etc/netplan does not exist`.

An inference about an image drawn from the release it is built on cannot
stay true, because the images change after the test is written. If you add
an image that configures its network some third way, add an arm here: the
tests read the style literals back out of the `mesh_style` expression and
fail if any of them has no task gated on it.

## The deployment VIP

The kerbside playbooks reserve `vip_address` (default `10.0.2.3`, overridable
through `setup-kerbside-environment`'s input of the same name) on the test
network immediately after creating it, before any instance or interface is
allocated.

The reason is that Shaken Fist allocates from a network's block at random and
only knows about addresses it allocated itself. The VIP is not one of those:
it is written into the deployment's own configuration --
`kolla_internal_vip_address` in kerbside-patches' `etc/globals-*.yml` -- and
brought up inside a guest by keepalived. Until it is reserved it is simply a
free address, and the next thing allocated on that network can be given it.
That is not hypothetical: in kerbside-patches CI run 35202102331 the runner's
own interface on the test network was handed `10.0.2.3`, kolla-ansible's
prechecks pinged the VIP, the runner answered, and the deploy refused to
start. Sibling jobs in the same run drew `.29`, `.98`, `.128` and `.223` and
passed, which is what a one-in-253 collision looks like.

`tasks/reserve-deployment-vip.yml` tolerates three failures rather than
stopping the run, because a merge here reaches the whole fleet at once and a
hard failure would break every consumer until the server, the client and the
runner images have all rolled out. An `sf-client` which does not know the verb
-- or is not installed at all -- is detected by a `--help` probe before the
reservation is attempted, because neither "No such command 'reserve-address'"
(rc 2) nor "command not found" (rc 127) can be told apart from a real refusal
after the fact. A cluster which does not advertise the `reserve-addresses`
capability makes the client raise `IncapableException`, whose text says the
server "does not support" the request. Both of those warn and continue. An
address already reserved is a re-run against a network which still exists, and
is a no-op. Anything else -- an unauthenticated client, a malformed address, a
server error -- is a real failure and stops the run.

The reservation is therefore only as good as what is deployed underneath it.
It needs the `reserve-addresses` capability on the cluster (shakenfist#4247)
and a runner image carrying an `sf-client` with the `network reserve-address`
verb (client-python#400, merged). Until both are in place every kerbside run
prints the warning above and the VIP stays allocatable, so a green lane does
not by itself mean the collision has been closed out.

The VIP is validated against the test network's `10.0.2.0/24` block before the
reservation is attempted, so an override which is empty or outside the block
fails with a message naming the problem rather than a 400 from the API.

Change the VIP in only one place and it will collide again: the value here and
`kolla_internal_vip_address` in the globals file being deployed are the same
address, described twice. `tests/test_vip_reservation.py` holds the copies on
this side of that line together -- the three playbooks, the action's input
default, the netblock they are reserved on and the guard above -- and checks
that every kerbside playbook reserves before it allocates. The copy in
kerbside-patches is beyond its reach.

## Kolla node prerequisites

The kerbside playbooks add a second short play after the readiness gate,
importing `ansible/tasks/install-kolla-prerequisites.yml`:

```yaml
- name: Install kolla-ansible's node prerequisites
  hosts: allsf
  gather_facts: false
  tasks:
    - import_tasks: tasks/install-kolla-prerequisites.yml
```

It installs `python3-apt` on the Debian hosts. kolla-ansible's baremetal
role begins by gathering package facts, and ansible's `package_facts`
module needs the apt python bindings to select its apt backend. Without
them it does not fall back -- it reports that it could not detect a
package manager at all -- and the deploy dies there, ahead of every
install the role would have done, so the role cannot bootstrap its way
out of it. Rocky hosts take the rpm backend and need nothing.

The `debian:12` base image carried `python3-apt`, so this never had to be
asked for. `debian:13` does not. That difference was invisible on the
all-in-one topologies, where the kolla host is also the deploy host and
kerbside-patches' `_build/install-build-dependencies.sh` pulls the
package in -- `setup-kerbside-environment` runs that script over SSH on
the deploy host and on no other node. Multinode has no such coincidence,
and every node except the deploy host failed on the first run after the
base image moved.

The tasks use `apt-get` rather than the `apt` module on purpose. That
module needs `python3-apt` as well, and although it tries to install it
for itself when it is missing, this is the one host state where that
recovery path would be carrying the deploy rather than tidying up after
it.

Which package manager a host has is answered with `raw` rather than by
gathering the `pkg_mgr` fact, for the same reason the readiness gate runs
no module on the target: `setup` is a module, and on the Rocky 8 guest it
dies in Ansible's wrapper. This play runs on `allsf`, so it meets that
guest one play after the gate does. Only the question has to avoid
modules -- the hosts that go on to install anything here are Debian.

Order matters as much as it does for the readiness gate, and for a
related reason: cloud-init holds the apt lock while it runs, so this play
must come after the gate rather than before it.

## Proxmox node

`ansible/proxmox-single-node.yml` brings up a single-node Proxmox VE
hypervisor the same way the topology playbooks bring up a Shaken Fist
under-cloud: as an instance in the runner's own namespace, with the
runner joining its network directly (the same add-interface block the
CI section of `kerbside-single-node.yml` uses). It is wrapped by the
`deploy-proxmox-on-shakenfist` composite action; see
[actions.md](actions.md#deploy-proxmox-on-shakenfist) for its inputs
and outputs.

**Installed onto Debian, not from the ISO.** Proxmox has had an
answer-file driven unattended installer since PVE 8.2
(`proxmox-auto-install-assistant`, with `answer.toml` fetched from the
ISO, a labelled partition or HTTP), and Shaken Fist can boot an ISO as
a `type=cdrom` disk, so that route is open. It is still the wrong one
here: it means building an ISO per deployment, booting it blind, and
hoping a first-boot hook planted a key. Layering PVE onto a stock
Debian image with apt keeps cloud-init, the injected SSH key and the
Shaken Fist agent alive the whole way through, so the deploy stays an
ordinary Ansible run against an ordinary host -- the same reason
kerbside's oVirt lane layers ovirt-engine onto a Rocky image rather
than installing oVirt Node.

The node is one instance, `pve1-<identifier>`, of 4 vCPU, 8 GB of RAM
and 100 GB of disk, on a Shaken Fist network called `proxmox`
(`10.0.2.0/24`), at `10.0.2.2` plus a floating address. The host and
the PVE node are both `pve1`; the API listens on 8006 and `spiceproxy`
on 3128. The second, blank disk becomes an LVM-thin pool called
`local-lvm`, which is what the ISO installer would have built and what
makes VM storage on the node behave like a real one's. The smoke
guest's NIC is on `vmbr0`, `10.10.0.1/24`, the portless bridge
described below. In CI the runner joins `proxmox` as a second
interface and reaches the node on its internal address, which is the
`node_address` the facts file carries; a caller off the fabric sets
`running_in_ci=false` and reaches the node on its floating address,
which the facts file does not carry. The runner's own size is separate
from the node's; [actions.md](actions.md#deploy-proxmox-on-shakenfist)
gives its minimum.

**Which Proxmox.** A PVE release is built on one Debian release and
the two are not interchangeable: a trixie suite against a bookworm
base, or the reverse, resolves into a broken dependency set rather
than failing cleanly. So the base image decides everything that
follows from it, through `proxmox_release_by_image` in
`vars/proxmox.yml`:

| `proxmox_base_image` | Suite | PVE major | Archive keyring |
|---|---|---|---|
| `debian:13` (default) | trixie | 9 | `proxmox-archive-keyring-trixie.gpg`, pinned by its published sha256 |
| `debian:12` | bookworm | 8 | `proxmox-release-bookworm.gpg`, pinned by its published sha512 |

Three things about that table are worth knowing before adding a row.

The keyring names and digest algorithms are not a pattern: Proxmox
renamed the file between these releases and publishes a different
algorithm for each on its own wiki page. Both digests are recorded as
published rather than recomputed locally, so what is pinned is what
the publisher said, and `get_url` verifies it on download -- a mirror
serving something else fails there rather than at signature-check
time. The bookworm wiki page also writes its keyring into
`/etc/apt/trusted.gpg.d/` with a one-line `.list` entry; this play
keeps the deb822 form and the `/usr/share/keyrings` path for both,
which bookworm's apt supports, so there is one code path.

What the base image decides does not stop at that table. The
**enterprise repository definition's format follows the PVE major**:
`pve-manager` 9 ships `/etc/apt/sources.list.d/pve-enterprise.sources`
in deb822, and `pve-manager` 8 ships `pve-enterprise.list` holding one
`deb` line. Without a subscription both return 401, and apt treats
that as a failure of the whole `apt update` rather than of that one
repository, so `tasks/proxmox/disable-enterprise-repos.yml` turns off
whichever it finds -- `Enabled: false` for deb822, a comment for the
one-line form, which has no such field. Handling only deb822 is how
this nearly shipped: on bookworm it matched nothing, skipped silently,
and left every later apt run on the node broken while the deploy went
green. The task ends with an `apt update` for that reason, since
nothing else in the play runs one after `proxmox-ve` is installed.

The PVE major in that table is asserted, not decorative.
`install.yml` compares it against what `pvesh get /version` reports at
the end. Without that, a matrix entry whose suite had moved -- or one
added with the major copied from its neighbour -- would deploy the
release that was already covered and go green, which is the whole
value of having two entries gone.

`proxmox_base_image` cannot be a play var. The image is chosen in the
first play, against localhost, and the table is read in the third,
against the node, and a play var does not cross that boundary -- so a
default set in play 1 leaves play 3 with the variable undefined, which
is how `vars/proxmox.yml` came to claim the value had to arrive as an
extra-var. It does not: the default lives in `vars/proxmox.yml`, which
both plays load, and so is one definition both can see.
`tools/proxmox-deploy.sh` passes the action's `base_image` input as an
extra-var, which outranks it, so the deploy path still chooses the
image and a direct `ansible-playbook` run gets the default.

Play 1 loading that file is also what makes the action's "refused
before anything is booked" true of the table and not only of the
script's shape check: the membership assert runs alongside the
node-address assert, before the network and the instance, rather than
ten minutes later in play 3. `install.yml` keeps its own copy of the
assert, because that file is included by name and the guard belongs to
it as well as to this playbook.

Both copies of that assert default the derived values in their
`success_msg`, and the defaults are load bearing. `assert` finalizes
every argument before it evaluates a condition, so the failing path
templates `success_msg` too -- and a `success_msg` naming the suite or
the PVE major indexes the release table on exactly the image that is
not in it. Undefended, the task dies with `object of type 'dict' has
no attribute 'debian:11'` and the `fail_msg` listing the supported
images never prints, which is the error the assert was added to
replace. The same applies to any other message templated from a
table-derived variable, and
`test_the_refusal_message_survives_the_image_it_describes` holds it.

**The guest bridge has no ports.** `vmbr0`, the bridge the smoke
guest's NIC attaches to, is not bridged over the node's management
NIC, and the node is not given a second Shaken Fist NIC to bridge
instead. Enslaving the management NIC to the bridge would tear down
the address Ansible is connected over mid-play; giving the node a
second NIC and bridging that keeps the connection alive, but Shaken
Fist filters the fabric by the addresses it handed out, so a nested
guest with its own MAC and address is dropped on the floor either way.
A portless bridge -- the setup Proxmox itself documents for a host
with a single routable address -- avoids both failure modes. NAT and
DHCP for the guest network are put behind toggles that default off,
because nothing on a console path needs the guest to have an address
or egress of its own.

**Guest DNS is checked when it is switched on.** `proxmox_enable_dhcp`
installs a dnsmasq bound to the guest bridge, and that gives the
guests a resolver whose chain is

    guest -> dnsmasq on the bridge -> 127.0.0.53 -> systemd-resolved's
    per-link upstreams

`resolver-check.yml` covers the last hop, on the node, before the
install and again after the kernel reboot. The two in the middle went
unchecked ([#236](https://github.com/shakenfist/actions/issues/236)),
and both fail quietly:

- **dnsmasq with no forwarders at all.** Debian starts it expecting
  its resolvconf hook to write `/run/dnsmasq/resolv.conf`; the hook
  fails on this image, the file is never created, and dnsmasq has
  nothing to forward to. DHCP is purely local and keeps working, so
  the guest gets an address, a route and working NAT, and every name
  lookup comes back `REFUSED`. From the node the deployment looks
  entirely healthy.
- **The libvirt black hole one hop further out.** If
  `192.168.122.1` is in resolved's list, dnsmasq forwards to it and
  the guest inherits the ~5 second timeout per cache miss, where it
  reads as a slow guest rather than as the substrate defect
  shakenfist/shakenfist#3300 is.

`tasks/proxmox/guest-resolver-check.yml` refuses both, plus a resolver
advertised to the guests that is not the bridge at all. It runs on the
node and never touches the guest: the resolver under test is dnsmasq
bound to the guest bridge, so a query from the node to that address
goes through exactly the instance a guest would use, while logging into
cirros would additionally test the guest's DHCP client, which is not
what is in doubt.

**It takes two names, and the second one is the one that proves
anything.** The first is the node's own FQDN, which is the name that
matters to a console client: one inside a guest is handed exactly that
name in its ticket's `proxy` URL. But dnsmasq reads `/etc/hosts`
unless told not to, and `install.yml` writes the node's FQDN there
pointing at the management address -- so that query is answered
locally, with precisely the expected address, by a dnsmasq with *no
forwarders at all*. A check of that name alone passes the first of the
two states above. The second name is the node's own Shaken Fist
instance name, which is not the PVE node name: the fabric's
per-network dnsmasq serves it (the network is created `dns: true`) and
`install.yml` removes the image's `127.0.1.1` line for it on the way
past, so only a forwarder can answer it. No internet egress either
way, which matters with NAT off and keeps the lane off somebody else's
outage.

The forwarders are read as well as queried, because DNS caching is
what makes #3300 intermittent and a check that only timed one query
would pass on the second run of the day. The read covers the whole
chain rather than dnsmasq's own files: `network.yml` writes
`no-resolv` and `server=127.0.0.53` by design, so dnsmasq's `server=`
lines can never hold the black hole, while the failure the check is
named for sits in `resolvectl dns` -- which is where dnsmasq's one
forwarder sends everything.

It needs `dig`, so `bind9-dnsutils` is installed inside the same gate;
a default deployment does not pay for it. In CI the check is reached by
the bookworm entry of `proxmox-substrate.yml`, which sets
`enable_guest_dhcp: "true"` for that purpose; see *Path-filtered lane
-- `proxmox-substrate.yml`* in [ci.md](ci.md) for why it rides there
rather than on a third matrix entry.

**Three names for the node must agree, and the play asserts it.** A
SPICE console ticket carries a `proxy` URL naming the node by FQDN and
a `host-subject` the client pins the certificate's CN against, and PVE
builds those two from different inputs: the certificate's CN comes
from the node's FQDN at install time, and the ticket's `proxy` host
from `hostname -f` at mint time. If those two -- and the domain the
fabric actually handed the node -- ever disagree, a console client is
handed a proxy address that resolves nowhere, or a certificate that
does not match the name it dialled, and that failure would otherwise
first surface much later as an opaque TLS or DNS error in whatever
client is under test, rather than as a substrate defect. So the play
asserts, right after install, that `hostname -f`, the node
certificate's CN and a freshly minted ticket's `proxy` host and
`host-subject` CN all name the same FQDN, and prints all four either
way. The domain half of that FQDN is taken from the fabric's own
resolver search list; there is deliberately no invented fallback
domain, because an invented one is exactly the kind of mismatch this
assertion exists to catch.

**The node's resolvers are checked, not edited.** Shaken Fist has been
seen handing guests the hypervisor's libvirt resolver, `192.168.122.1`,
where every lookup waits out a ~5s timeout
([shakenfist/shakenfist#3300](https://github.com/shakenfist/shakenfist/issues/3300)).
On the `debian:13` image `/etc/resolv.conf` is systemd-resolved's stub
(`127.0.0.53`), rewritten every boot, so the upstream servers live in
resolved's per-link lists and an edit to the file can neither find the
bad entry nor outlive the kernel reboot. The play instead reads what
resolved actually uses, before the install and again after that
reboot, and fails naming #3300 if the black hole is there.
`tasks/proxmox/resolver-check.yml` describes the durable fix, should it
ever be needed.

On that image systemd-resolved comes from shakenfist/images'
`debian-12-extras` and `debian-13-extras`. Its per-link lists are fed
by the networkd file cloud-init renders from `network_data.json` and by
DHCP, and on a `dns: true` network Shaken Fist names only the network's
router in both, which is where the durable fix has to reach.

**The console account holds two privileges, and they are the proven
two.** Whatever brokers the node's consoles gets a dedicated
`kerbside@pve` user and a privilege-separated API token, never
`root@pam`, so the credential can be revoked on its own. The token is
granted a role created for the purpose, holding exactly `VM.Audit` and
`VM.Console`, on `/vms` and nowhere else; both the token and its user
hold it, because a privilege-separated token is capped by its own ACL
*and* its user's, and a token with no ACL of its own has no permissions
at all -- the first surprise PVE tokens hand out. Kerbside's Proxmox
source proved that pair carries the whole console path, the scrape that
finds a console and the mint that issues its ticket, and that each of
the two is necessary; the equivalent commands for a real cluster are in
kerbside's `docs/console-sources.md` under "Proxmox VE account". There
is a role of our own because no stock role is that small: this used to
grant `PVEVMUser` on `/vms`, which also carries `VM.PowerMgmt`,
`VM.Config.*`, `VM.Snapshot` and `VM.Backup`, paired with `PVEAuditor`
on `/`, which reads the whole cluster rather than its VMs
([#216](https://github.com/shakenfist/actions/issues/216)).

**What this lane proves about the pair, and what it does not.** The
substrate lane exercises both halves against a real node, in the order
a broker uses them. `proxmox-self-check.sh` first reads the smoke guest
with `proxmox-audit-probe.sh` -- `GET
/nodes/<node>/qemu/<vmid>/status/current`, which PVE gates on
`VM.Audit` -- and then mints a console ticket, which needs
`VM.Console`; the lane's own step mints a second time. So a missing
grant, a missing token ACL or a wrong path fails the lane with PVE's
`403 Permission check failed`, whichever half of the pair it is, and
the audit read says in as many words that the token is missing
`VM.Audit` on `/vms`.

That read exists because the mint used to be the only
token-authenticated call here, which made this lane blind to
`VM.Audit`: dropping it from the role would have left the lane green
and broken the consumer's scrape instead, in another repository, as a
403 on a call this one never made
([#239](https://github.com/shakenfist/actions/issues/239)). Kerbside's
own Proxmox lane still proves the sharper claim, that each half is
necessary and neither suffices: it checks a token holding only
`VM.Audit` against `spiceproxy` and one holding only `VM.Console`
against a VM's `config`, and gets 403 from each. What this lane cannot
see is a *widened* role, since every call in it passes with more
privilege than it needs -- which is why
`tests/test_proxmox_console_account.py` pins the pair by name rather
than leaving it to CI.

**The role is not called `KerbsideConsole`.** It is
`ShakenFistConsole`, and the difference is load-bearing rather than
cosmetic: kerbside's Proxmox lane deploys this action and then creates
the documented account on the same node by running the commands out of
its own documentation, where the role is `KerbsideConsole`. `pveum role
add` refuses a role that already exists, and that lane fails on the
first command it cannot run, so taking the documented name here would
break it. The lane already renames the documented *user* for the same
reason, since this action creates `kerbside@pve` before it runs. What
the documentation pins is the privilege pair and the path; the role name
is a local label.

**A node that is re-run converges on the narrower account.** The
playbook is convergent -- `sf_instance ... state: present` on an
instance named for the runner, with no teardown -- so a node an earlier
revision configured is re-run rather than rebuilt, and on CI it is also
discarded with the runner's namespace. Three things therefore happen on
a re-run rather than only on a fresh node: a role that exists with
different privileges is modified rather than left alone, every grant to
this user or this token that is not that role is revoked, and a token
that is not privilege separated is separated in place, with `pveum user
token modify`, rather than replaced -- PVE never reveals a secret twice,
and the runner may be holding the only copy. Without all three,
narrowing the privilege list here would narrow nothing on such a node.
`tests/test_proxmox_console_account.py` pins the privilege set, the
grants and the three decisions above, rendering their Jinja for real,
since the lane can only tell that the credential works, not that it is
no wider than it needs to be.

**What was deliberately not ported.** This playbook is adapted from a
role that was validated once against a real node in a private
environment. What did not come across: a task that printed the node's
credentials for a human operator to read, a fixed non-secret root
password meaningful only on a private fabric, and a couple of
preflight checks that exist only because that private environment
borrows its readiness gate from somewhere else. None of them does
anything for a console broker, which never logs into the Proxmox web
UI and treats the API token as the only credential that matters --
and the first one, run in this repository's public CI logs, would
have published that credential.

## CI caching

The playbooks configure remote VMs to use local caches:

- **apt proxy**: Writes `/etc/apt/apt.conf.d/01proxy` pointing to
  `http://192.168.1.15:3128` (Squid).
- **pip mirror**: Writes `/etc/pip.conf` pointing to
  `https://devpi.home.stillhq.com/root/pypi/+simple/` (devpi).
- **collection deploy**: `deploy-collection.sh` (via the
  build-smoke-cluster action) exports `http_proxy`, `https_proxy` and
  `PIP_INDEX_URL` for package operations during deployment.

Plays targeting remote hosts also set `environment:` directives to
pass proxy settings to Ansible modules (apt, get_url, etc.).

### The dependencies disk

`ci-dependencies.yml` builds a third cache, and unlike the proxy and the
mirror it is a disk rather than a service. The playbook creates a
builder instance with a 50GB second disk, fills it with the cloud images
CI boots -- cirros, the Ubuntu, Debian, CentOS Stream, Fedora and Rocky
minimal images, and the GitHub Actions runner tarball -- and adds,
when that label already exists, the `debian-gnome-13` snapshot. The
disk is then snapshotted and published as the `dependencies` label,
which every topology attaches as its second disk and mounts at
`/srv/ci`. The `get_url` loop in that playbook is therefore the
definition of what CI can boot without going to the network;
`debian:13` and `rocky:10` sit in it alongside the earlier releases,
and the images alone came to roughly 10.2GiB when last measured in
October 2026, by summing the `Content-Length` of each URL in the loop.
Most of them are rebuilt upstream nightly, so treat that as an order of
magnitude rather than a budget: what actually guards the disk is the
free space check described under
[Verifying what an image provides](#verifying-what-an-image-provides).

That snapshot lands on the disk at
`/srv/ci/cached/debian-gnome-agents`, and that name deliberately does
not say which Debian release it holds. The name is not private to this
repository: `shakenfist/kerbside` copies the file off the disk by
hardcoded path in its functional tests, so it is a cross-repository
interface. It also has no transition window, because the disk is
reformatted from scratch on every build -- the old name is gone the
moment the `dependencies` label is next republished, and a consumer
still asking for it fails on a branch nobody touched. Encoding the
release in that name therefore made every desktop bump a fleet change.
`gnome_release` in `ci-dependencies.yml` now governs only the label the
playbook looks up and the scratch filename on the runner; the published
name is stable, so bumping the desktop image no longer needs a commit
in every consuming repository.

**It does still change what those consumers boot,** and the stable name
makes that change quieter rather than smaller. The file at the stable
path is whichever release `gnome_release` currently names, so a
consumer gets the new desktop on the next `dependencies` rebuild with
no diff anywhere for anybody to review. A release bump is no longer a
packaging fleet change and is still a behavioural one: whatever boots
that snapshot has to be known to work on the new release *before*
`gnome_release` moves, which is why the required order below ends with
the consumers rather than starting with them.

**Rolling out a desktop release bump has a required order**, because a
missing gnome label is skipped here rather than being fatal: a
`dependencies` rebuild that runs too early publishes a disk with no
gnome snapshot at all, and the disk's own verification cannot catch
it -- a missing cache entry passes on purpose. The order
is `shakenfist/images` publishes the base image, then
`ci-image-desktop.yml` publishes the `ci-images/debian-gnome-<release>`
label, then the conductor rebuilds `dependencies`, and only then do
consumers see the new contents. `GNOME_LABEL` in private-ci's conductor
names the same label a third time and has to move with `gnome_release`;
the conductor's gnome-less marker uses it to decide when a cluster
rebuilds its cache disk, so a constant naming a label this playbook
does not snapshot leaves the disk stale without anything reporting it.

The disk also holds a cache of GitHub action source archives, the
tarballs a runner would otherwise fetch from codeload on every job. They
live at `/srv/ci/cached/action-archive-cache/<owner>_<repo>/<sha>.tar.gz`.
The list comes from the conductor, which passes its manifest as the
`action_archives` extra var; the playbook writes it to
`/tmp/action-archives.json` on the builder and runs
`ansible/files/cache-action-archives.py` over it, which downloads each
archive and checks it is a gzipped tarball of that commit with a single
top-level directory ending in `-<sha>`. A failure here only warns: a
missing archive costs a job one codeload request, which is what every
job pays today, while a failed nightly rebuild would cost every image
its freshness. The archives sit in a subdirectory because the size floor
below does not recurse and `actions/checkout`'s archive is about 465
KiB, under its 1 MB floor. The conductor's single-use (ephemeral) sfcbr
runners have `ACTIONS_RUNNER_ACTION_ARCHIVE_CACHE` set to the directory
by private-ci's userdata, so they copy an archive from here instead of
downloading it, and download as before on a miss. File ownership is not
what protects the archives: what stops one runner's job tampering with
another's cache is that each runner gets its own copy of the disk and is
discarded after one job, and a cache on a long-lived disk that jobs can
write to would need a different design. See the
[action archive cache documentation](https://github.com/shakenfist/private-ci/blob/master/docs/action-archive-cache.md).
The static runners set the same variable to their own
`/var/cache/action-archives`, filled by a separate fetcher.

Three things about that disk are load bearing and easy to undo by
accident.

The first is that the filesystem's feature set is written out in full --
`mkfs.ext4 -O none,<fifteen features>` rather than a bare `mkfs.ext4`.
One distribution builds this disk and a great many mount it, the oldest
of them on kernel 5.4, so its on-disk format wants to be a decision the
playbook makes rather than a side effect of whichever builder image it
ran on. It was the latter until recently: moving the builder from Debian
11 to Debian 13 changed the format on its own, because e2fsprogs 1.47
enables `orphan_file` by default. The `none,` prefix is the part doing
the work, and the part most likely to be dropped as redundant -- `-O`
adds to and subtracts from the `mke2fs.conf` set rather than replacing
it, so an explicit list without `none` still inherits whatever a future
e2fsprogs decides to turn on. The trade is that a desirable future
default never reaches this disk either, and a renamed or retired
feature fails the build outright. Both are preferable to the format
drifting quietly under a disk the whole fleet mounts.

The span of kernels is set by the oldest boot labels still in use:
`ubuntu2004-ci-template.qcow2` on 5.4, and the debian-11 and rocky-9
labels on 5.10 and 5.14. The `orphan_file` change would not in fact
have broken any of them. It is a COMPAT feature, so a kernel that does
not implement it ignores it and still mounts read-write, and the
`RO_COMPAT_ORPHAN_PRESENT` bit that would hold such a kernel back is set
only while the orphan file holds entries and is cleared by the clean
unmount the playbook does before snapshotting. The objection was not
that it was dangerous but that nobody chose it. The pinned list is
exactly what e2fsprogs 1.47.2 produces, and it keeps
`metadata_csum_seed`, which trixie enables and bullseye did not. That
one is INCOMPAT -- a kernel that does not know it refuses the mount
outright -- but it has been in Linux since 4.4 and every consumer is far
past that, so it is kept on purpose rather than dropped out of caution.

The second is that the downloads are `get_url`, run by ansible-core
2.19.0 or later, and the playbook's first task asserts that version.
From 2.19.0 `get_url` compares what it received with the
`Content-Length` of the same response and fails the task on a short
read, which is the only thing that catches a transfer dropping part way
through a large image on a disk with plenty of room. Before 2.19.0 the
same truncated download reports `changed`, and the short file is
published to every runner. Two changes would lose this without anything
failing, which is why `tests/test_ci_dependencies_downloads.py` guards
both. The first is moving the loop to the `uri` module, which also
takes a `dest` but saves a truncated body and reports success. The
second is running the playbook under an older ansible. The conductor
installs an unpinned `ansible`, and on a Python older than 3.11 pip
settles on ansible-core 2.17 without comment. The check compares
against the download's own response rather than a separate `HEAD`, so
an image rebuilt upstream mid-build cannot fail a good download, and it
needs no per-image checksums against images that are rebuilt nightly
(issue #82).

The `uri` difference is measured, not assumed: against a server
advertising 1000000 bytes and closing after 500000, `get_url` fails with
"Incomplete read" and `uri` writes the half file and reports "OK
(1000000 bytes)".

The third is the pair of assertions that run on the builder
immediately before the unmount, which are covered with the other image
verification below.

### The instar-testdata disk

`ci-instar-testdata.yml` builds a separate cache disk for the instar
project's functional tests. It holds a depth-1 clone of the private
`instar-testdata` repository with its git-lfs content materialised
twice, in the working tree and in `.git/lfs/objects`, so that a runner's
own `git lfs pull` only fetches objects added since the build. The
images under `downloaded/` are resparsified at build time by instar's
own `tools/ci/resparsify-testdata.sh`, fetched from instar's `develop`
branch on each build, so the disk is rewritten exactly as instar's jobs
would rewrite it; `custom/` is left alone because tests assert about
those files. A failed fetch, or a script that finds no images, fails
the build. The git index is then refreshed and checked clean: the
resparsify gives every image a new inode and timestamps, and an index
still holding the old ones makes each runner's first `git reset`
rewrite all of them. That saving lasts only while the runner's `debian`
user has the same uid and gid as the builder's and nothing on the
runner changes the images' ctime, since git compares both; breaking
either brings the rewrite back silently, as a slow prepare step. The
tree is owned by the `debian` user, created that way by running the
clone as `debian` rather than by a recursive chown afterwards.

Before the index was refreshed, every runner's first `git reset`
rewrote every image, about 4.7 GiB, before the job had fetched
anything, which made instar's prepare step slower with this disk than
with a fresh clone.

The conductor's image builder builds it nightly and publishes it as
the `ci-images/instar-testdata` label. A hand run publishes to
`ci-images/instar-testdata-scratch` unless `label` is passed as an
extra var. The `gitlab_testdata_token` extra var is required: without
it this disk would be empty, so the build fails before it creates an
instance. It is the only CI disk that holds testdata.

Runners whose job asks for the `instar` label attach the disk as a
third disk and mount it by filesystem label (`LABEL=instar-testdata`)
at `/srv/ci/cached/instar-testdata`. It is writable, as a per-runner
copy-on-write overlay that is discarded with the runner, because
instar's `prepare-testdata.sh` updates the clone in place. The
filesystem is made with exactly the feature list the dependencies disk
uses, and `tests/test_ci_instar_testdata.py` compares the two.

The disk is attached to runners that run pull request code as root,
so the build never writes the GitLab token to it. Removing a
credential from a file is not enough: ext4 frees the old blocks
without zeroing them, so a token that was ever in `.git/config` stays
in the published image for anyone who reads the raw device, even
after every file has been cleaned. The remote URL is therefore clean
from the start, and git and git-lfs authenticate through git's `store`
credential helper, named with `git -c` on the clone and the LFS pull
and reading a file on tmpfs (`/dev/shm`), in the builder's memory
rather than on any disk. The token reaches that file on a task's stdin:
it is on no command line, in no environment prefix and in no `-vvv`
output, and because the play enables ansible pipelining, the module
carrying it is never written to the builder's disk either. The file
is removed before anything fetched from outside this repository runs,
and also when the clone or the LFS pull fails, so a failed build does
not leave the token on a builder that is still running. That cleanup
does not run if the builder becomes unreachable or the playbook is
killed part way through; the token then stays in the builder's memory
until the conductor deletes the instance at the start of the next
build.

The build then checks, and fails rather than publishing, if `oauth2`
or the token appears in a file under `.git/` outside the object
stores, or if the token appears anywhere on the raw `vdc` device,
free space included, either as it is or as it was percent-encoded for
the credential URL. Both of those carry the token, so both run
before the resparsify script is fetched; no task after the fetch
carries it in any form. After the unmount, a last search reads the raw
device as it will be snapshotted for the credential URL form,
`oauth2:<anything>@gitlab.home.stillhq.com`, which needs no secret.
It looks for that rather than for `oauth2` alone because the test
images include whole operating system images, where an OAuth library
can put the string in directory and file names. If it finds one, the
build mounts the disk read-only and names the files that hold it, or
says that none do, which means the credential is in free space; only
the file names reach the log. The first time it fired, the match was
eight fuzz seeds in the instar-testdata repository itself, copies of a
`.git/config` with a push token in its remote URL
([shakenfist/shakenfist#4714](https://github.com/shakenfist/shakenfist/issues/4714)).

Every task that carries the token has `no_log: true`, which keeps its
arguments out of the build log and also out of the builder's journal,
on its boot disk; the clone and the pull do not carry it, so their
failures reach the log.

What remains exposed: on the builder, debian and root can read the
token while it is staged, and it survives in freed memory after it is
removed, which a root process could in principle scrape. The
resparsify script runs as `debian`, who has passwordless sudo, after
that point.

That script is fetched from instar's `develop` branch by name on every
build, not pinned to a commit and checksum. This is an accepted
exception to pinning what a build runs: pinning would let the script
this build runs drift from the one instar's own jobs run, which is the
thing fetching it exists to prevent, and a pin nobody remembers to bump
fails silently in exactly that way. The cost is that whoever can push
to instar's `develop` runs code as root on the builder and can change
what is published on this disk, and so what every instar job finds
there, but it finds no token on the disk to read. How the
conductor builds, orders and verifies cache disks is in
[docs/cache-disks.md](https://github.com/shakenfist/private-ci/blob/master/docs/cache-disks.md),
and the design of this disk is in
[PLAN-instar-testdata-disk.md](https://github.com/shakenfist/private-ci/blob/master/docs/plans/PLAN-instar-testdata-disk.md),
both in the private-ci repository, which is not public.

## Package resolution policy

The bulk `"*"` updates in `ci-image.yml` run with `nobest: true` and a
retry loop. A Red Hat derived mirror which is mid-sync can offer a best
candidate whose dependencies have not landed yet, which the default
best-candidate resolution reports as an error and which would otherwise
fail an image build over upstream timing rather than anything under
test. `nobest` degrades that to the newest self-consistent package set,
and the retries cover the transport half of the same problem. Targeted
`dnf` installs are left strict, because a package the playbook names by
hand failing to resolve is a real failure. For the same reason the
package list installed straight after the bulk update asks for
`present` rather than `latest`: an upgrade there would resolve strictly
and undo the decision `nobest` had just made.

The trade this makes is worth knowing when a CI image looks wrong. Before
`nobest`, mirror skew failed the build and the `sfci-image` label kept
pointing at the last good snapshot; now the build succeeds and
publishes an image assembled from whatever the mirror could satisfy,
which every subsequent CI run uses until the next rebuild. Nothing in
the task output distinguishes the newest self-consistent set from the
newest set, and the retry loop hides the transport transient too, so a
package unexpectedly behind on a CI image is a symptom worth checking
against the dnf output of the build that produced it.

`nobest` requires ansible-core >= 2.11 on the controller. `ci-image.yml`
has no caller in this repository and is run by hand, so that is the
version the operator happens to have: a 2.10 controller pointed at a
Red Hat derived base image now fails with `Unsupported parameters for
(dnf) module: nobest` rather than with a mirror error. Debian targets
are unaffected, because the dnf tasks are skipped there entirely.

The same reasoning, and the same flag, appear in
`tools/ovirt-install-base.sh`, which kerbside's functional tests run on
an oVirt target node. The skew it meets there is Rocky 8 publishing a
`platform-python` and `python3-libs` pair to AppStream and BaseOS at
different times, with regional mirrors lagging the canonical one by
varying amounts. It does not use `--skip-broken`, which would drop a
package entirely rather than choose an older candidate for it. Its
strict install of the packages it names is knowingly exposed to the
same window -- `yum-utils` pulls `python3-dnf-plugins-core`,
`python3-dnf` and so `python3-libs`, one half of that pair -- because a
package the script names is one whose absence breaks a later step, so
an older candidate is no safer than stopping, and stopping at least
says which package could not be resolved.

## Image extras and the docker client

`ci-image.yml` takes an `extras` variable, a comma separated list of
feature tags; today the only tag is `docker`, and the private-ci
image builder passes it for the `debian-12-docker` and
`debian-13-docker` labels. Those are the images that back the
`*-docker` runner labels, which exist because static runners have no
docker daemon.

Installing the tag is not simply `docker.io`. Debian 13 split the
packaging: `docker.io` is now the daemon alone, and the `docker`
client binary moved to a separate `docker-cli` package which
`docker.io` only Recommends. The CI base images are built from cloud
images with recommends disabled, so naming `docker.io` on trixie
installs a daemon and no client. Bookworm and older ship the client
inside `docker.io` and have no `docker-cli` package at all, so the
name cannot simply be added everywhere either. The play therefore
asks apt whether `docker-cli` exists and installs it when it does,
rather than keying on a release number -- one playbook builds Debian,
Ubuntu and Rocky images, and Ubuntu has not made the split yet.

This failure mode is quiet, which is why the play ends with a `docker
version` check. An image missing its client builds, boots, snapshots
and publishes its label exactly like a healthy one; nothing notices
until a job on that label runs `docker` and gets `docker: command not
found`, by which time the failure is showing up in somebody's pull
request in another repository. The check moves the failure back to
the build that caused it.

## Verifying what an image provides

The `docker version` check above generalises, and every image build
playbook now ends the same way: assert that the artifact does the
thing it exists to do, and fail the build when it does not.

The reason is that the checks these playbooks already had are much
weaker than they look. Each one ends by booting the snapshot and
running a `dist-upgrade` or a `dnf update` on it, which establishes
that the image boots, can sudo and can manage packages. A docker
image with no docker client passes all three. So does a desktop image
with no desktop, and a cache disk whose downloads all returned a
proxy error page.

Where the checks run matters as much as what they assert. For the two
playbooks that build bootable images they run on the **test**
instance, the one booted from the snapshot, not on the builder. The
builder was booted from the base image and then modified in place, so
it can only answer for the machine the playbook built -- which is why
`debian-gnome:12` could be inspected on a builder for two years
without anybody noticing it was Debian 11. Only an instance booted
from the snapshot speaks for the artifact that will carry the label.

The two cache disk playbooks, `ci-dependencies.yml` and
`ci-instar-testdata.yml`, are the exception, and have to be. Their
artifact is a data disk rather than a bootable image, so there is no
test instance to boot; their checks run in the `allsf` play on the
builder, against the mounted filesystem, immediately before the
unmount and snapshot. That is a real limitation and not a preference:
it speaks for the filesystem as the builder saw it, not for the blob
that gets labelled. The instar-testdata disk's last credential search
narrows the gap: it runs after the unmount and reads the raw device,
which is what the snapshot copies.

| Playbook | What the image exists to provide | How it is exercised | Where |
|----------|----------------------------------|---------------------|-------|
| `ci-image.yml` | A toolchain that can run tests | `tox --version` | test instance |
| `ci-image.yml` | The libvirt python bindings every smoke cluster needs | `python3 -c "import libvirt"` | test instance |
| `ci-image.yml` | Runner logs that reach Loki | `systemctl is-enabled alloy`, when the builder installed it | test instance |
| `ci-image.yml` | A working docker, for the `docker` extra | `docker version`, on the builder and again from a cold boot | both |
| `ci-image-desktop.yml` | A graphical session a console can see | `systemctl get-default`, `systemctl is-active display-manager`, and an active graphical session on `seat0` | test instance |
| `ci-dependencies.yml` | Cache entries CI jobs can read | Each download matches its `Content-Length` | builder, as downloaded |
| `ci-dependencies.yml` | Cache entries CI jobs can read | No top level entry under a megabyte, and at least 2GB still free | builder, pre-unmount |
| `ci-instar-testdata.yml` | No GitLab credential on a disk PR code can read | `oauth2` or the token in `.git/` outside the object stores, and the token anywhere on the raw device | builder, before the resparsify script is fetched |
| `ci-instar-testdata.yml` | No GitLab credential on a disk PR code can read | The credential URL form anywhere on the raw device, then the files holding it if any | builder, post-unmount |
| `ci-instar-testdata.yml` | Test images, not LFS pointers | The first bytes of two canary files are not an LFS pointer, and `.git/lfs/objects` is not empty | builder, pre-unmount |
| `ci-instar-testdata.yml` | An index runners need not rewrite | `git update-index --refresh`, then `git diff-files --quiet` | builder, pre-unmount |
| `ci-instar-testdata.yml` | A clone git will work in, with room left | The tree is owned by `debian`, and at least 2GB still free | builder, pre-unmount |

Three of those are deliberately weaker than they first appear, and all
three are worth knowing before you tighten them:

* **Alloy is checked for being enabled, not for running.** Its unit
  does not exec Alloy until the hostname matches `sfcbr-*`, so that a
  host which is not a runner ships nothing rather than shipping
  mislabelled logs. The test instance is called `test`, so on a
  correctly built image the unit is sitting in that hostname poll:
  `systemctl is-active` would pass, but it would be reporting the
  poll, not Alloy.
* **libvirt is imported, not connected to.** `virsh version` or
  `libvirt.open()` would also prove the daemon is up, which is both a
  stronger claim and a riskier check: it races socket activation at
  boot, it cannot be exercised before merge, and a false failure here
  blocks every image the fleet builds. The import catches the
  packaging failure -- the one that actually differs between apt and
  dnf -- with no race at all.
* **The cache disk check is a size floor, not an inventory.** Every
  top level entry is a cloud image, a release tarball or a desktop
  snapshot, so anything under a megabyte is a failed download rather
  than a small file. A megabyte and not a kilobyte because a squid
  error page is two to four kilobytes, which a kilobyte floor would
  wave through. This is the failure `get_url`'s length check cannot
  see: an error page arrives complete, with a correct
  `Content-Length`, so the floor and the length check each catch what
  the other does not. The `find` is deliberately non-recursive because
  of `action-archive-cache/`, whose archives are legitimately under the
  floor; see the paragraph on the action archive cache above. It does
  not check that a given entry is *present*, because the list of what
  should be there lives in the `get_url` loop and would have to be kept
  in step by hand. The free space assertion
  beside it covers the failure the floor is blind to: a download cut
  off by ENOSPC part way through a several hundred megabyte image is
  still tens of megabytes on disk and passes the floor easily, so the
  disk is also required to finish with at least 2GB free. That number
  is set from the healthy end rather than the failure end -- a full
  disk reports almost nothing free, so the only interesting question is
  how much headroom the cached set can grow into before the check
  starts failing builds for no reason.

The desktop check is the one to copy if you add a playbook, and the
reason is in what it does *not* ask. It asks **seat0** -- the physical
console -- for its active session and requires that session to be
`x11` or `wayland`. The obvious alternatives, asking whether the
desktop user is logged in, are both satisfied by ansible's own SSH
connection. Measured on the published `debian-gnome:13` image booted
under KVM, with gdm3 running and then stopped:

| Check | gdm3 up | gdm3 stopped |
|---|---|---|
| `loginctl show-user <u> --property=State` | `active` | `active` |
| `loginctl show-user <u> --property=Display` | `9` | `9` |
| `loginctl show-seat seat0 --property=ActiveSession` | `c1` | *(empty)* |

`pam_systemd` registers a session for the SSH login, a session with no
seat is unconditionally active, and logind will nominate that session
as the user's `Display` when there is no graphical one. Either
user-scoped form passes on an image with no desktop at all.

Asking the seat also sidesteps autologin, which does not fire on these
images: the `gnome-desktop` element creates the desktop account with
no password, so it is locked, and gdm3 stops at the greeter. The
greeter is a graphical session on `seat0`, and it proves the stack
works -- which is the claim worth making here.

One trap is worth carrying away from that poll, because it is not what
the documentation implies. **`failed_when: false` on a task with
`until` also suppresses the failure when the retries run out.** It is
easy to assume the retry loop gets the last word; measured, the poll
went its full thirty rounds against a broken image, reported `ok`, and
let the play continue. Neither `loginctl` call here exits non-zero
when there is nothing to report, so there was never a return code to
suppress and the flag is simply absent. If you add a poll that does
need it, put a real assertion after the loop.

## When a check fails

The label is not updated. `sf-client label update` runs in a later
play, so an image that fails verification leaves the previous label
pointing at the last blob that passed; conductor sees the playbook
exit non-zero, files a build-failure issue and moves on. Yesterday's
image beats a broken one.

The builder instance, the test instance and the intermediate snapshot
are all left behind, because the cleanup lives in that same later
play. That is deliberate rather than overlooked: they are the only
thing left to inspect when a build fails, and conductor's
`cleanup_stale_builders()` and `cleanup_stale_snapshots()` run before
every build, so the capacity comes back at the next attempt rather
than being held indefinitely.

## Gathering logs

`ci-gather-logs-loki.yml` runs from the CI runner after the tests, in a
step marked `continue-on-error` so that log collection never gates a
merge. It runs clingwrap on the runner and on every inventory node and
unpacks the results into the bundle, one directory per node.

Its last play dumps the cluster's central Loki view into the bundle as
`loki/loki-shakenfist.json`. That play runs on the host named `primary`
-- every topology names its primary that -- because Loki is installed
only there and listens on its localhost. The dump is
`tools/ci_loki_dump.py`, shipped to the primary with ansible's `script`
module. It pages backward through the last six hours of
`{job="shakenfist"}` in steps of Loki's 5000 entry query limit, keeps at
most the newest 200000 entries, and writes them in the shape of a Loki
`query_range` response with a `dump` object alongside:

```
{"status": "success", "data": {"resultType": "streams", "result": [...]},
 "dump": {"entries": ..., "pages": ..., "truncated": false, ...}}
```

Streams with identical labels are merged, and each stream's values are
in ascending time order, so anything that reads a single `query_range`
response reads the dump. Paging backward is what lets it reach the end of
the run: Loki truncates a query at `max_entries_limit_per_query` without
saying so, and a single forward query returns the first 5000 lines of
the deploy and never reaches the tests. Backward, the lines nearest a
failure are collected first, and
`truncated: true` means the cap was reached and the oldest entries --
the start of the deploy -- are missing. A dump that fails for any reason
still writes the file, with `status` set to `error` (and the reason in
`dump.error`) or `empty` (Loki answered but held nothing), and fails the
gather step. A cluster that ran the suite has always logged something,
so `empty` is an apparatus failure, not a result. That is deliberate: until
[#16](https://github.com/shakenfist/actions/issues/16) the dump ran on the
runner, where nothing listens on port 3100, and every bundle carried a
zero byte file behind a green step, which reads exactly like a quiet
cluster. A failed "Gather logs" step -- the job itself stays green -- is
now the signal to look.

## CI runner log shipping

`ci-image.yml` can bake a Grafana Alloy log shipper into the image, via
`ansible/tasks/install-ci-log-shipper.yml` and the config in
`ansible/files/ci-runner-alloy.alloy`. It is gated on `ci_log_shipper`,
which **defaults to false**, so a local run of the playbook installs
nothing.

Conductor turns it on, and only for the images runners boot: it passes
`ci_log_shipper` derived from `provisioner.CI_IMAGES`, which is a subset
of its own `IMAGE_BUILDS`. The ubuntu and desktop labels exist for
nested CI clusters to consume rather than for runners to boot, and a
nested cluster shipping as `job="ci-runner"` would be noise on a stream
whose value is that every line in it came from a runner.

A runner image is not only booted by runners, though. The multi-node
smoke topologies build their under-cloud from `ci-images/debian-12` and
friends, and the image build boots its own test instance from the
result, so the unit also has to behave on a host that will never be
called `sfcbr-*`. The rule that follows is that **nothing in this unit
may make its start job slow**. `multi-user.target` is ordered after
every unit it wants, and on debian `cloud-final.service` is ordered
after `multi-user.target`, so a slow start job holds up cloud-init as
well as the target. The hostname poll therefore lives in `ExecStart`
ahead of an `exec`, not in `ExecStartPre`: when it was in
`ExecStartPre`, every non-runner debian host took twenty minutes to
finish cloud-init and the readiness gate hit its ten minute cap on all
of them ([#113](https://github.com/shakenfist/actions/issues/113)).

This exists because an ephemeral runner is deleted seconds after its job
ends -- private-ci's cloud-init runs `run.sh` in the foreground and then
`sleep 30; sf-client instance poweroff` -- so nothing it wrote survives.
Shipping is therefore continuous; there is no teardown hook to hang it
off. Capturing more when a runner actually fails is separate work,
shakenfist/private-ci#50.

The unit runs Alloy as root on purpose. It reads the system journal
and `/srv/ci/runner/_diag`, which belongs to the runner user and is
created after boot, so a dedicated account would need `systemd-journal`
membership and a group on a directory that does not exist yet. On a
single-job throwaway VM whose own bootstrap runs `chmod ugo+rw
/var/run/docker.sock`, where any job already has a one-line path to
root, a separate account buys nothing real.

The hostname wait is a retry loop, not a fail-fast gate. The poll gives
up after twenty minutes and `Restart=on-failure` brings it straight
back, so a host that never gets an `sfcbr-` name retries about every
twenty minutes for as long as it lives. That is deliberate both ways: a
slow boot on a loaded hypervisor still gets its logs, since the
readiness gate alone can take about twenty minutes on one host (see
*Instance readiness*), and a host that is not a runner never starts
Alloy, because no logs beat mislabelled ones. The `sfcbr-*` glob
matches rocky's `sfcbr-XXXXXXXX.local` on purpose: that is rocky's
settled name, not a step on the way to the short one, so a stricter
match would poll out and never ship on any rocky runner.

### What ships

| Source | Shipped | Why |
|---|---|---|
| `_diag/Runner_*.log` | yes | the listener log, which records the agent's own disconnects and retries |
| `_diag/Worker_*.log` | no | the job's output, which GitHub already keeps; 93% of `_diag` by volume |
| journal | yes | cloud-init, apt, resolved, kernel, docker |
| journal, `actions.runner.*` unit | no | job output again, at 60 MB/hour -- 90% of a runner's journal |

Dropping that one unit is what keeps this feed at roughly 150 MB/day
across the fleet instead of roughly 10 GB/day. If the
`mach33labs/33fl` ingest ratchet starts reporting `sfcbr/ci-runner` over
budget, suspect that the drop rule has stopped matching before
concluding that CI got busier.

### Reading it back

Logs land in the **`sfcbr`** Loki tenant as `job="ci-runner"`, with
`stream` set to `listener` or `journal` and `host` set to the Shaken
Fist instance name -- the short name, `sfcbr-XXXXXXXX`, never an FQDN.
The rocky images pick up a domain from the DHCP lease and report
`sfcbr-XXXXXXXX.local` from `hostname`, so the config strips everything
from the first dot on; see below.

Correlating a runner with the conductor's own view of it is a
**two-query job**, because conductor logs to the `home` tenant and Loki
cannot join across tenants. Join them on `host`, which is the instance
name at both ends:

```
# home tenant -- what the conductor saw from outside
{job="conductor"} |= "is offline but still holds job"

# sfcbr tenant -- what that runner saw from inside
{job="ci-runner", host="sfcbr-XXXXXXXX"}
```

### Pinning

`ci_alloy_version` and `ci_alloy_sha256` are a pair and must be bumped
together; the checksum is cross-checked against Grafana's published
`SHA256SUMS` for that tag. Alloy comes from the upstream release zip
rather than `apt.grafana.com` and `rpm.grafana.com` because one artifact
covers both package managers here, and because a repository key expiry
would fail the nightly image rebuild for every label at once.

That has happened on the managed fleet, which installs from those
repositories (`mach33labs/33fl` commit 68378cbe, "Stop an expired apt
key failing the fleet"), where it cost one deploy rather than every CI
image. The zip is not a new supply chain: it is Grafana's own build of
the same revision the fleet's deb carries. Checked on 2026-09-13, both
reported `v1.19.2 (revision: becfd48)` with identical build tags,
including `promtail_journal_enabled`, which `loki.source.journal` needs
and whose absence would fail silently.

Three things about the config resist casual editing, and all of them
fail silently rather than loudly:

- The `job` label is set through `relabel_rules`, not through `labels`.
  `loki.source.journal` overrides any `job` in `labels` with its own
  component ID.
- `loki.source.file` needs its `file_match` block to expand the glob.
  Without it the path is stat'd as a literal filename and nothing ships.
- `host` is `string.split(constants.hostname, ".")[0]`, not
  `constants.hostname`. Using the latter ships every rocky runner under
  an FQDN that no conductor log line will ever match, breaking the only
  join between the two tenants -- for rocky runners only, so a spot
  check on a debian runner looks perfectly healthy.

`alloy validate` returns zero for all three mistakes, and the build-time
validate task in the install file will not catch any of them. Prove
changes by running the built image and reading the labels back out of
Loki.

## Linting

Neither `yamllint` nor `ansible-lint` is enabled against this directory
yet. Both report large backlogs -- 191 and 732 findings respectively --
that are mostly stylistic, and the reasoning for leaving them off is in
[ci.md](ci.md).

What does run is `check-yaml`, in pre-commit. That is only a parse.
Some playbooks are run from here -- by `build-smoke-cluster`,
`setup-kerbside-environment`, `smoke-cluster.yml` and
`tools/proxmox-deploy.sh` -- but others, the image builds among them,
are run only by the conductor out of band, so without a check the first
execution of a change to one is a nightly image build on the CI
cluster.

The fuller check is `tools/ansible-syntax-check.sh`, which runs
`ansible-playbook --syntax-check` over every file in `ansible/` that
contains a play. It is not wired into pre-commit, and the reason is
worth recording: modern `ansible-core` resolves module names during a
syntax check, so passing needs both `ansible.posix` and the
`shakenfist.shakenfist` collection present. The latter is built from a
deploy mirror rather than installed from PyPI, so a pre-commit
environment cannot assemble it, and a hook depending on whatever the
runner happens to have installed would be a lint that reds the build
for reasons unrelated to the change. Run it by hand on a machine with
the collections:

```
tools/ansible-syntax-check.sh
```

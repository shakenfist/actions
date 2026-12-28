# CI for this repository

This repository ships the composite actions and reusable workflows the
rest of the Shaken Fist fleet runs its CI from. Until recently it had no
CI of its own: `export-repo-config.yml`, `pr-auto-review.yml` and
`smoke-cluster.yml` are all `workflow_call`-only, invoked by downstream
projects, and nothing ran on a pull request opened here.

That was not an oversight so much as an unresolved problem, and the
problem is worth stating before the solution.

## Why this repository is hard to test

Every consumer pins `@main`:

```yaml
uses: shakenfist/actions/.github/workflows/smoke-cluster.yml@main
uses: shakenfist/actions/build-smoke-cluster@main
uses: shakenfist/actions/review-pr-with-claude@main
```

So does this repository internally -- `smoke-cluster.yml` names
`setup-test-environment@main` and `build-smoke-cluster@main`. Two
consequences follow.

**A merge here is a deploy.** There is no staging step. The moment a
change lands on `main`, every downstream CI run resolves it.

**The obvious pre-merge test does not work.** Running shakenfist's
functional tests against a branch of this repository does not test that
branch's composite actions: the reusable workflow still pulls
`build-smoke-cluster@main`, the version already on main. The change
under review is not exercised.

This cannot be fixed by parameterising the ref. GitHub does not allow
expressions in `uses:`, so an `actions_ref` input pointing at a pull
request's ref is not expressible. Relative refs (`uses: ./...`) do work,
but only within this repository -- inside a reusable workflow called
from another repository they resolve against the *caller's* checkout, so
switching to them would break every consumer.

## What CI does about it

Six lanes: what is checkable without a cluster, a post-merge check on
what is not, a bot-triggered lane for re-running any of it on request,
static analysis over the workflows themselves, a dependency updater
keeping the pins they all rest on current, and a path-filtered
pre-merge lane for composite actions that can be integration tested
before they land.

### Fork pull requests

**Fork pull requests do not run any of the checking lanes.** Every
self-hosted job a `pull_request` can reach carries a condition that is
false when the head repository is not this one, so the job skips
rather than runs; the two exceptions are named where they are, and
each is a job that never puts a fork's file content on a runner. The
posture is declared for the audit in `.github/fork-posture.json`, and
the reasoning for each lane is with that lane below.

A skipped job still satisfies branch protection, so this does not
wedge a required check -- but it does mean a fork pull request arrives
unchecked. Review it by pushing the branch to this repository, where
the lane runs in full.

GitHub's default approval prompt is not a substitute: for a public
repository it only covers *first-time* contributors, so one merged
trivial pull request clears it thereafter.

### Pull request lane -- `ci.yml`

| Job | What it covers |
|-----|----------------|
| Check paths | Decides whether this pull request touches anything but documentation and review marks. Runs on a static runner; the three jobs below are each an ephemeral VM |
| Lint | `pre-commit run --all-files`: actionlint over the reusable workflows, shellcheck over `tools/`, flake8 over the Python, the [source size ratchet](#the-source-size-ratchet), plus hygiene hooks |
| Unit tests | `python3 -m unittest discover -s tests -t .` |
| gitleaks | `tools/gitleaks-scan.sh` over all history reachable from `HEAD` |
| Automated reviewer | The shared Claude Code review, gated on lint, unit tests and gitleaks |

The reviewer is called by relative path rather than `@main`, so a pull
request which changes the reviewer workflow is reviewed by its own
version. That only reaches one level: the workflow's inner reference to
`review-pr-with-claude` is an action reference, so it stays `@main`.

**Only lint and unit tests consume the path filter.** `gitleaks`
deliberately does not, and that is the important half of the design. A
scanner exists to read the human-written text a filter skips;
documentation and review notes are prose, and prose is where a secret
or an invisible-unicode smuggle lands. `automated_reviewer` needs lint
and unit tests, so it skips when they do without a condition of its
own -- LLM credits are the other thing not worth spending on a typo.

Two consequences of that filter are worth stating rather than
discovering:

* **The filter fails open.** By default a job whose dependency did not
  succeed is skipped, and a skipped job satisfies branch protection --
  so a broken `check_paths` would read as "the required checks are
  green" on a repository where a merge to `main` deploys to ten others.
  The `!cancelled()` term in each lane's condition overrides that: only
  a filter that positively answered "no code changed" skips a lane.
* **A documentation-only pull request skips the hygiene hooks too.**
  `check-merge-conflict`, `trailing-whitespace`, `end-of-file-fixer`
  and `check-json` ride in the lint job, and their subject matter is
  precisely markdown and generated JSON, so a stray conflict marker in
  `docs/` would now merge unremarked. `check-json` is the sharp one:
  a review-stamp-only pull request touches nothing *but* the excluded
  paths, so the lint job skips and the generated
  `.weaudit-shas.json` is validated only by the contributor's local
  `pre-commit run`. `gitleaks` still reads all of it, so what is lost
  is validation, not scanning.
  That is an accepted trade: running them on the static runner instead
  would mean executing the branch's pre-commit configuration there,
  which is the one thing `check_paths` is careful not to do.

Lint, unit tests and gitleaks each carry the [fork
guard](#fork-pull-requests), because each executes the pull request's
own code -- pre-commit clones and runs whatever repositories
`.pre-commit-config.yaml` names, the unit tests import the branch's
test files, and `gitleaks-scan.sh` is the branch's own shell script --
on a self-hosted runner that holds `/srv/github/id_ci`, the key
`smoke-cluster.yml` and `tools/run_remote` use to reach every node in
the CI mesh. Code execution in any of those jobs therefore reaches the
whole cluster estate. `pr-auto-review.yml` has carried the same
condition since it was written, for the same reason.

`check_paths` is one of the two exceptions, and carries no fork guard
but an `audit-ok: fork-guards` marker saying why. It has no
checkout step: on a `pull_request` event `dorny/paths-filter` reads the
changed-file list from the `pulls.listFiles` API and never looks at the
working tree, so a fork's file content never reaches the static runner
at all. That API call is why the job grants itself
`pull-requests: read` -- specifying `permissions` sets every unlisted
scope to none, and this repository being public is not a reason to rely
on the call succeeding without it.

One operational note on runner labels: every VM job in this lane asks
for a `debian-13` runner. The gitleaks job got there first, because
gitleaks is not packaged before trixie; the rest followed when Debian 12
left regular support on 2026-06-10 and passed to the LTS team. The
conductor provisions that class on demand like any other, but a job with
no matching runner available does not fail, it queues, and
`timeout-minutes` does not cover queue time.

The ninety minutes the first `debian-13` job here waited -- to then
finish in thirteen seconds -- was the cost of being first, not the
steady state. Measured on 2026-09-20, with the class in routine use:
this lane's short jobs started three to five minutes after their run was
created, while two smoke-cluster dispatches waited twenty-four and
twenty-six minutes. So a check that has been pending for a long while is
waiting for a runner rather than broken, and for a required check that
distinction matters.

### Bot-triggered lane

Two `issue_comment` workflows let a collaborator with write access
re-run something from a pull request comment, which is the only way to
get a second look without pushing a commit:

| Comment | Workflow | What it does |
|---------|----------|--------------|
| `@shakenfist-bot please retest` | `pr-retest.yml` | Dispatches `ci.yml` against the pull request branch |
| `@shakenfist-bot please re-review` | `pr-re-review.yml` | Runs the reviewer again, with `force` set |

Both match their phrase with `contains()` on the whole comment body, so
writing one of them inside a sentence about it -- or inside a quote --
fires it. They ignore comments posted by a bot, so a review summary
quoting a phrase back onto a pull request cannot re-trigger the lane.
`pr-re-review.yml` also ignores the `shakenfist-bot` account, which
GitHub reports as a user with admin rights rather than as a bot, so
the type test alone would let text it posts request a forced review.

**Fork pull requests are refused**, by `pr-bot-trigger` rather than by
each workflow. Its `pr-ref` output is `.head.ref`, a branch name in the
*head* repository with nothing to say which repository that is, and
each caller resolves it against its own repository. A fork pull request
opened from the fork's default branch therefore names `main`. Here the
consequence is a dispatch: `pr-retest.yml` would run `ci.yml` against
*this* repository's `main`. It is the only local caller that touches
`pr-ref` at all -- `pr-re-review.yml` checks out `refs/pull/<n>/merge`,
or `refs/pull/<n>/head` when the merge ref is absent or behind, and
never reads it. Elsewhere in the fleet, the optional test-drift-fix
workflow hands the same name to `actions/checkout` against its own
repository and to `git push`, where it would land bot commits on that
repository's `main`. Putting the refusal in the action means
every repository consuming it at `@main` gets the guard without editing
anything.

The re-review one matters more than it looks. `review-pr-with-claude`
skips a pull request the bot has already reviewed unless `force` is set,
and the automatic review in `ci.yml` deliberately does not set it. So
without `pr-re-review.yml` a pull request is reviewed exactly once in its
life, normally on the first push, and every round of fixes after that
lands unlooked-at. This repository ran that way until these workflows
landed: pull requests #20 and #21 both merged with their review fixes
unreviewed.

There used to be a third, `pr-address-comments.yml`, answering
`@shakenfist-bot please address comments` by handing the review's `fix`
and `document` items to Claude Code and pushing a commit per item. It
was retired in August 2026 because nobody used it: review items are
worked through interactively with the reviewer instead, and a bot
authoring commits from a review no human had read was the part that
stopped anyone reaching for it. It is being removed from every
repository rather than left switched off, because it triggered on
`issue_comment` and so held `contents: write` against the pull request
branch for a feature nobody wanted. See the `ci-review-automation`
audit in `shakenfist/development` for the fleet-wide version of this.

`pr-retest.yml` is copied unmodified from the shared template in
`shakenfist/development/templates/ci-review-automation/`. What used to
be a local deviation -- dispatching `ci.yml` rather than the template's
`functional-tests.yml`, which does not exist here and cannot, see
above -- is now the template's own parameter: this repository sets the
`RETEST_WORKFLOW` repository variable to `ci.yml`, so the file itself
needs no local edit. A test cannot read repository settings, so
`REPOSITORY_VARIABLES` in `tests/test_workflow_references.py` mirrors
the value: the dispatch-target test resolves the variable through it
and checks that the named workflow exists and accepts
`workflow_dispatch`. Change the setting and the mirror together.

`canary.yml` is deliberately not a candidate for either the template's
default or this repository's variable: it builds a real smoke cluster
and is a post-merge check on `main`, not something to re-run against a
pull request branch.

One convention is knowingly not met. AGENTS.md says not to write more
than about five lines of shell inline in a workflow step -- put it in a
script under `tools/` so it can be run and tested outside CI. Both
bot-triggered workflows breach it: `pr-retest.yml` in its dispatch step
and its confirmation comment, and `pr-re-review.yml` in the comments
its re-review job posts. They are the fleet's shared
templates, and every line this repository rewrites is a line that stops
matching the other repositories running the same workflow, which costs
more than it saves while the templates are still the source of truth.
Recorded here rather than left as a silent conflict between the
convention and the file.

The decision logic is the exception, because there the cost runs the
other way. Which ref a re-review checks out, and the confirmation that
the checkout is that ref, are the `pr-review-ref` action: the template
calls it at `@main`, so its copies in other repositories run
`tools/pr-review-ref.sh` from here without checking this repository
out, and `tests/test_pr_review_ref.py` runs that script against a stub
`gh` and scratch git repositories. A stale merge ref accepted, or a
confirmation that compares nothing, would be a careful review of the
wrong commit with nothing in the run to show it, so it is tested once,
here, rather than copied untested into every repository.

Both also state the fork guard twice: the job doing the work requires
`pr-bot-trigger`'s `same-repo` output as well as `confirmed`, which
already folds it in. That is redundant on purpose -- a regression in
the action, taken at `@main`, cannot quietly widen what runs next to a
write-scoped token. Their trigger jobs are the action alone: it checks
its own outputs, exports the verdict as `confirmed`, and fails loudly
on the pull request when it cannot vouch for them, rather than
reacting with a rocket and then doing nothing (see
[actions.md](actions.md#pr-bot-trigger)).

### Post-merge lane -- `canary.yml`

`canary.yml` calls `smoke-cluster.yml` by relative path on every push to
`main`. Post-merge, every piece involved -- the reusable workflow, the
composite actions it names at `@main`, the scripts under `tools/` -- is
the just-merged code, deployed against the development branches of
`shakenfist`, `client-python` and `agent-python`. That is exactly the
combination the next downstream CI run will get.

Dispatching a run in `shakenfist/shakenfist` instead would need a
cross-repository token, and would test the same thing less directly:
the checkout that matters is `actions@main` either way.

This does not prevent a bad merge. It bounds how long one goes
unnoticed, from "until somebody opens a pull request downstream" to
"about as long as a smoke cluster takes". On failure it files or updates
a `canary`-labelled issue, because a broken `actions@main` is the whole
fleet's problem rather than the author's. On success it closes any that
are open, with a comment naming the run that cleared them.

**The retraction is not a courtesy, it is half the mechanism.** The rule
is one issue per outage rather than one per run, and the way that is
implemented is to look for an open issue carrying the label and comment
on it instead of filing again. So an outage that is never retracted
becomes the dedupe key for every outage after it: the next failure,
weeks later and from an unrelated cause, arrives as a comment on a
title somebody has already read and decided was in hand. #247 was that
case, open for three weeks while seven canaries passed. A lane that can
file a report must be able to end one.

Both halves live in `tools/report-ci-outage.sh`, which
`proxmox-substrate.yml`'s reporter shares; each lane keeps its own prose
in `tools/report-canary-outage.sh` and
`tools/report-proxmox-substrate-outage.sh`. A retraction closes every
open issue carrying the label rather than only the first, matches on the
label alone, and comments before it closes, so the reason is on the
issue and reopening is one click. `tests/test_report_ci_outage.py` runs
both scripts against a fake `gh`.

Two details that are easy to get wrong if either job is ever rewritten.
**Both directions are gated on `github.ref`**, not just on the outcome:
`canary.yml` takes `workflow_dispatch` with no branch restriction, so a
branch run going green would otherwise retract a report about `main`
that is still true, and a red one would file a report titled "failing on
main" about a branch. And **a failure to ask the question is not an
answer**: the issue lookup does not swallow errors, because a bad token
or a rate limit reporting "no open reports" would leave a stale report
standing with the run green. A label that does not exist yet is not such
an error -- `gh issue list` exits 0 with no output, having filtered on a
label the API does not know.

**The canary is not gated on cluster headroom.** Every probed job --
the functional one, and since D3 the ansible-modules one --
ends in a cluster headroom verdict, and the verdict can fail a job only
when its caller passes `headroom_gate` truthy -- see
`tools/ci_headroom_verdict.sh`. The canary passes `false`: the band is
fitted against the job shapes the shakenfist repository's warn window
measured, which are its merge matrix's multi-node clusters, and a
single-node smoke cloud is not one of them. A band violation on the
canary still annotates the run with "Cluster headroom outside the CI
sizing band", as information; a canary failure is always something
else.

Arming is opt-in for the same reason everywhere: only the shakenfist
repository's merge matrix passes `headroom_gate` truthy today, and every
other caller gets the verdict as information. `test_kind:
ansible-modules` is information unconditionally -- the workflow ands the
input with the test kind, because the warn window has only ever measured
functional runs and that suite commits a very different amount of vCPU. The response to a
violation is a fleet sizing question -- the cluster the suite ran on was
too tightly packed to schedule reliably -- and it is answered in
[PLAN-ci-cloud-sizing.md](https://github.com/shakenfist/shakenfist/blob/develop/docs/plans/PLAN-ci-cloud-sizing.md),
not here. If the band itself is wrong and an armed caller is red because
of it, `headroom_gate: false` there suppresses the gate without
suppressing the verdict, which is the fast remedy while the band is
refitted; the band lives in the shakenfist repository and this workflow
is consumed at `@main`, so there is no downstream revert to reach for.

Documentation-only pushes are skipped via `paths-ignore`, and so are
pushes that only record a review: a merged review stamp writes
generated files under `.vscode/` which cannot change what any action
does. `tests/test_workflow_references.py` checks that every pattern
`ci.yml`'s filter excludes is named or subsumed here, so the two
cannot drift apart in the direction that matters.

They are not identical, though. `canary.yml` ignores `**.md`, which
reaches further than the filter's `docs/**` and `REVIEWS.md`: a change
to `README.md` is still linted, but does not book a cluster, because
markdown cannot alter an action. `review-scope.toml` goes the other
way -- ignored here, *not* excluded from the filter, because the unit
tests read it and a typo in a pattern silently shrinks the set of
files under review. Content scanners get no exemption in either place
-- see the `gitleaks` note above.

**Code the smoke cluster never runs is skipped too.** A smoke cluster
exercises `smoke-cluster.yml`, the composite actions it names
(`setup-test-environment`, `build-smoke-cluster`), and the `tools/`
and `ansible/` files those reach. A merge that touches only something
else -- another composite action such as `review-pr-with-claude` or
`require-ci-success`, this repository's `tests/`, a workflow other than
`smoke-cluster.yml` and `canary.yml`, or repository configuration like
`renovate.json` -- books a cluster that passes whatever the change
did. From 25 September to 25 October that was 21 of 68 canaries, about
14 runner-hours on the `s-cloud` pool this lane used at the time, so
those paths are in
`paths-ignore` as well. They are covered where they are used: their own
unit tests in `ci.yml`, `proxmox-substrate.yml`, and the downstream
runs that consume them.

Two tests in `tests/test_workflow_references.py` (`CanaryScopeTest`)
keep that list safe. One walks the smoke lane from `canary.yml`'s jobs
through every file their YAML values and script lines name, siblings
called by bare name included, and fails if any `paths-ignore` pattern
matches something it reached. Inside `ansible/` it resolves a relative
name as Ansible does, against the naming file's directory and the
playbook's (every playbook lives directly in `ansible/`, which a test
holds), so `import_tasks: tasks/...` and `src: files/...` are followed. The other requires every code entry to
name one existing file or directory, never a broader glob, so a new
composite action or workflow books a canary until someone decides it
should not. Listing a path there is safe only for code the smoke lane
does not use. If a smoke-lane file starts depending on a listed
directory, the first test fails, and the directory has to come off the
list.

### Path-filtered lane -- `proxmox-substrate.yml`

The one lane where "assume you cannot test it before merge" (AGENTS.md)
does not hold. `deploy-proxmox-on-shakenfist` resolves its own
playbook, task files and helpers through `github.action_path` rather
than through a checkout of this repository, so a relative `uses:
./deploy-proxmox-on-shakenfist` step run from here gets the pull
request's version of every one of those files, not `main`'s.
`proxmox-substrate.yml` is that step: it deploys a real Proxmox VE
node on `[self-hosted, vm, debian-13, s-cloud]`, then mints a second
console ticket straight from the action's published outputs and opens
a tunnel with it -- proving the outputs are independently usable by a
consumer, not merely internally consistent with the action's own
self-check.

It does that twice, as a matrix: PVE 9 on `debian:13` and PVE 8 on
`debian:12`. The action picks the repository suite, the archive keyring
and the kernel from the base image, so the two paths genuinely differ,
and before the matrix a change that worked on 9 and not on 8 merged
green here -- consumers of a console broker meet PVE 8 for a while yet
([#235](https://github.com/shakenfist/actions/issues/235)). **That
doubles what this lane costs**, on every Proxmox-touching pull request
and not only on the weekly run, since each entry books an `s-cloud`
runner and deploys a hypervisor for up to 75 minutes. It is bounded
by the path filter rather than by the matrix. `fail-fast` is off,
because the question each entry answers is its own and cancelling
one because the other failed loses the comparison the matrix exists
to make. The concurrency group is keyed on the base image as well as
the ref, or the two entries of one pull request run would cancel
each other.

The bookworm entry also sets `enable_guest_dhcp: "true"`, which is
what reaches `tasks/proxmox/guest-resolver-check.yml`
([#236](https://github.com/shakenfist/actions/issues/236)): without a
dnsmasq there is no guest resolver for it to be about, so that check
could be written but not exercised. It costs a dnsmasq install and one
`dig` on a runner the matrix has already booked, rather than a third
entry. It rides on the bookworm row rather than the trixie one so that
the entry consumers mirror keeps the default configuration -- if both
rows turned something on, nothing here would deploy what a consumer
deploys. The cost of that choice is that the bookworm row differs from
its neighbour in two ways at once, so a failure there does not say by
itself which one caused it; bisecting means flipping the value on a
branch and dispatching the lane.

The second cost is worth stating plainly, because it is a gap rather
than an inconvenience: **guest DNS is covered on PVE 8 only.** The
resolver chain `guest-resolver-check.yml` reads is the one the trixie
image's `systemd-resolved` provides, and trixie is what consumers
deploy, so a guest-DNS regression on the default release is invisible
to this lane until somebody flips `enable_guest_dhcp` on the trixie
row or a third entry is added. Turning it on for both rows is the
one-line change; it was not made because then neither row deploys the
default configuration, which is the other thing this matrix is for.

The matrix only pays for itself because the deploy checks what it
actually got: `install.yml` asserts the node's `pve-manager` major
against the one `proxmox_release_by_image` says that image gives, so an
entry whose suite had moved cannot deploy the release that is already
covered and report success. `report-failure` fires when either entry
fails and `report-recovery` only when both pass, which is the right way
round for one issue per outage; the run URL in the issue is what names
the entry.

It runs on `pull_request`, path-filtered to the action, the playbook,
its task and vars files, the `tools/proxmox-*` helpers and the shared
files those reach, such as `install-collection.sh`;
`ProxmoxSubstrateScopeTest` in `tests/test_workflow_references.py`
walks the lane the same way `CanaryScopeTest` walks the smoke lane, and
fails on anything it runs that the filter does not match. It also runs on
`workflow_dispatch`, and weekly, Sunday 03:17 UTC -- offset from this
repository's other scheduled workflows, `codeql-analysis.yml` on
Tuesdays and `prune-reviews.yml` daily at 04:23 UTC, so they do not
all wake the fleet at once. The weekly run is where upstream Proxmox
drift (a rotated keyring checksum, a moved package) is meant to
surface, as an issue against this repository labelled
`proxmox-substrate`, before it trips a downstream pull request that
changed nothing Proxmox-related -- sharing `canary.yml`'s
one-issue-per-outage reporter, retraction included, and gated on the
schedule in both directions, because a dispatch or pull request run may
be testing a branch and its going green says nothing about the weekly
lane. Its path filter names `tools/report-ci-outage.sh` as well as
`tools/*proxmox*`, because the shared reporter is a file the lane runs
and the glob cannot reach it by name. It carries the
same fork guard as `ci.yml`'s VM jobs, for the same reason: the job
executes the pull request's own ansible and scripts on a runner
holding `/srv/github/id_ci`.

Like `canary.yml`, it is advisory rather than required: it is
path-filtered, and a required check that a path filter can skip blocks
a pull request forever the day it never runs. It also proves only that
this repository's own runners can create the node; that a *consumer's*
runners can is proven by the consumer's own lane, such as ryll's
`proxmox-functional.yml`, which deploys through this action from the
other side.

### Path-filtered lane -- `mermaid-lint.yml`

The second lane where "assume you cannot test it before merge" does
not hold, and the only pre-merge exercise of a container this
repository ships. `mermaid-lint` resolves `tools/mermaid-lint.sh`
through `github.action_path`, so a relative `uses: ./mermaid-lint`
step run from here gets the pull request's version of both the action
and the script.

Two steps, one virtual machine, because the renderer has two halves
and only one of them can be inferred from a green run.

The first step is `uses: ./mermaid-lint` over this repository's whole
tracked tree, which is also this repository's own adoption of the
lint: its diagrams are checked like any other repository's. What it
proves beyond that is everything downstream of the `docker run`, none
of which `tests/test_mermaid_lint.py` can reach, because that suite
stubs docker and a suite with no docker can do no better -- the
`--entrypoint /bin/sh` override, the hardcoded
`/home/mermaidcli/node_modules/.bin/mmdc`, `-p
/puppeteer-config.json`, chromium under `-u $(id -u):$(id -g)` with no
matching passwd entry inside the image, `--network none`, the
`files.txt` loop and the per-file `timeout`. Before this lane existed
the first run of all of that was a deploy to the whole fleet
([#281](https://github.com/shakenfist/actions/issues/281)).

It needs a diagram to reach any of it: with none in the tree the
script exits at "No markdown files contain mermaid diagrams; nothing
to lint" before docker is invoked, which is the state this repository
was in. `tests/fixtures/mermaid/valid.md` is that diagram, and it
carries a `flowchart` and a `stateDiagram-v2` because those are the
two types mermaid's own `parse()` under plain node cannot handle --
the reason the lint renders in a container in the first place.
`test_this_repository_is_linted_as_a_fence_match_expects` in
`tests/test_mermaid_lint.py` fails if the selection ever empties out
again, so the lane cannot quietly go back to starting no container.

After both, a third step resolves the pinned tag against the registry
and fails if it no longer names the pinned digest
(`tools/ci-check-mermaid-pin.sh`); see *Dependency lane* below for why
that check lives here. Last rather than first, and with `if:
always()`, because the two questions are unrelated and either answer
is worth having on a run where both are wrong: the tag is moved by its
publisher, not by the pull request under review, so as the first step
its failure stopped a genuinely broken diagram being reported at all.
It still fails the lane and is still named by its own step. Running
last costs nothing either, since whenever the pin is correct the
lint's pull by digest has already fetched the layers this step needs.
`LaneStepOrderTest` in `tests/test_mermaid_lane.py` pins both halves
of that independence.

The second step is `tools/ci-check-mermaid-lint-fail.sh`, which lints
`tests/fixtures/mermaid/broken.md` and holds the failure path: exit
status exactly 1 rather than any non-zero (a 125 is docker failing to
start the image, not a diagram failing to parse), the `FAIL` line
naming the file, mmdc's own parse error, the `sed` that trims the
puppeteer stack trace, the aligned caret, and the `      | ` prefix
that keeps a line of diagram text out of the runner's workflow-command
parser. That last check runs *before* the container's output is
echoed, and the echo is fenced in `::stop-commands::` with a per-run
token, because echoing is the act a `::`-prefixed line would be read
by -- a guard ordered the other way round reports an injection the
runner has already acted on. The output is echoed with `awk 1` rather
than `cat`, because a fence whose resume token is concatenated onto an
unterminated last line is never matched, and workflow commands then
stay suppressed for the rest of the job.

That fixture is named in `tools/mermaid-lint-exclude`, so the tree
walk skips it and the first step stays green; a named file is linted
whatever that file says, which is how the second step reaches it. This
is the one place the repository departs from the convention in
docs/actions.md that a line added to that file is also added to the
caller's path filter as `!path`: the lane *must* run when this fixture
changes, since the second step is the only thing that reads it.
`MermaidLintScopeTest` in `tests/test_workflow_references.py` pins
that, along with the filter covering both the machinery the lane runs
and every markdown file the script will read.

It runs on `pull_request`, path-filtered to `**.md` (less
`REVIEWS.md`, last, because a later pattern wins) plus the lint
machinery, and on `workflow_dispatch`. There is no schedule, unlike
`proxmox-substrate.yml`: that lane watches for upstream drift because
Proxmox moves under it, while this image is pinned by digest, so what
it renders cannot change without a pull request editing
`tools/mermaid-lint.sh` -- which the filter matches, so a Renovate
bump is itself what runs the lane. It carries the same fork guard as
`ci.yml`'s VM jobs, and it is advisory rather than required for the
same reason `proxmox-substrate.yml` is.

The guard is pinned for every pull-request-triggered VM lane in the
repository, not just `ci.yml`'s, by
`test_every_vm_lane_carries_the_fork_guard`: a self-hosted VM runner
holds `/srv/github/id_ci`, so the lane the test does not walk is the
one that matters. This lane also checks out with
`persist-credentials: false`, which the other VM lanes do not need:
its checkout is bind-mounted into a third-party container, and a
read-only mount stops the image writing the tree rather than reading a
token out of `.git/config`.

The runner label is `[self-hosted, vm, debian-13-docker, s]`, not
`static`: that pool is mixed and a job there cannot rely on having a
docker daemon. This was the first job in this repository to ask for
that class, so see "One operational note on runner labels" above --
a job with no matching runner available queues rather than fails, and
`timeout-minutes` does not cover queue time.

What it does not prove is that a new image renders the *fleet's*
diagrams. It renders this repository's two fixtures, which is a sample
of two diagram types, and adopting repositories pin `@main` so their
own lanes cannot be pointed at a pull request here. A mermaid major
bump still wants a look at the repositories that carry real diagrams.

### Post-merge lane -- `prune-reviews.yml`

A review mark attests to exact file content, so any push to `main` can
make some of them stale. This workflow runs `tools/ci-prune-reviews.sh`
on every push to `main`, which drops the marks for files that have
changed, regenerates `REVIEWS.md`, and commits the result straight back
as `shakenfist-bot`.

That commit is unsigned and does not need to be: pruning only ever
*removes* marks, and the attestations themselves live in the signed
commits that recorded them. This repository's default branch ruleset
requires a pull request, and GitHub does not accept the built-in
Actions app as a bypass actor, so the push is made by the
`shakenfist-review-marks` GitHub App, the ruleset's one bypass actor,
with a token the job mints from the App's key. The key is a secret of
this repository's `review-marks` environment.
That environment's deployment branch policy admits the default branch
alone, so no other ref's run is given the key, and the token is scoped
to this repository and revoked when the job ends. A repository whose
environment holds no key mints nothing and pushes with `GITHUB_TOKEN`
instead, which is what the job's `contents: write` is for. Unlike a
`GITHUB_TOKEN` push, an App push triggers workflows: it retriggers this
one once, into a run that finds nothing to do. That second run costs a
vm boot and a depth-1 clone; it is accepted because it lands nothing
and happens at most once per landing prune. `canary.yml` stays
quiet only because its `paths-ignore` covers `REVIEWS.md` and the
`.vscode/` review files.

The job runs on an ephemeral vm runner (`[self-hosted, vm, debian-13,
s]`), a fresh machine per job, so nothing an earlier job ran is still
present while it holds the key. It still has no checkout, as defence in
depth and because moving it back to a static runner is a one-line
change: it clones `main` at depth 1 into `RUNNER_TEMP`, runs
`tools/ci-prune-reviews.sh` from that clone, and the script lands from
a second fresh clone. The push token reaches only the final `git push`.

The job is guarded to the default branch, because every push starts a
run and only `main`'s should land anything; the script always lands
on `main`, from `main`'s own copy of itself.

**This workflow commits `shakenfist/development@main` output to this
repository without review.** The job clones that repository at
whatever its default branch holds when the run starts, with no ref or
SHA pin, and `tools/review-tracking.sh` then execs
`scripts/review-tracking.py` out of that clone. That code never sees
the push token, but what it writes into `.vscode/` and `REVIEWS.md` is
committed to `main` without review. That is a deliberate trust edge
between two repositories in the same organisation, recorded here
because it is invisible from this side and because this repository is
otherwise explicit about what `@main` pinning costs. Pin the clone to
a tag or a SHA if that coupling is ever more than is wanted.

### Security lane -- `codeql-analysis.yml`

CodeQL runs on pushes to `main`, on pull requests, and weekly on a
schedule, analysing two languages.

`actions` is the one that matters here. GitHub Actions workflows are
most of what this repository *is*, and CodeQL's actions queries look for
exactly what goes wrong in them: untrusted input reaching a `run:`
block, over-broad token permissions, unpinned third-party actions. A
finding in these files is a finding in every consumer's CI, because they
all resolve them at `@main`. `python` is the second, covering the helper
scripts under `tools/` and `review-pr-with-claude/`.

Two deliberate differences from `templates/codeql/` in
`shakenfist/development`:

* It triggers on `main` rather than `develop`. This repository keeps
  `main` as its default branch so that consumers pinning `@main` keep
  working.
* There is no autobuild step. Nothing here compiles, both languages are
  analysed without one, and running autobuild against an interpreted
  tree only adds a step that can fail for reasons unrelated to the
  analysis.

Documentation-only changes are filtered out at the trigger. That is safe
here *specifically* because CodeQL is not a required status check on
this repository -- a `paths-ignore` on a required check leaves a gate
waiting forever on a run that never starts.

**Fork pull requests do not run it**, the same condition `ci.yml`'s
lanes carry and for the same reason: this is a `static` runner holding
`/srv/github/id_ci`. The extractors parse rather than build and there
is no autobuild step, so no fork code obviously executes -- but the
Python extractor's dependency handling has varied between
`codeql-action` releases and this workflow pins none of that off, so
"safe" is not a property the file establishes. Refusing costs nothing
either way: a fork pull request's `GITHUB_TOKEN` cannot hold
`security-events: write`, so there is nowhere for the analysis to
upload results.

Successive pushes to a branch each start a fresh two-language matrix on
scarce static runners, so the job takes a concurrency group keyed on the
ref *and* the language -- per language, or the two would cancel each
other.

The repository-settings half of the same audit -- secret scanning, push
protection and Dependabot security updates -- is enabled through the
API rather than from a file in the tree, so it appears in no diff and no
commit. Nothing here would notice it being turned back off. This
repository ships `export-repo-config.yml` but does not call it on
itself, and that workflow would not catch it anyway -- its
`gh api repos/...` field list stops at the merge and feature toggles and
never reads `security_and_analysis`. The daily consistency audit in
`shakenfist/development` is the only thing watching, and it would report
a regression as a fresh audit failure rather than as configuration
drift. Widening the export is the obvious fix, but that workflow is
consumed by the whole fleet at `@main`, so it is a change to make
deliberately rather than in passing.

### Exporting repository configuration -- `export-repo-config.yml`

This reusable workflow records a repository's settings and its rulesets
under `.github/exported-config/` and opens a pull request when either
changes, so configuration drift arrives as a diff to review rather than
as a surprise. Callers invoke it with nothing but a `uses:` line, and it
authenticates with `github.token`.

**It cannot read bypass actors, and for a long time it did not say so.**
`bypass_actors` -- who may push past a branch ruleset -- is omitted
entirely from a ruleset's representation for a reader without the
repository's `Administration` permission at read. `GITHUB_TOKEN` is such
a reader, and it cannot be made otherwise: `administration` is not one
of the keys a `permissions:` block accepts. The export's filter mapped
the field with `[.bypass_actors[]? | ...]`, and jq's `?` turns a missing
key into `[]`, so every exported ruleset in the fleet recorded that
nobody could bypass it, however many actors could.

The second-order effect was the damaging one. Because the value never
varied, the drift check never fired on it: ryll's "Develop branch"
ruleset was last updated on 2026-10-31, when its bypass actors changed,
and `ruleset-develop-branch.json` has not moved since 2026-08-21 --
through a successful export run every day in between. The one ruleset
change most worth noticing was the one change this workflow could not
see.

The filter now asks `has("bypass_actors")` and writes `null` when the
answer is no, so the file distinguishes "this export could not see
them" from `[]`, "this ruleset has none". The step also emits a
`::warning::` naming each ruleset it could not read them for.

Two things follow for anyone reading an exported ruleset. `null` is not
a security statement: the ruleset may allow any number of actors past
it, and finding out needs an admin credential, which means the GitHub UI
or `gh api repos/OWNER/REPO/rulesets/ID` as yourself. And a token that
*can* read them would have to arrive as a secret the caller passes by
name; this workflow deliberately takes no secrets (see its header), so
closing the gap properly is a change to the calling contract rather than
to the filter.

`tests/test_export_repo_config.py` extracts the jq program from the
workflow and runs it against both shapes of response, so a filter that
stops asking fails before merge.

**Landing this rewrites every caller's export once.** The first run
after the change replaces `"bypass_actors": []` with
`"bypass_actors": null` in every exported ruleset, which is a diff, so
each caller opens one "Repository configuration changed" pull request
whose whole content is that substitution. They are expected and safe to
merge.

### Dependency lane

Renovate runs centrally from `shakenfist/development`'s fleet runner over
this repository's `renovate.json`, which extends the fleet preset; see
[the Renovate audit](https://github.com/shakenfist/development/blob/main/docs/audits/renovate.md)
for the runner, the cadence and the preset's contents. It opens pull
requests for the github-actions manager (the third-party action pins in
`.github/workflows/` and in the composite `action.yml` files), the
pre-commit manager (the hook revisions in `.pre-commit-config.yaml`)
and one custom regex manager, described below.
The pre-commit hooks matter more here than the version numbers suggest:
they are the *only* automated gate this repository has over the
workflows and actions the whole fleet consumes, so an unwatched pin
means the thing judging everything else is itself unjudged.

Nothing is automerged. `minimumReleaseAge` is three days and every
update type is left for a human, which is the right default here for the
reason the top of this document gives -- a merge to `main` is a deploy
to every consumer at once, with no staging step between.

None of those settings is in this repository's `renovate.json`. The
release age, the no-automerge rule, the pre-commit manager, the
shellcheck-py versioning rule, the schedule, the assignee and the
dependency dashboard all come from `renovate-fleet.json` in
`shakenfist/development`, which Renovate reads unpinned from that
repository's default branch on every run. Changing any of them is a
fleet decision made there, and it reaches this repository with no diff
here -- including the two settings the next section leans on.

The custom manager is the mermaid-cli image pin in
`tools/mermaid-lint.sh`, which is the fleet's only copy of it. A
docker reference inside a shell script is read by none of Renovate's
stock managers, so before that manager the pin moved only when
somebody noticed a missing mermaid feature -- which in practice meant
it did not move, including for a chromium or puppeteer security fix
inside an image that runs on every runner with a docker daemon
([#282](https://github.com/shakenfist/actions/issues/282)). One
`matchStrings` entry spans the tag line and the digest line together,
because the digest is only meaningful as the one that tag resolved to:
matching the tag alone would allow a proposal that updated the tag and
left the digest pinning the old image, which reads as current and is
not.

That manager is deliberately outside the preset's monthly *CI tooling*
group. A mermaid major can reject a diagram its predecessor accepted,
so the bump wants its own pull request and its own `mermaid-lint.yml`
run rather than a line inside a batch of hook revisions -- and because
that lane's path filter matches `tools/mermaid-lint.sh`, a Renovate
bump is itself what runs it. What such a run proves is bounded: it
renders this repository's two fixtures, and adopting repositories pin
`@main`, so their own lanes cannot be pointed at the pull request. A
major still wants a look at a repository with real diagrams in it.

It also stays in this repository rather than in `renovate-fleet.json`,
because an adopting repository's `tools/mermaid-lint.sh` is a wrapper
that execs this one and holds no pin -- the shape exists here and
nowhere else. If a second repository ever grows a docker reference in
a shell script, the manager becomes a fleet concern and moves to the
preset.

The digest is what pins and the tag is for a human reading the
script, so the two coming apart is invisible: the lint goes on
rendering through the digest while the tag claims a version the image
is not, and whoever next bumps from that pin reads it. Renovate cannot
produce the mismatch -- its `matchStrings` spans both lines and it
rewrites the whole thing -- but a hand edit can, and so can a config
someone has loosened to match the tag alone. So
`mermaid-lint.yml` resolves the tag against the registry and compares
(`tools/ci-check-mermaid-pin.sh`). That step needs the network, which
is why it is a lane step rather than a unit test; the lane cannot run
without the registry anyway, since the lint pulls the image. It reads
the digest back from `RepoDigests` after a pull by tag rather than
through `docker buildx imagetools inspect`, because buildx is a plugin
a runner image need not carry, and rather than through `docker
manifest inspect`, which reports the per-platform manifests and not
the index digest the pin uses.

A regex manager that matches nothing looks exactly like one that
works: no pull request arrives either way, and no pull request is the
normal state for a dependency that has not moved.
`renovate-config-validator` checks the shape of the config and not
whether a pattern matches, so `tests/test_renovate_config.py` holds
the patterns against the real script on every pull request -- and
against what `ci-check-mermaid-pin.sh --print` reads out of it, so the
three readers of those two lines cannot drift apart -- and its
module docstring carries the `--platform=local --dry-run=extract`
command for checking them against Renovate's own engine when the
patterns themselves change. That was run at 44.227.4 when the manager
landed: it extracted `ghcr.io/mermaid-js/mermaid-cli/mermaid-cli`,
`11.4.2` and the pinned digest from `tools/mermaid-lint.sh`.

Renovate pushes its branches to this repository rather than to a fork,
so its pull requests are *not* skipped by the fork guard on `ci.yml` and
get the full lint, unit test and gitleaks lane.

That is worth following through, because it is the one place third-party
code reaches a self-hosted runner on a trusted branch. A Renovate pull
request bumping the `actionlint`, `shellcheck`, `flake8` or `skillsaw`
rev makes `pre-commit run --all-files` clone and execute that new
upstream revision on the runner holding `/srv/github/id_ci`, before
anyone has read what changed upstream. `minimumReleaseAge: 3 days` and
the no-automerge default are what stand between a compromised hook
release and that runner. Neither is a substitute for looking at the
upstream diff: a hook rev bump is the one dependency update here that
should not be rubber-stamped.

One thing renovate cannot help with: the `shakenfist/actions/...@main`
references, both the ones downstream and the ones this repository makes
of itself. A branch ref carries no version, so there is nothing for a
dependency updater to bump. Those stay a manual concern, and are why
`canary.yml` exists.

Renovate is also switched off, deliberately, for the review-tracking
copies (the rule matching `.github/workflows/prune-reviews.yml` in
`renovate.json`), vulnerability alerts included. A review mark attests
to a blob SHA, so those files have to stay byte-identical to
`templates/review-tracking/` in `shakenfist/development`; a bump made
here puts the copy ahead of the template. Their pins move in the
template, which development's own Renovate maintains, and reach this
copy by re-syncing from it. The `review-tracking-templates` consistency
audit is what prompts the re-sync: it reports this copy as drifted
once the template moves. That rule speaks for Renovate only:
Dependabot security updates are also enabled here (see the security
lane above) and could still propose a bump to the workflow's actions.
Close such a pull request and re-sync from the template once
development has taken the fix.

### What is still not covered

Composite action changes are integration-tested only *after* they land.
Closing that gap needs either a self-test workflow which duplicates
`smoke-cluster.yml` using local `./` refs -- and can then drift from the
thing it is standing in for -- or an end to `@main` pinning across the
fleet. Neither is obviously worth it yet; the canary is the cheap 80%.
`deploy-proxmox-on-shakenfist`, `mermaid-lint` and `apt-install` are
the exceptions: because they resolve their own files through
`github.action_path` rather than a checkout of this repository, a
relative `uses:` step from here exercises a pull request's version of
them, pre-merge, without duplicating anything -- see *Path-filtered
lane -- `proxmox-substrate.yml`* and *Path-filtered lane --
`mermaid-lint.yml`*, above. `ci.yml` itself installs its packages
through `./apt-install`, which exercises the success path only; the
retries are covered by `tests/test_apt_install.py`. The pattern generalises only that far: it
works because the action's own files are the thing under test, so an
action that needs a cluster, a token or a consumer's checkout gains
nothing from it.

**The composite `action.yml` files are not linted.** actionlint checks
workflow files; the pre-commit hook restricts itself to
`.github/workflows/`, and actionlint invoked with no arguments globs the
same directory. So `pr-bot-trigger/`, `review-pr-with-claude/`,
`setup-test-environment/`, `build-smoke-cluster/`,
`deploy-kolla-ansible/`, `setup-kerbside-environment/`,
`deploy-proxmox-on-shakenfist/`, `mermaid-lint/`, `apt-install/` and
`dnf-wrapper/` are checked by nothing here -- lint and integration testing are
separate gaps, and the paragraph above is about the latter only.
Nearly all of that list also cannot be integration-tested pre-merge
either, so for those the repository's primary product has both its
weakest test story and its weakest lint story. It goes on the backlog
beside yamllint and ansible-lint.

Widening the hook's `files:` pattern is not the fix, though it looks
like one. actionlint has no notion of an action file: pointed at one
explicitly it parses it as a workflow and reports the differences as
errors --

```
review-pr-with-claude/action.yml:1:1: "jobs" section is missing in workflow
review-pr-with-claude/action.yml:1:1: "on" section is missing in workflow
review-pr-with-claude/action.yml:22:1: unexpected key "runs" for "workflow" section
```

-- so broadening the pattern fails the lint job on every composite
action at once rather than producing findings to work through. Covering
these files needs a different tool, not a wider glob.

**`tools/gitleaks-scan.sh`'s own argument handling and shallow-clone
guard are untested.** The positive control checks the scanner, not the
script wrapping it.

## Running the checks locally

```bash
pip install pre-commit
pre-commit install          # optional, to run on every commit
pre-commit run --all-files
```

The unit tests run standalone too, and need PyYAML, Jinja2 and
jsonschema:

```bash
sudo apt-get install -y python3-yaml python3-jinja2 python3-jsonschema
python3 -m unittest discover -s tests -t . --verbose
```

These three are the suite's only dependencies. jsonschema is there
because `render-review.py` validates a review with it when it is
installed and with its own walk of the schema when it is not, and the
tests run both branches: the fallback with the import blocked, the
other by importing jsonschema outright, so a missing package fails the
suite instead of quietly testing the fallback twice. Jinja2 is there
for `tools/ci-apply-deploy-profile.py`, which renders deploy profiles on
the runner with the system `python3`; the runner images carry both as
dependencies of the apt `ansible` package. Both are hard requirements
rather than optional ones on purpose. The inventory test that parses
the generated YAML and checks its group structure used to skip itself
when the import failed; every other assertion in that file is substring
matching against hand-rendered text and would pass on malformed output.
A skip is not a failure, so the one test that validates the output could
have stopped running without anyone noticing.

The secret scan needs `gitleaks` (packaged from Debian 13 onward) and a
full clone, not a shallow one. Debian 13 ships gitleaks **8.16.0**,
which predates the 8.19 split into `gitleaks git` and `gitleaks dir`, so
the script drives the older `gitleaks detect` -- the newer subcommands
do not exist in the packaged build and switching to them would break the
scan outright. The Debian build also does not stamp a version (`gitleaks
version` prints "version is set by build process"), so pinning the apt
install to a known version is not practical either. If gitleaks is ever
fetched from upstream releases instead, revisit both.

```bash
tools/gitleaks-scan.sh
tools/gitleaks-scan.sh --gitleaks /path/to/gitleaks   # if not on PATH
```

It plants two credentials in a scratch directory and fails if the
scanner does not report both, before scanning for real. A detector that
reports nothing is otherwise indistinguishable from a broken one -- that
control caught a malformed `.gitleaks.toml` the first time it ran.

These commands are wave 1 of the pre-push audit,
[`PUSH-AUDIT.md`](https://github.com/shakenfist/actions/blob/main/PUSH-AUDIT.md),
which adds grep-level checks on the diff and four judgement reviews:
code quality, tests, documentation and security. It is the gate
before a push, because a merge here cannot be integration-tested
first, and it is also how a plan in another repository audits a phase
that landed here.

## Linters deliberately not enabled yet

Two are absent, and are tracked here rather than silently dropped:

| Linter | Findings on the tree today | Why not yet |
|--------|---------------------------|-------------|
| yamllint | 191 problems, even at a 120 column limit | Mostly `truthy` on ansible's idiomatic `yes`/`no` values |
| ansible-lint | 732 failures, 365 warnings | 334 are `fqcn`, asking for `ansible.builtin.` prefixes on every task |

Gating on either today would mean a large mechanical rewrite of the CI
playbooks, or a configuration that disables so much it asserts nothing.

shellcheck is enabled but gated at `error` severity rather than the
default. The tree carries 31 warning-level findings (`SC2046` unquoted
command substitution, `SC2034` unused variables, `SC2164` unchecked
`cd`) across seventeen scripts which run on remote CI nodes and cannot
be exercised locally. Raise the severity in `.pre-commit-config.yaml`
once those have been worked through.

## The source size ratchet

`tools/source-size-ratchet.py` is copied byte for byte from
`templates/source-size-ratchet/` in `shakenfist/development`, and runs
as a pre-commit hook, which means the Lint job runs it on every pull
request that is not documentation only. It ratchets two things, each
against its own baseline, and they have different scopes. File length
covers tracked source files -- here, Python and shell -- in
`tools/source-size-baseline`, one `<lines> <path>` line for each file
over 1,500 lines. Comment blocks cover those files and every tracked
`.yml`, `.yaml`, `.toml`, `.cfg` and `.bash` file too, in
`tools/comment-block-baseline`; about half of its entries here are
workflows, `action.yml` files and Ansible playbooks, so a comment in a
workflow is the likeliest way to fail the hook.

The point is growth rather than length. A file that is already too
long never got there in one pull request: it grows a few dozen lines
at a time, each landing reviewed on its own merits, and a review
scoped to a diff cannot see what only shows up across fifty of them.
An entry is a floor with 5% of itself (truncated) as headroom above
it. A baselined file may stay over the threshold for ever, and growth
inside the headroom needs no edit: the hook passes and prints a note.
Growth past the headroom fails, as does a new file crossing the
threshold, unless the pull request that does it also raises or adds
that file's entry by hand and says in its description why the file
should grow rather than split.

A comment block is a run of `#` (or C-family `//`) lines with no code
line between them; a blank line neither ends one nor counts towards
it, so deleting the code between two blocks can fail the hook with no
comment line added. A file with a block over 15 lines has a
`<total> <longest> <path>` entry -- the summed length of its oversize
blocks and the longest of them -- and either number rising fails, with
no headroom, so one block cannot grow on another's savings. The detector
matches line starts and parses nothing, so a `#` line inside a heredoc
or a YAML block scalar counts; the baseline was written by the same
detector and already holds those. `python3 -I
tools/source-size-ratchet.py --report` lists every oversize block as
`<path>:<line> <length>`, longest first. What to cut a long block to is
the `comment-proportion` block in `PUSH-AUDIT.md`; the policy half of
the length ratchet -- what to ask of a long file, and why splitting at a
line number rather than a seam is worse than not splitting -- is its
`source-file-size` block.

Shrinking needs no edit: an entry higher than its file is a note, not
a failure. `--update` lowers entries in both baselines that have
shrunk and drops files that fell under a threshold; it never raises
one. `--init` (or `--init length`, `--init comments` for one baseline)
is for adoption only -- run later it silently accepts whatever has
grown since, which is the drift the tool exists to stop. Exclusions
are globs in `tools/source-size-exclude` and
`tools/comment-block-exclude`, neither of which exists here; each
applies to its own half alone, so a generated tree needs a pattern in
both.

Both baselines are excluded from whole-file human review in
`.vscode/review-scope.toml`, because `--update` rewrites each file
whole and no review mark on it would survive. Nothing here forces a
split: the ratchet only limits how far the numbers can rise without a
hand edit while the split waits for a seam worth splitting at.

Changes belong in the template, not in the copy here: the thresholds
are constants rather than flags so that one review of the template is
a review of every copy in the fleet. The template's README holds the
mechanism and its tests live beside it, and the `source-size-ratchet`
consistency audit in `shakenfist/development` compares this copy with
the template as bytes, so drift here is filed as an issue.

## What the unit tests cover

The tests live in `tests/` and are plain `unittest`, loaded by path
because the scripts they cover are named with hyphens and there is no
package here to import. This repository is deliberately not a Python
project -- growing a `pyproject.toml` just to run tests would make it
one.

| Script | Why it is tested |
|--------|------------------|
| `tools/ci-make-inventory.py` | Writes the ansible inventory every CI cluster deploy is driven from. A mistake produces a valid inventory with a node in the wrong group, and the deploy then fails much further along |
| `tools/ci-apply-deploy-profile.py` | Merges another repository's deploy profile into that inventory and writes its credentials to disk. The tests pin the refusals (unknown keys, hosts and names, and collections without a name, with an unknown type or with a relative path), the `0600` modes, and that `deploy-collection.sh` runs the same commands as before when no profile, or a profile without collections, is given |
| `tools/ci-redeploy-check.py` | Decides whether a second deploy restarted a daemon. The tests pin that a changed or vanished `InvocationID` fails, that a check matching no unit is refused rather than passed, and (with `tools/ci-deploy-cluster.sh` and `tools/ci-ship-test-env.sh` run against stubs) that a run without a profile deploys once and sources no test environment |
| `review-pr-with-claude/render-review.py` | Renders the review comment posted on every fleet pull request, and the embedded JSON block that makes that comment the review's durable machine-readable copy |
| `review-pr-with-claude/extract-review-json.py` | Decides whether a review survives a truncated or malformed response. It rebuilds JSON the model did not finish writing, and repairs quotes the model left unescaped, so the boundary between "recovered the completed findings" and "invented a review" is worth pinning |
| `review-pr-with-claude/render-unparsed-review.py` | Posts model output to a pull request verbatim when no review could be recovered from it, so what is pinned is that it cannot escape its fence, fire a bot trigger, or overrun the comment size limit |
| `review-pr-with-claude/review-pr-with-claude.sh` | Launches the reviewer over an untrusted diff and tree. The test runs the shipped script against a stub `gh` and a stub `claude` and pins what the reviewer is given: only read tools, confined to the checkout, no GitHub token, and no Claude settings files or MCP servers. It also pins the step outputs a caller reads to tell a posted review from a green run that posted nothing, and the gate that decides whether to review at all: an earlier bot review, `force`, the turn budget, and the once-per-PR explanation, with a failed reviews or comments query posting nothing rather than reading as "none there" |
| `tools/publish-pr-review.sh` | Posts a review a fork's run could only stage, so the manifest it reads is contributor-controlled input rather than evidence. What is pinned is the refusals -- another repository, a body outside the bundle, a head the pull request never carried or that disagrees with the run's own, a head or marker that is not the shape it claims -- and that each of them posts nothing. The duplicate-review check is pinned too, because publishing one run twice is a second review nothing else would catch |
| `tools/review-delivery-mode.py` | Decides whether a review is staged for a publisher or posted inline, and an `artifact` given wrongly stages a review nobody reads and still goes green. The tests pin the refusals -- a stub watching another workflow, a name differing from ours by a single capital letter, a workflow named only in a comment, a `workflows:` key belonging to something other than the trigger, a trigger filtered by branch or watching another activity type, and a file at the stub path with no trigger at all, which is this repository's own copy of that path -- and the three that must *not* refuse: a listing lagging a stub that has just landed, a token without `actions: read`, and a trigger naming no activity types, whose GitHub default includes `completed` |
| `review-pr-with-claude/live-mention.py` | Decides whether a body would notify somebody if posted. The tests pin the fence tracking, both spellings of a defused mention, and the line and offset a refusal reports; exit 1 means a live mention and exit 2 means the guard could not read the body, and a body that is not UTF-8 is pinned as the second rather than the first |
| `tools/run_remote` | Its local branches word-split the command; quoting them silently kills the single-node path, which no CI run exercises |
| `tools/apt-get.sh`, `tools/apt-install.sh` | Every consumer's package installs go through them, and the retries only run on a held lock or a failing mirror, which no CI run arranges. A fake `apt-get` pins what is retried and what is returned at once, the recovery between attempts, the single deadline, and that an `update` which exits 0 having fetched nothing is retried |
| `tools/dnf.sh` | Consumers run it where a distro mirror can fail, which no CI run arranges. A fake `dnf` pins each wording that is retried, that metadata is discarded in between, that a package error or a failure inside the transaction is returned at once, and the single deadline |
| `tools/ansible-galaxy-retry.sh` | Wraps every collection install a smoke cluster deploy makes. The tests use a fake `ansible-galaxy` to pin that only network or server failures (5xx, 429, timeouts, resets, DNS) are retried, with the delay doubling each time, that a real or silent failure is not, that ansible-galaxy's own exit status reaches the caller, and that non-integer tuning is refused rather than looping |
| `tools/ci_log_checks.sh` | Gates a cluster run on its syslog, and carries the issue-5089 carve-out that exempts "told node not ready" when the node's `node_state` is `error`. What is pinned is the negative half: any other `node_state`, an entry with no `node_state`, a line with no extras at all, and every other once-stable pattern must still fail. The tests reach the script through prefixed path overrides, and assert the override took effect before anything else, because a silent fallback to the runner's own `/var/log/syslog` would make every other assertion mean something else |
| `tools/ci_log_checks_loki.sh` | The same gate against Loki, and the only exercise it gets before a canary, since it needs a live Loki and a cluster primary. `curl` is stubbed, so what is pinned is the LogQL it builds -- the flattened `extra_node_state` label, the `!=` that makes a wrong field name fail closed rather than silently exempt everything -- and which of the three time anchors each query runs from, because a once-stable check issued from the window start instead turns the gate red on ordinary startup churn with a query that still reads correctly |
| `tools/start-test-target.py` | The oVirt smoke test consumers copy onto an engine node; nothing here runs it against a real engine. The tests stub `ovirtsdk4` and pin that only the engine's 409 "no active Host in the Data Center" refusal is retried, with a new disk each attempt because the engine deletes the refused one, and that the retry gives up after its time bound |

The documentation gets `tests/test_documentation_links.py`, which
checks that every relative link resolves and that the two link
conventions hold: the top-level `README.md` absolute throughout, and no
relative link inside `docs/` escaping `docs/`. Both mirror consistency
audits in `shakenfist/development` that would otherwise report the
breakage a day later and against the repository rather than the change
that caused it. The reshuffle that moved most of `README.md` into
`docs/` rewrote every link pointing at the moved sections by hand,
which is the kind of edit this catches.

The workflows get one test file too, `tests/test_workflow_references.py`.
It checks that everything a workflow names actually exists: dispatch
targets, relative `uses:` references, the scripts under `tools/` that
`run:` steps invoke (including the executable bit, but only where the
script is the command word -- a path handed to `run_remote` names a
file on a cluster node, not on the runner), and the agreement between
the review-tracking exclusions in `ci.yml`, `canary.yml` and
`.pre-commit-config.yaml`.

It also pins the conditions whose loss is silent: that every lane
gated on `check_paths` keeps `!cancelled()` and tests `!= 'false'`
rather than `== 'true'`, that every self-hosted VM lane keeps its fork
guard, that `check_paths` acquires no checkout (the only reason its
missing guard is correct), and that the prune job refuses to run on
any ref but `main`. For `pr-bot-trigger` it runs the shipped confirm
and branch-name scripts, and holds each of the two reports that tell a
requester their request will not run to the step it follows, because
losing either brings back a reaction followed by nothing. It runs the
fork and permission checks too, with the environment their own `env:`
blocks give them, against a stub `gh` that answers the way the API
does, so that a fork, a deleted fork, a `read` or `triage`
collaborator and a failed API call are each refused, and `maintain`,
which the API reports as `write`, is accepted.
For the two review workflows it pins that every `claude-code` job is
held to same-repository pull requests, and one started by a comment to
a request `pr-bot-trigger` confirmed, through outputs the action
declares, that only `pr-re-review.yml`
forces a second review, that the re-review trigger ignores comments
from bots and from the `shakenfist-bot` account, that no checkout
there leaves the token in `.git/config`, that the re-review disables
git hooks straight after its checkout, and that it calls
`pr-review-ref` to resolve before the checkout and to confirm,
unconditionally and with what resolve validated, straight after the
hooks step.
`.vscode/review-scope.toml` is checked too --
every pattern in it must match a tracked file, and the two files its
exclude list leaves out with a reason each must stay out -- because a
typo there fails nothing and silently shrinks what gets reviewed.

The ansible playbooks get `tests/test_ansible_readiness.py`. It parses
every YAML file under `ansible/`, works out which plays create Shaken
Fist instances, and fails unless each is followed by a readiness play
that imports `tasks/wait-for-cloud-init.yml` and targets the hosts that
play added. It also checks that the gate still waits for both an
authenticated connection and cloud-init, that it runs no module on the
target -- which is what keeps it working on a guest whose Python is
older than Ansible will manage, see `docs/ansible.md` -- and that every
include path in the tree resolves. That invariant cannot be exercised
before merge -- the fabric is not available on a dev host, so a missing
gate first shows up as a flaky canary run days later -- and it has
already been broken once, when only one of twelve provisioning paths
grew the gate. See
[ansible.md](ansible.md) for the gate itself.

`tests/test_vip_reservation.py` guards the other ordering invariant in
those playbooks: the deployment VIP has to be reserved after the test
network is created and before the first address on it is allocated. It
reads the set of kerbside playbooks out of `setup-kerbside-environment`'s
topology switch rather than guessing from the tree, checks the ordering
in each, and compares the four copies of the address -- three playbooks
and the action's input default -- against each other and against the
netblock they are reserved on. Same reasoning as the readiness gate,
with a sharper edge: a collision is a one-in-253 draw, so a regression
presents as flake rather than as breakage. See
[ansible.md](ansible.md#the-deployment-vip).

`tests/test_proxmox_shell_validation.py` runs the Proxmox shell helpers
with hostile arguments -- a newline in a token id or a facts field, a
userinfo or a path in an API URL, a node address outside the playbook's
netblock -- with a fake `curl`, `git` and `sudo` first on `PATH`. Each
rejection must name its own guard, reach no fake and publish nothing.
The substrate lane only ever passes good values, so it would never
notice a guard that had stopped rejecting. The mint and the audit read
share their guards through `tools/proxmox-api-lib.sh`, and both suites
run the whole set against their own script, because a caller that
stopped calling the library would leave the other suite passing. The
fake `curl` answers the two endpoints separately, so a case can hand
the audit read PVE's `403 Permission check failed` and check that the
self-check stops there, before the mint. It also records the arguments
it was given and the `Authorization` header file it was handed, because
the flags the library assembles -- the proxy bypass, the pinned CA, the
timeout, the method -- change nothing a fake answers, so without that
record the refactor could have dropped any of them unnoticed.

Further cases cover the other direction, where the node is what
answers: a reason phrase or a body `message` reaches the job log, and a
runner reads a line beginning with `::` there as a command, so both are
flattened to one printable line, and the guest's run state and the vmid
it answered with are refused unless they are a word and a run of digits
respectively. That matters less than the input guards, because
an attacker able to choose those strings already holds the node and its
token, but it is the same injection a line later.

`tests/test_proxmox_install_tasks.py` pins the two install-play checks
whose worth depends entirely on what they look at, and which were both
written against PVE 9 and `debian:13` alone.
`tasks/proxmox/disable-enterprise-repos.yml` has to find a repository
definition whose *format* follows the PVE major, so its two `contains`
regexes are run -- with `find`'s own `re.match` semantics -- against
the lines `pve-manager` 8.4.21 and 9.3.1 actually ship, and against
`pve-no-subscription`, which must not match. `guest-resolver-check.yml`
has to ask the guest resolver for a name the node cannot answer out of
its own `/etc/hosts`, or a dnsmasq with no forwarders at all passes it;
the tests hold that second query, the assertion over it, and the
`add_host` that carries the fabric's name for the node into the install
play. See the guest resolver discussion in
[ansible.md](ansible.md#proxmox-node).

`tests/test_proxmox_console_account.py` pins the console account
`tasks/proxmox/api.yml` creates: the role holds exactly `VM.Audit` and
`VM.Console`, it is granted on `/vms` only, no stock PVE role is named,
the role does not take a name kerbside's own lane creates on the same
node, the token is privilege separated, and both the token and its user
are granted the role. It also renders the three Jinja expressions that
make a re-run converge -- the role correction, the revocation of an
earlier revision's grants, and the privsep repair -- against fixtures
standing in for what `pveum` reports, because an `and` that
short-circuits the wrong way or a `"0"` read as truthy fails only on a
real node. The lane cannot tell a narrow credential from a wide one,
since every call in it passes either way, so widening the role is
exactly the kind of change that lands unnoticed: that is how
`PVEVMUser` on `/vms` and `PVEAuditor` on `/` survived until
[#216](https://github.com/shakenfist/actions/issues/216). See
[ansible.md](ansible.md#proxmox-node).

Those are all cross-file references or silent-failure guards nothing
else validates -- actionlint checks a workflow's syntax, not whether
the file it dispatches is there -- and each one fails only when
somebody is depending on it.

`tools/clone_with_depends.py` is not covered: it needs a real
`GitPython` repository and CI environment variables, and its
`Depends on` parsing is the only pure part. It is also no longer called
from the deploy path.

## Whole-file human review

Separately from pull request review, the files in this repository are
worked through one at a time and reviewed whole, looking for the
inconsistencies that accumulate where no single change is wrong.
`REVIEWS.md` reports the current coverage and `.vscode/review-scope.toml`
decides what is in scope -- close to everything here, because this
repository's product *is* the YAML and the shell, and there is no
release to stage a mistake behind. The scope file records why each
exclusion is an exclusion.

Several include patterns cover files whose extension undersells them.
The two `.j2` files are the answer files kerbside's oVirt functional
tests render and hand to `engine-setup`, so they decide how its test
engine is configured. `review-schema.json` constrains what the
automated reviewer may post, and `.gitleaks.toml` decides what the
secret scan will not look at.
The `.cwd` file is a clingwrap gather bundle whose `shell` and
`shell_emitter` jobs run as root on every CI node on failure, with the
emitter's output read as further configuration. The one `.patch` is
not a vendored upstream diff: it is written here, and it points the
CentOS SIG repositories the oVirt CI nodes install from at
`vault.centos.org`, so it decides where those nodes fetch packages
from. `ansible/files/` is in scope as a directory rather than by
extension, because everything in it is copied verbatim onto a CI node
and acted on there -- cloud-init user-data, a netplan, an alloy log
shipper configuration, the gather bundle -- so a new file there is in
scope the moment it lands, not once somebody adds its extension. Two
files have no extension at all and are named outright:
`tools/run_remote` is the ssh harness that copies the remote-only
scripts to a node and runs them there, and `tools/mermaid-lint-exclude`
decides which markdown the diagram lint skips.

`REVIEWS.md` and the files under `.vscode/` are generated. Do not edit
them by hand; run the tooling instead:

```bash
tools/review-tracking.sh status   # coverage against HEAD, read only
tools/review-tracking.sh next     # open a random unreviewed file
tools/review-tracking.sh stamp    # record the files just reviewed
tools/review-tracking.sh prune    # drop marks made stale by a pull
```

In practice a contributor runs two of those: `prune` after a pull, and
`stamp` before committing review marks. The implementation is not in
this repository -- the wrapper execs
`scripts/review-tracking.py` from a `shakenfist/development` clone,
found next to this one, at `~/src/shakenfist/development`, or wherever
`SHAKENFIST_DEVELOPMENT` points. On `main` nobody runs `prune` by hand:
`prune-reviews.yml` does it after every push, as described above.

[shakenfist/development's `docs/code-review-tracking.md`](https://github.com/shakenfist/development/blob/main/docs/code-review-tracking.md)
is the canonical description, including how to verify the attestations.

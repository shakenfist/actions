# Architecture

This repository is the shared CI toolkit for the Shaken Fist ecosystem.
It ships no runnable product of its own: everything here exists to be
consumed by another repository's workflows.

For how this repository's *own* CI works, and why so little of it can be
tested before merge, see [docs/ci.md](docs/ci.md).

## The consumption model

Everything published here is resolved at runtime, by reference, from
another repository:

```yaml
uses: shakenfist/actions/.github/workflows/smoke-cluster.yml@main
uses: shakenfist/actions/build-smoke-cluster@main
```

Two properties follow, and almost every other design decision in this
repository is downstream of them.

**Every consumer pins `@main`.** There are no version tags and no
release process. A merge to `main` is therefore a deploy: the next
downstream CI run in any repository picks it up, with no staging step
in between. The default branch is `main` rather than the fleet's usual
`develop` for exactly this reason -- renaming it would break every
consumer simultaneously -- and the `default-branch-naming` audit carries
an explicit exception for it.

**References cannot be parameterised.** GitHub does not allow
expressions in `uses:`, so there is no way to point a consumer at a
branch of this repository for testing. Relative references
(`uses: ./build-smoke-cluster`) do work, but only when the calling
workflow lives here; called from another repository they resolve
against the *caller's* checkout. This is why `smoke-cluster.yml` names
its composite actions at `@main` even though it lives beside them, and
why changes to those actions are only integration-tested after they
land.

## What gets published

Two kinds of thing, distinguished by how a consumer invokes them.

**Composite actions** are single steps dropped into a consumer's job.
They inherit that job's runner, environment and token. Their inputs and
outputs are documented in [docs/actions.md](docs/actions.md), and
[docs/consuming.md](docs/consuming.md) covers wiring a repository up to
them.

| Action | Purpose |
|---|---|
| `setup-test-environment` | Checks out `actions`, `shakenfist`, `client-python` and `agent-python` side by side |
| `build-smoke-cluster` | Provisions test instances and deploys a Shaken Fist cluster onto them |
| `apt-install` | Installs apt packages, waiting for a held apt lock and retrying a failing mirror, and publishes the wrapper that does so |
| `dnf-wrapper` | Publishes the path of a dnf wrapper that retries a failing mirror, for use in a container or on another machine |
| `check-dist` | Fails when a built wheel ships a test package or another member that must not ship |
| `pr-bot-trigger` | Validates an `@shakenfist-bot` comment and the commenter's permissions |
| `pr-review-ref` | Resolves which commit a requested re-review checks out, and confirms the checkout is that commit |
| `require-ci-success` | Fails a release unless CI succeeded on the tagged commit, or on an ancestor that differs from it only by review marks |
| `review-pr-with-claude` | Runs the Claude Code reviewer and posts the result |
| `review-delivery-mode` | Says whether the calling repository has a live publisher watching this workflow, so a review is only staged where one would post it |
| `publish-pr-review` | Posts a review the reviewer staged as an artifact, from a run whose token may write |
| `setup-kerbside-environment` | Checks out the Kerbside-side repositories |
| `deploy-kolla-ansible` | Bootstraps and deploys Kolla-Ansible on a test VM |
| `deploy-proxmox-on-shakenfist` | Deploys a single-node Proxmox VE hypervisor, with a booted SPICE guest and an API token, in the runner's own namespace |
| `mermaid-lint` | Renders every mermaid diagram in the caller's tracked markdown and fails on any that does not parse |

**Reusable workflows** are invoked as whole jobs, and bring their own
runner. The caller grants the token scope: a reusable workflow's
`permissions:` block can only narrow what the calling job gives it.

| Workflow | Purpose |
|---|---|
| `smoke-cluster.yml` | The full deploy-and-test lane: cluster, test suite, log bundle |
| `pr-auto-review.yml` | The automated reviewer, gated on the caller's tests passing |
| `pr-review-publish.yml` | Posts a staged review, called by an adopter's `workflow_run` stub |
| `export-repo-config.yml` | Exports repository settings and rulesets, opens a PR on drift |
| `issue-link-check.yml` | Fails a pull request that will not close the issues it says it fixes |
| `mermaid-lint-adopter.yml` | Renders an adopter's diagrams, wrapping the `mermaid-lint` action in the job keys it cannot set |
| `ci.yml` | This repository's own pull request checks |
| `canary.yml` | This repository's post-merge integration check |
| `proxmox-substrate.yml` | Pre-merge and weekly check of `deploy-proxmox-on-shakenfist`, filing an issue on drift |
| `pr-retest.yml` | Re-runs `ci.yml` on a bot comment |
| `pr-re-review.yml` | Re-runs the reviewer, with `force`, on a bot comment |
| `prune-reviews.yml` | Drops review marks made stale by a push to main and commits the regenerated state back |
| `codeql-analysis.yml` | CodeQL over the workflows and the Python helpers |
| `mermaid-lint.yml` | Renders this repository's own diagrams, and is the only pre-merge test of the checker's container half |

The last eight are the exception to "nothing here runs for itself" --
they exist only for this repository and are not consumed downstream. The
two bot-triggered ones are the shared templates from
`shakenfist/development`, deployed here late: this repository ships the
review automation the fleet runs and did not run it on itself until
after #20 and #21 had both merged with their review fixes unlooked-at.

`prune-reviews.yml` is unlike the rest and worth singling out. It is
the only workflow here that holds a `contents: write` token, commits to
`main` without review, and runs code cloned from another repository --
`shakenfist/development`, at whatever its default branch holds when the
run starts. It also pushes as the `shakenfist-review-marks` GitHub
App, the default branch ruleset's bypass actor, from a key held in the
`review-marks` environment. That trust edge is deliberate and is
described in [docs/ci.md](docs/ci.md), but it is invisible from this
side, which is why it is named here rather than only there.

## How a smoke run flows

This is the load-bearing path, and the one worth understanding before
changing anything under `ansible/` or `build-smoke-cluster/`.

The central idea is that Shaken Fist's CI tests Shaken Fist by running
it inside itself. An existing, long-lived Shaken Fist cluster hosts the
test instances -- the "under-cloud" -- and a fresh cluster is then
deployed onto those instances and torn down with them.

```
caller repository (e.g. shakenfist/shakenfist)
  └── smoke-cluster.yml @main
        ├── setup-test-environment            checkouts, side by side
        ├── build-smoke-cluster
        │     ├── tools/install-collection.sh     collection onto the runner
        │     ├── ansible/ci-topology-<t>.yml     create under-cloud instances
        │     ├── MariaDB and Loki onto primary
        │     ├── tools/ci-make-inventory.py      topology facts -> inventory
        │     ├── tools/ci-apply-deploy-profile.py  optional caller profile -> inventory, vars, SQL
        │     ├── collection site.yml             deploy Shaken Fist (tools/ci-deploy-cluster.sh)
        │     ├── tools/ci-redeploy-check.py      optional: deploy again, require no unit restarted
        │     └── wait schedulable, import base image, export coordinates
        ├── stestr suite (or the ansible-modules suite)
        └── ansible/ci-gather-logs*.yml           bundle artifact
```

Component selection is worth being explicit about, because it is not
what the input names suggest. `setup-test-environment` checks out the
triggering repository at the triggering ref and every other repository
at its default branch. So a `client-python` pull request is tested
against a `develop` server, and vice versa; cross-repository changes
land in dependency order rather than being tested together. The
`component` and `component_ref` inputs to `smoke-cluster.yml` drive
concurrency grouping, logging and the artifact name -- **not** checkout
selection.

`ansible/ci-topology-*.yml` chooses the shape of the under-cloud:
`localhost` for the single-node smoke case, `slim-primary` and
`slim-tier` for multi-node. Each writes a JSON facts file which
`tools/ci-make-inventory.py` turns into the deploy inventory, so one
code path covers every node count.

## How review automation flows

Two entry points, sharing the machinery underneath, and a third
lane that posts what the first one could not.

```
caller CI (tests pass)                 human comment on a PR
  └── pr-auto-review.yml @main           └── pr-bot-trigger @main
        ├── review-delivery-mode @main         └── review-pr-with-claude @main
        │     └── review-delivery-mode.py          (with force set, posting
        │           is a publisher live here?       inline whatever is below)
        └── review-pr-with-claude @main
              ├── review-pr-with-claude.sh
              ├── extract-review-json.py  response -> JSON
              ├── render-review.py    JSON -> markdown
              └── render-unparsed-review.py   unrecoverable response -> comment
```

A fork pull request's run holds a read-only token, so its review is
staged as an artifact instead and a second run posts it. That run is
raised by the adopter against its own default branch, which is the only
place a `workflow_run` trigger may live.

A same-repository head is staged too, but only where that publisher is
live and watching the workflow the reviewer runs in -- `pr-auto-review.yml`
is called by every project in the fleet and can see no project's default
branch from its own tree, so it asks at run time rather than assuming.
Where the answer is no, the reviewer posts the review itself, as it has
all along. The comment-triggered lane on the right never stages: it runs
on `issue_comment`, whose token may write whoever opened the pull
request.

```
caller CI finishes (its review staged as pr-review-bundle)
  └── adopter's pr-review-publish.yml (workflow_run, default branch)
        └── pr-review-publish.yml @main       (write-scoped, no checkout)
              └── publish-pr-review @main
                    ├── the Actions API    was a bundle staged?
                    ├── download-artifact  the bundle, not the fork's code
                    └── tools/publish-pr-review.sh   validate, then post
                          └── live-mention.py   assert no mention is live
```

A large diff is the case this chain is shaped around. The turn budget
scales with the diff size, the prompt asks for prioritised output above
a threshold, and a response cut off mid-JSON is salvaged down to the
findings that completed and posted with the truncation declared -- but
only where the response could actually have been cut off, which the
fences say. What is left over -- the reviewer erroring, or output that
finished and still holds no recoverable review -- fails the job,
because that is this repository being broken rather than the pull
request being large. Where there is a response to post, it goes to the
pull request as it came so its findings are not lost with it.
[docs/actions.md](docs/actions.md) has the full table of outcomes.

A review is gated three ways: the caller's `needs:` list (tests passed),
a check that the last commit is not the bot's, and a check inside
`review-pr-with-claude` that the bot has not already reviewed this pull
request. Only the bot-triggered path sets `force`, so a human asking is
the sole way to get a second review -- which is why a repository without
`pr-re-review.yml` deployed reviews each pull request exactly once and
never sees the fixes.

A pull request's diff and tree are untrusted input, so the reviewer
runs Claude Code in its restricted mode with only the read tools (Read,
Grep, Glob), confined to the checkout, and without the job's GitHub
token in its environment; everything that talks to GitHub happens in
`review-pr-with-claude.sh` around it. It loads no Claude settings files
or MCP servers at all -- not the pull request's, and not the user
settings in the home directory of the shared, long-lived runner, which
any other job on the pool could have written. The job still
holds a write-capable token, so a fork's pull request is reviewed only
where the caller passed `allow_external` and a maintainer has labelled
it `external-review-ok`, which is read live from the API rather than
from the event. A fork's run holds a read-only token whatever the
caller grants, so that review cannot be posted from the job that
renders it: it is staged as an artifact, and `pr-review-publish.yml`
posts it from a run the repository raises against its own default
branch.

The review data structure is shared, not ad hoc:
`review-pr-with-claude/review-schema.json` defines it and constrains
what the reviewer may emit, and `render-review.py` embeds it in a
collapsed block in the posted comment. That block is the review's only
durable machine-readable form once the run's artifacts expire. Its one
consumer was the retired comment addresser, so it currently has none.
It is kept deliberately on that basis -- as the durable copy, not as
groundwork for a reader that is coming. Dropping it would change the
shared reviewer's output for every repository at once, which is a
fleet-wide decision rather than one to make from here.

## Supporting material

`ansible/` holds the CI playbooks: topology provisioning, log gathering
(both filesystem and Loki), node health checks, and the Kerbside
instance lifecycle.

`tools/` holds helper scripts. Some run on the CI runner
(`ci-make-inventory.py`, `install-collection.sh`, `clone_with_depends.py`),
and some are copied to and executed on cluster nodes, over ssh via
`tools/run_remote` (`ci_drain_check.sh`, `ci_log_checks*.sh`) or by an
Ansible play (`ci_node_checks.sh`, from `ansible/ci-node-checks.yml`).
A few are inherited from the `shakenfist` repository and are not
called from anywhere here.

`etc/` holds oVirt answer file templates and patches used by the
Kerbside interoperability lane.

`tests/` holds unit tests for the Python helpers, and `docs/` holds the
prose documentation this file indexes.

## Why it is shaped this way

The repository is a library rather than a service, so it has no
`pyproject.toml`, no packaging and no release workflow; the
`pyproject-usage` and `release-process` audits treat it as a non-Python
project deliberately. Its Python exists to be executed in place by a
workflow step, not imported.

Composite actions cannot carry `timeout-minutes` on their own steps, so
every consumer is expected to put a timeout on the step that uses them.
This is a GitHub limitation rather than a choice, and it is why the
examples in [docs/actions.md](docs/actions.md) all carry timeouts.

The split between `build-smoke-cluster` (a composite action) and
`smoke-cluster.yml` (a reusable workflow wrapping it) exists so that a
repository with its own test content can get a live cluster inside its
own job, while repositories that just want the standard suite can call
the workflow and pass a few inputs.

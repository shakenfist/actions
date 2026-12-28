# Working in this repository

Shared CI actions and workflows for the Shaken Fist ecosystem. Read
[ARCHITECTURE.md](ARCHITECTURE.md) for what the components are and how a
CI run flows through them; this file is what you cannot infer by reading
the code.

## The one thing to understand first

**A merge to `main` is a deploy to every repository in the fleet.**

Consumers pin `@main` -- there are no tags and no release process -- so
the next CI run in any Shaken Fist repository picks up whatever landed
here, immediately, with nothing in between. There is no staging step and
no gradual rollout.

Two consequences for how you should work:

* **Prefer additive changes.** Removing or renaming an input, an output
  or a group name breaks consumers that have not been updated yet, and
  they will fail on a branch nobody touched. `ci-make-inventory.py`
  emitting both `database_node` and the legacy `etcd_master` group is
  the pattern: add the new thing, keep the old one for a release cycle,
  remove it once every consumer branch has moved.
* **Assume you cannot test it before merge.** See below.

## What you can and cannot verify before merging

You cannot integration-test a composite action change on a pull request.
`uses:` does not accept an expression, so nothing can be pointed at your
branch; a downstream run against your branch still pulls
`build-smoke-cluster@main`, the version already on main. This is a
GitHub limitation, not an oversight, and it is written up in
[docs/ci.md](docs/ci.md).

That still holds for every action whose files come from the caller's
checkout. An action that resolves its own files through
`github.action_path` can be exercised at the pull request's version by
a relative `uses:` here, but only where a workflow does so:
`deploy-proxmox-on-shakenfist` is (see "Path-filtered lane --
`proxmox-substrate.yml`" in [docs/ci.md](docs/ci.md)) and so is
`mermaid-lint` (see "Path-filtered lane -- `mermaid-lint.yml`"), and
`ci.yml` installs its own packages through `./apt-install`,
while `review-pr-with-claude`, `pr-review-ref`, `require-ci-success`,
`review-delivery-mode` and `check-dist` are not. Those five are covered
before merge only by `tests/test_review_pr_with_claude.py`,
`tests/test_pr_review_ref.py`, `tests/test_require_ci_success.py`,
`tests/test_review_delivery_mode.py` and `tests/test_check_dist.py`
respectively. `dnf-wrapper` is likewise covered only by
`tests/test_dnf_wrapper.py`.

A unit test is not a substitute where the action's work happens in a
container or on a cluster. `tests/test_mermaid_lint.py` stubs docker,
so it decides everything up to the `docker run` and nothing after it;
`mermaid-lint.yml` is what reaches the rest, and it needs a diagram in
the tree to do so (`tests/fixtures/mermaid/valid.md`) plus a broken
one to reach the failure path (`tests/fixtures/mermaid/broken.md`,
excluded from the tree walk and linted by name). If you are changing
the half of a script that only a real container runs, check whether
anything actually runs it before trusting a green suite.

What you can do:

* `pre-commit run --all-files` -- actionlint, shellcheck, flake8,
  skillsaw, the source size ratchet and hygiene hooks. Run this before
  proposing a commit.
* `python3 -m unittest discover -s tests -t .` -- the Python helpers.
* `tools/gitleaks-scan.sh` -- needs `gitleaks` and a full clone.
* [PUSH-AUDIT.md](PUSH-AUDIT.md) -- the pre-push audit, which wraps
  the three above and adds the judgement checks a lint cannot make.
  Run it before pushing any change to an action, a workflow or a
  script, and run it for a plan's push-audit phase when the phase
  landed here.

What catches the rest: `canary.yml` runs a real smoke cluster on every
push to `main` and files a `canary`-labelled issue when it fails,
closing it again when a later canary passes. If you land something that
breaks the deploy, that is where it surfaces, and it is the whole
fleet's problem until it is fixed or reverted. An open `canary` issue
therefore means main is broken now, not that it once was
([docs/ci.md](docs/ci.md), "Post-merge lane").

## Traps

**Never write a bot trigger phrase in a comment you are posting.**
`pr-retest.yml` and `pr-re-review.yml` both match with `contains()` over
the whole comment body, so the phrase fires from inside backticks,
inside a quote, or inside a sentence explaining what not to do -- each
one booking a scarce runner. Describe them or break them up instead. The
phrases are listed in [docs/ci.md](docs/ci.md).

**A pull request is reviewed once unless somebody asks again.** The
automatic review in `ci.yml` does not set `force`, and
`review-pr-with-claude` skips a pull request the bot has already
reviewed. After you push a round of fixes, comment asking the bot to
re-review, or nothing looks at them. The exception is a pull request
from a fork, which `pr-auto-review.yml` reviews per head, because
nobody who may use that trigger is in its loop
([docs/consuming.md](docs/consuming.md), "Reviewing a contribution
from outside the project").

**A green `Automated reviewer` job does not mean the PR was reviewed.**
It means the reviewer reached a known endpoint: a diff too large to
fetch, a turn budget that ran out, a response cut off before it said
anything, or a review it actually posted are all green. On an inline
delivery every one of those but the last explains itself in a comment
on the pull request. Where the review is staged instead, none
of them does: the review and each explanation go to the run's
`pr-review-bundle` artifact and the pull request is untouched until the
publisher runs. Which of the two you get is not something you can read
off the pull request. A fork always stages; a same-repository head
stages wherever that repository has a live publisher watching this
workflow, which `review-delivery-mode` decides per run. Read the job
summary, which says which happened, rather than inferring it from the
head. The outcomes are tabulated in
[docs/actions.md](docs/actions.md).

**Do not "fix" the `@main` pins inside `smoke-cluster.yml`.** They look
wrong -- the composite actions are right there in the same repository --
but a relative reference inside a reusable workflow resolves against the
*caller's* checkout, so it would break every consumer. The pins are
correct and deliberate.

**Relative references are correct in `ci.yml` and `canary.yml`.** Those
run only for this repository, so `./` resolves here. That is the point:
it lets this repository's own CI test the pull request's version.

**Composite action steps cannot carry `timeout-minutes`.** Put the
timeout on the consumer's step that uses the action, as the examples in
[docs/actions.md](docs/actions.md) do.

**Every literal runner label must be listed in
`.github/actionlint.yaml`,** or actionlint fails the lint job. A label
built by an expression is not literal, so actionlint skips it and it
cannot be registered -- see the bound-runner trap below for the one
label here in that position. Static runners are `[self-hosted, static]`
*exactly* -- adding a size or an OS label there asks for a runner that
does not exist, and the job waits forever without being scheduled.

**A `vm` runs-on must also name a size** (`xs`/`s`/`m`/`l`/`xl`, or
`s-cloud`/`s-cluster`). This is
the opposite rule to the static one above, and the failure is quieter: the
conductor matches the size out of the labels, and when it finds none it
falls back to the first entry in `CI_SIZES` -- `xs`, one vCPU and 2048 MB
-- rather than leaving the job unconstrained. An omitted size is therefore
a silent downgrade to the smallest runner, not a free choice, and nothing
in this repository shows it. Any job which builds wheels or drives an
ansible deploy from the runner needs at least `s`. See
[shakenfist/shakenfist#3696](https://github.com/shakenfist/shakenfist/issues/3696).
A job that builds a cloud on `s` names `s-cloud` (one node) or `s-cluster`
(several) in place of `s`, never alongside it and always in lower case; see
"Runner sizes for jobs that build a cloud" in
[docs/consuming.md](docs/consuming.md). A new size token goes into the
conductor's `CI_SIZES` (shakenfist/private-ci, deployed first) and into
`.github/actionlint.yaml` before any workflow here uses it.

**A job bound to its own runner is the exception to both rules above,**
and `smoke-cluster.yml` is this repository's one example. It names
`bound-<image>`, `bound-<size>` and a `bind-` token unique per run,
attempt and call site, and *nothing* else beyond `self-hosted` -- no
`vm`, no plain image, no plain size. That is the point of the `bound-`
prefix: GitHub gives a job to any runner whose labels are a superset of
the job's, so a runner advertising a plain label could be taken by one
of the fleet's many `[self-hosted, debian-13, s]` jobs. The static
`bound-*` labels still go in `.github/actionlint.yaml`; the `bind-`
element is an expression, which actionlint does not validate, so it has
no entry and no lint can see it. The conductor side ships first here
too: a bound job whose conductor does not know the form gets no runner
at all and waits for GitHub's 24 hour cancellation. The reasoning is in
"Runner sizes for jobs that build a cloud" in
[docs/consuming.md](docs/consuming.md) and, in full, in
shakenfist/private-ci `docs/capacity-claims.md`.

**Reusable workflows here declare the secrets they read; callers never
use `secrets: inherit`.** Callers run them at `@main`, so an inherit
hands every secret the calling repository holds to whatever lands here
next. A workflow that needs a secret declares it under
`on.workflow_call.secrets` and callers pass it by name; none reads one
today. Do not write `inherit` into a usage example either -- callers
copy them. For `pr-auto-review.yml`, keep the `permissions:` block:
removing *that* does break the reviewer.

**Never print a whole `hostvars` entry.** `hostvars['host']` includes
every extra var, so `debug: msg: "{{hostvars['imagerebuild']}}"` prints
any secret the conductor passed in (the GitLab testdata token, for one)
into a build log whose tail the conductor files as a public issue when
the build fails. Name the fields you want instead; piping the whole
entry through `to_nice_json` is the same leak.
`tests/test_ansible_log_hygiene.py` checks every task under `ansible/`
whose arguments reach the log (`debug`, `fail`, `assert`, `shell`,
`command`, `raw` and `set_stats`).

**`assert` templates its `success_msg` even when it fails.** Every
argument is finalized before a condition is evaluated, so a
`success_msg` built from a variable the assertion is about -- a lookup
whose key the condition is checking for -- raises an undefined error on
the failing path and the `fail_msg` never prints. Default such a
reference, or leave it out of the message. See *Which Proxmox* in
[docs/ansible.md](docs/ansible.md#proxmox-node) for the case that cost
this.

**Some `tools/` scripts only ever run on a remote cluster node,** copied
there and executed over ssh by `tools/run_remote`. They cannot be
exercised locally or in CI, so changes to them are effectively untested
until the canary runs. Be correspondingly careful. The exceptions are
`ci_log_checks.sh`, `ci_log_checks_loki.sh` and `ci_node_checks.sh`,
which have unit tests under `tests/` that run them against fixtures or a
stubbed `curl`; adding a test seam to one of the others is usually
cheaper than waiting for a canary.

**A script with no caller in this repository is usually still live.**
Consumers check this repository out as `actions/` and run scripts
straight out of it -- `shakenfist`'s `code-formatting.yml` calls
`${GITHUB_WORKSPACE}/actions/tools/ci_code_formatting.sh`, its
`sync-external-docs.yml` calls `ci_sync_docs.sh`, and kerbside's
functional tests copy the `ovirt-*.sh` scripts to a node and run them
there. Grepping this repository alone will tell you those are dead.
Grep the fleet before deleting or changing the interface of anything
under `tools/`.

## Conventions

**This is not a Python project.** There is no `pyproject.toml`, no tox
and no packaging, and the consistency audits are configured to expect
none. Do not add them. The Python here is executed in place by workflow
steps.

Tests are plain `unittest`, in `tests/`, loaded by path via
`tests/helpers.py` because the scripts they cover have hyphens in their
names and cannot be imported normally. Run them from the repository
root.

**Python style:** single quotes except in docstrings, which use triple
double quotes; never triple single quotes; wrap at 120 columns; no
trailing whitespace.

**Shell:** shellcheck is gated at `error` severity, not because warnings
are acceptable but because 31 pre-existing ones have not been worked
through. Do not add new findings at any level. Where an unquoted
expansion is genuinely intended, say so with a targeted
`# shellcheck disable=` and a comment explaining why.

**Workflows:** every workflow needs a top-level `permissions:` block,
set to the minimum it actually uses. Do not write more than about five
lines of shell inline in a workflow step -- put it in a script under
`tools/` and call it, so it can be run and tested outside CI.

**Documentation:** user-visible changes are documented in `docs/`.
`README.md` is a pitch, not a manual -- add new detail to `docs/` and
link to it. Update this file only when a *convention* changes, and
`ARCHITECTURE.md` only when the *shape of the system* changes.

**Source and comment size:** a source file over 1,500 lines has a line
count in `tools/source-size-baseline`, and a file with a comment block
over 15 lines -- workflows and YAML included -- has an entry in
`tools/comment-block-baseline` as `<total> <longest> <path>`. A length
entry has 5% headroom (truncated): the pre-commit ratchet notes growth
inside it and fails past it. A comment entry has none: either number
rising fails. A file with no entry fails when it crosses either
threshold. Raising or adding an entry is allowed and is the point: do
it in the same change, and say in the pull request description why the
file should grow rather than split, or the block stay that long. See
[docs/ci.md](docs/ci.md#the-source-size-ratchet).

**Review marks:** `REVIEWS.md` and everything under `.vscode/` except
`review-scope.toml` is generated by `tools/review-tracking.sh`. Never
edit them by hand -- the next regeneration discards the edit.

**Documentation links** follow two rules that pull against "just use
relative links", and both are enforced by
`tests/test_documentation_links.py`. Every link in the top-level
`README.md` must be **absolute**: it is rendered off the landing page,
where a relative target resolves against the wrong base. A relative
link inside `docs/` must **stay inside** `docs/`; anything pointing
above it must be absolute, because `docs/` is republished on
shakenfist.com without the tree above it, so an escaping link renders
correctly on GitHub and 404s there.

## Where to look

| Question | File |
|---|---|
| How does this repository's own CI work, and what is deliberately not linted? | [docs/ci.md](docs/ci.md) |
| What is `REVIEWS.md`, and how do I record a review? | [docs/ci.md](docs/ci.md) |
| What are the components and how does a run flow? | [ARCHITECTURE.md](ARCHITECTURE.md) |
| How do I consume these actions from my repository? | [docs/consuming.md](docs/consuming.md) |
| What inputs and outputs does an action have? | [docs/actions.md](docs/actions.md) |
| What do I check before pushing? | [PUSH-AUDIT.md](PUSH-AUDIT.md) |
| How is a pull request from outside the project reviewed and merged? | [MERGE-TEMPLATE.md](MERGE-TEMPLATE.md) |
| What shape must a review JSON take? | `review-pr-with-claude/review-schema.json` |

Fleet-wide conventions, and the consistency audits that check them, live
in the `shakenfist/development` repository. If an audit issue filed
against this repository looks wrong, the check itself may be at fault --
fix it there rather than working around it here.

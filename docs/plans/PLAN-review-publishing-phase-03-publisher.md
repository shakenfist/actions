# Phase 3: the publisher workflow

Phase 3 of [PLAN-review-publishing.md](PLAN-review-publishing.md). It
builds the half that posts: a script that takes a staged bundle and
turns it into a review or a comment, the composite action that carries
that script to a runner, the reusable workflow that runs it with a
write-scoped token, and the adopter stub that triggers it.

**Planning effort:** high. **Review effort:** high. This phase decides
what the publisher trusts, and it is the first thing in the plan that
posts to a pull request with a token a contributor's branch can
influence.

## Scope

In scope:

* `tools/publish-pr-review.sh` and its tests.
* `publish-pr-review/action.yml`, the composite action that brings the
  script to a runner.
* `.github/workflows/pr-review-publish.yml`, the reusable workflow.
* `templates/ci-review-automation/pr-review-publish.yml` in
  shakenfist/development, as a separate pull request against that
  repository.
* The reference documentation for all four.

Out of scope, and each belongs to a named later phase:

* Flipping any adopter's `delivery` to `artifact` for pull requests
  that are not from a fork -- phase 4, and only after a stub is live on
  that repository's default branch.
* The fleet rollout to the other adopters -- phase 5.
* Retiring the interim's "until a publisher is live" sentences in
  `docs/consuming.md` and `AGENTS.md` -- phase 6. Phase 3 adds what the
  publisher is and how to adopt it; it does not rewrite the claims
  phase 2 made true, because they stay true for every repository whose
  stub has not landed.
* Changing the `inline` default or removing that path -- D2 puts both
  outside this plan.

## What the survey found

Read on 2026-12-23 against shakenfist/actions `main` at `4fdaf90`,
shakenfist/development `main` at `1083407` and shakenfist/shakenfist
`develop` at `d9b374f14a`. Line numbers are at those shas. The survey
ran as a sub-agent; the verdicts below were re-checked here before
anything was written down, and two of its findings did not survive that
check.

1. **Nothing of this phase exists.** `tools/publish-pr-review.sh`,
   `tests/test_publish_pr_review.py` and
   `.github/workflows/pr-review-publish.yml` are all absent, and no
   workflow in the repository triggers on `workflow_run` -- the only
   matches are the `workflow_runs` API field in
   `tools/require-ci-success.py`. Neither phase 1 nor phase 2 shipped
   any part of this phase's scope.

2. **The bundle contract matches D3 exactly.** `stage_bundle()`
   (`review-pr-with-claude/review-pr-with-claude.sh:137-172`) writes
   `schema: 1`, `kind`, `repository`, `pr_number`, `head_sha` and
   `body_file: "body.md"`, dropping `reason` and `marker` when empty,
   and the artifact holds `body.md` and `bundle.json` at its root.
   `kind=review` is staged with neither reason nor marker;
   `review_unavailable()` stages a `comment` with both;
   `post_unparsed_review()` stages a `comment` with a reason and **no
   marker**, so the publisher must not require one for a `comment`.

3. **A reusable workflow cannot reach `tools/` while checking out
   nothing.** Step 3c as previously briefed said the workflow "checks
   out nothing" while 3a put the script under `tools/`. A
   `workflow_call` job runs in the caller's repository context, so
   `actions/checkout` there fetches the adopter, not this repository.
   The repository already answers this seven times:
   `mermaid-lint/action.yml:48`, `check-dist/action.yml:46`,
   `require-ci-success/action.yml:54`, `pr-review-ref/action.yml:79,92`
   and three steps of `deploy-proxmox-on-shakenfist/action.yml` all run
   `${GITHUB_ACTION_PATH}/../tools/...` from a composite action. D12
   takes that route. `test_every_job_running_a_tools_script_checks_out_the_repository`
   (`tests/test_workflow_references.py:708-772`) would not have caught
   the gap: it passes for any job carrying any `uses:` step.

4. **The already-reviewed gate keys on `commit_id`, which `gh pr
   review` does not let the caller set.** The gate
   (`review-pr-with-claude.sh:585-591`) selects bot reviews where
   `.commit_id == "${head_sha}"`, and that `head_sha` is the script's
   own, read from `gh pr view --json headRefOid` at line 442 -- the
   current head, not the one the bundle recorded. `gh pr review` stamps
   whatever the head is when it posts. So publishing a bundle after the
   head has moved would mark the **new** head reviewed and suppress the
   review of a commit nothing has read. D13 posts through the REST
   endpoint with an explicit `commit_id` instead.

5. **The live-mention guard needs a definition, not a grep.** D11 is
   accurate as written and needed no correction: it already records
   that `render-review.py` breaks every mention including ones inside
   code, and that `render-unparsed-review.py` fences the response and
   breaks only the bot's own mention
   (`render-unparsed-review.py:65-66`). The hazard is in the brief
   rather than the decision. A guard implemented as a grep for a raw
   `@` would refuse every `comment` bundle from
   `post_unparsed_review()` whose fenced model text quotes a mention --
   which is a body GitHub will not linkify and the reviewer
   deliberately posts today. D14 settles what "live" means.

6. **D4's trust premise is half false, and the half that fails is the
   one the decision rests on.** Its claim that no fork-controlled
   *code* executes in the producing job is true: Claude Code is given
   Read, Grep and Glob confined to the checkout, no shell and no token.
   But on a fork's `pull_request` run the workflow definition itself
   comes from the contributor's merge ref, so a contributor can add a
   step that overwrites the bundle, or upload their own
   `pr-review-bundle`, with any `pr_number`, `marker` or body they
   choose. The only brake is a maintainer approving the run. The
   publisher is therefore a trust boundary for the manifest even though
   it is not one for code, and D15 binds the bundle to the run that
   produced it.

7. **Renumbering damage from phase 2's insertion**, all corrected in
   the planning commit: the old step table cited "(Q1)" for the
   head-moved case when Open questions records none outstanding and the
   decision is D4; an execution note said "steps 3b and 3c carry it" of
   the marker check, which under this phase's table is 3a and 3c; and
   another said the step table "carries a note so 3a is not briefed as
   written", which it did not. The Situation's stale line numbers are
   **not** a finding: it states that its line numbers are as at
   `328ba0b`, so they are a dated reading rather than a false claim.

8. **Size limits are close on one file.**
   `tests/test_workflow_references.py` is 1,817 lines and baselined at
   exactly that in `tools/source-size-baseline`, so any growth needs
   the baseline raised by hand and a sentence in the pull request
   description. `tests/test_review_pr_with_claude.py` is 1,460, forty
   under the 1,500 threshold. A new `tests/test_publish_pr_review.py`
   starts fresh and is the right home for this phase's tests. The
   comment-block cap is 15 lines
   (`tools/source-size-ratchet.py:139`), and blank lines do not break a
   block.

9. **The template's byte-identical convention bends, and has already
   bent once.** `templates/ci-review-automation/README.md:3-6` says
   its files copy with no modifications, but `RETEST_WORKFLOW`
   (`README.md:24-55`) is an existing precedent for a per-repository
   substitution. A `workflow_run` trigger's `workflows:` list cannot be
   an expression, so the stub must name the adopter's CI workflow
   literally. The stub follows `RETEST_WORKFLOW`'s precedent rather
   than inventing one.

10. **Twenty-two repositories call `pr-auto-review.yml@main`**, and
    this repository reviews itself through its own copy
    (`ci.yml:227`). Only shakenfist/shakenfist passes
    `allow_external: true`
    (`.github/workflows/functional-tests.yml:735`), which is why phase
    4 adopts there first. Phase 5 enumerates the rest from the fleet.

The one precedent worth reading before writing 3d is
shakenfist/shakenfist's `.github/workflows/merge-failure-triage.yml`:
its trigger (`:87-91`), its `actions: read` block and the comment
explaining why naming one scope zeroes the others (`:125-133`), its
`workflow_run.event` gate (`:152-157`) and its
`github.event.workflow_run.id || inputs.run_id` pattern (`:138`,
`:168`). It differs in one way that matters: it filters on
`branches: ['gh-readonly-queue/**']`, which the stub must not do.

## Decisions

D12 to D15 are recorded in the master plan's Decisions section with
D1 to D11, so the series stays in one place. In summary:

* **D12** -- the script reaches a runner as a composite action.
* **D13** -- a `review` is posted through the REST endpoint with an
  explicit `commit_id`.
* **D14** -- the mention guard refuses only a mention GitHub would
  linkify, and shares the renderer's definition of one.
* **D15** -- the publisher binds the bundle to the producing run, and
  D4's trust claim is corrected rather than dropped.

## Step plan

| Step | Effort | Model | Isolation | Brief for sub-agent |
|------|--------|-------|-----------|---------------------|
| 3a | high | opus | none | **The script.** Write `tools/publish-pr-review.sh`, taking the bundle directory as `$1` (or `BUNDLE_DIR`). Absent directory or absent `bundle.json` means exit 0 having said so in `GITHUB_STEP_SUMMARY` (D7). Validate per D4 as corrected by D15: `schema` is 1, `kind` is `review` or `comment`, `repository` equals `GITHUB_REPOSITORY`, `body_file` resolves inside the bundle directory and is non-empty and at most 65,536 characters, `pr_number` is a positive integer resolving to a pull request in this repository, and -- the D15 binding -- the manifest's `head_sha` equals `EVENT_HEAD_SHA` when both are non-empty, and is among the pull request's commits (`gh api --paginate "repos/${GITHUB_REPOSITORY}/pulls/N/commits"` -- gh's `{owner}/{repo}` placeholder runs `git` and cannot resolve in a job that checks nothing out). A sha in the pull request but no longer its head warns and still posts (D4); a sha absent from it refuses. An empty manifest `head_sha` is "unknown" and skips both checks, not a mismatch. Post a `review` with `jq -n --rawfile body ... | gh api "repos/${GITHUB_REPOSITORY}/pulls/N/reviews" --method POST --input -` per D13, which keeps a 64KB body off the command line and lets one expression omit `commit_id` when the manifest's sha is empty, omitting `commit_id` when the manifest's is empty; post a `comment` with `gh pr comment --body-file`. For a `comment` carrying a `marker`, first read the pull request's comments for it and post nothing if a copy is there; a `comment` with no marker is never deduplicated, which matches `post_unparsed_review()` today. A comment query that fails posts nothing, matching `review_unavailable()`'s reasoning that every retry would otherwise post again. Never interpolate the body into a command line, and execute nothing from the bundle. shellcheck is gated at `error` and no new findings at any level are acceptable (`AGENTS.md`). Scripts in CI steps are forbidden by `CLAUDE.md`, which is why this is a script and not inline YAML. Commit subject: `tools: publish a staged pull request review.` |
| 3b | high | opus | none | **The mention guard.** Write `review-pr-with-claude/live-mention.py` (or extend `render-review.py` with a `--check` mode if that reads better -- decide and say which, it is the one open shape in this phase) implementing D14: it reads a body on stdin and exits non-zero naming the offender if the body carries a mention GitHub would linkify. Reuse `render-review.py`'s own `MENTION` regex (`:87-88`) rather than writing a second one, treat a `@` already followed by U+200B as broken, and skip spans inside fenced code blocks, matching the fence rule `render-unparsed-review.py` applies when it writes them. `tools/publish-pr-review.sh` calls it before posting and refuses on a non-zero exit, per D11: this is a guard on a property the renderer owns, so a trip means a rendering path changed and wants a human, not a silent repair. Tests go in the same step, covering at least: a broken mention passes, a raw mention outside a fence fails, the same mention inside a fence passes, an email address is not a mention, and a character-reference mention fails. Commit subject: `reviewer: refuse a body with a live mention.` |
| 3c | high | opus | none | **The tests.** `tests/test_publish_pr_review.py`, driving the script against a stub `gh` in the harness style of `tests/test_review_pr_with_claude.py` (see `FAKE_GH` at `:46` and the `FAKE_GH_LOG` / `FAKE_GH_POSTED` recording at `:124-125`). Cover: a `review` bundle posts a review through the reviews endpoint carrying the manifest's `commit_id` and posts no comment; a `comment` bundle the reverse; a missing bundle directory and a missing manifest each exit 0 and post nothing; a manifest naming another repository, an unknown `schema`, an unknown `kind`, an empty body and an oversized body each exit non-zero and post nothing; a `head_sha` that is not the current head but is in the pull request warns and still posts (D4); a `head_sha` absent from the pull request refuses (D15); a `head_sha` disagreeing with `EVENT_HEAD_SHA` refuses (D15); an empty `head_sha` skips both and posts; a `comment` whose marker is already on the pull request posts nothing; a `comment` whose marker query fails posts nothing; a `comment` with no marker posts without a marker query. Mutation-check every validation assertion -- break each check in turn, confirm the right test fails, keep the script under this session's scratchpad and report the count. Commit subject: `tests: the review publisher.` |
| 3d | high | opus | none | **The action and the workflow.** Two files. `publish-pr-review/action.yml`, a composite action taking `run-id`, `github-token` and `event-head-sha`: it downloads with `actions/download-artifact@9000827ccba6bdab643e8b6fd33ac0654aef8333 # v8` passing `run-id`, `github-token` and `name: pr-review-bundle`, then runs `"${GITHUB_ACTION_PATH}/../tools/publish-pr-review.sh"` exactly as `pr-review-ref/action.yml:79` runs its script (D12). Pass it `GITHUB_REPOSITORY`, `GH_TOKEN` and `EVENT_HEAD_SHA` in the step's `env:`; do not assume gh can resolve `{owner}/{repo}`, which it cannot without a checkout. Composite steps take no `timeout-minutes` (`AGENTS.md`); do not add one. Then `.github/workflows/pr-review-publish.yml`, a `workflow_call` reusable workflow taking `run_id` and `event_head_sha`: `runs-on: [self-hosted, static]`, `timeout-minutes: 10`, `concurrency` on the run id with `cancel-in-progress: false`, and `permissions:` naming `actions: read`, `contents: read`, `pull-requests: write` and `issues: write` -- `actions: read` is not optional, because naming any scope sets every unnamed one to none and the download is an Actions API read, which shakenfist/shakenfist's `merge-failure-triage.yml:125-133` already documents. It checks out nothing, which is true only because of D12. `tests/test_workflow_references.py:1805` requires a top-level `permissions:` on every workflow. Write the header comment to say why `workflow_run` and not a job in the producing run: the fork token downgrade and the error it produces. Keep that comment and the permissions rationale inside fifteen lines or add a `tools/comment-block-baseline` entry and justify the length in the pull request description; blank lines do not break a block. Document both in `docs/actions.md` and `docs/consuming.md`, without touching the "until a publisher is live" sentences, which are phase 6's. Commit subject: `publish the automated review from a write-scoped workflow.` |
| 3e | medium | sonnet | none | **The adopter stub, as a template.** In shakenfist/development, `templates/ci-review-automation/pr-review-publish.yml`: a `workflow_run` trigger naming the adopter's CI workflow, `types: [completed]`, and **no** `branches:` filter -- a fork's head branch is named whatever the contributor chose -- with `github.event.workflow_run.event == 'pull_request'` in the job `if:` instead. Add a `workflow_dispatch` with a `run_id` input, which is the only way to exercise the lane before it is on a default branch. It calls `shakenfist/actions/.github/workflows/pr-review-publish.yml@main`, passing `github.event.workflow_run.id || inputs.run_id` and `github.event.workflow_run.head_sha`, and grants the four scopes the reusable workflow needs, because a called workflow cannot hold more than its caller. Add it to the README's table, following `RETEST_WORKFLOW`'s precedent for the one per-repository substitution (`README.md:24-55`), and say plainly that the `workflows:` list cannot be an expression. Read `docs/audits/ci-review-automation.md` first: it measures "both developer workflows present", and a third file must not move that verdict. **Separate pull request, against shakenfist/development.** Commit subject: `templates: a publisher for the automated review.` |

Steps run in order. 3a and 3b both write files the other calls, so they
do not run in parallel; 3c cannot be written before them; 3d consumes
the script 3a wrote. Nothing in this phase may run concurrently with
`pre-commit run --all-files` in the same worktree, and no mutation run
shares a worktree with one either.

## Risks and mitigations

* **The publisher posts nothing and the job is green.** This is the
  failure that phase 2 was written to stop recurring, and the
  publisher can reintroduce it: an absent bundle exits 0 by design
  (D7). Mitigation: every exit writes to `GITHUB_STEP_SUMMARY` saying
  which path it took, and 3c pins that for the silent paths. The
  management session checks the summary text in review, not just the
  exit code.
* **`EVENT_HEAD_SHA` may not equal the manifest's `head_sha`.** D15's
  strict check assumes `github.event.workflow_run.head_sha` on a fork's
  `pull_request` run is the same commit as
  `github.event.pull_request.head.sha` was in the producing run. That
  is what the two fields are documented to mean, but it cannot be
  verified from the repository and no fork run has exercised it.
  Mitigation: phase 4's `workflow_dispatch` smoke test is the first
  real reading, and 3d's brief says to record both values in the job
  summary so the first live run settles it. If they differ, the check
  degrades to the commits-list membership test alone, which is already
  written and already binding; say so in the execution notes rather
  than loosening D15 quietly.
* **A fleet-wide deploy of a posting path.** A merge to `main` reaches
  twenty-two repositories at once, and this phase adds something that
  writes to pull requests. Mitigation: nothing posts until an adopter
  lands a stub, which is phase 4 and is one repository. The reusable
  workflow is inert in a repository with no stub.
* **The dedup gate re-arms and starts refusing.** D13 makes the
  publisher's review carry the reviewed commit's sha, which is what
  re-arms the gate phase 2 left disarmed. A wrong `commit_id` would
  make the gate either blind or over-eager. Mitigation: 3c pins the
  posted `commit_id` against the manifest, and the mutation run must
  kill a mutant that drops the field.
* **The guard refuses a legitimate body in production.** D14's fence
  handling is the part most likely to be subtly wrong, and it fails
  closed on a path that only runs for a fork. Mitigation: 3b's tests
  include the fenced case explicitly, and the refusal writes the
  offending text's offset to the job summary so a maintainer can see
  what tripped it without downloading the bundle.

## Definition of done

Each item is checkable, and the management session runs it rather than
reading it:

1. `pre-commit run --all-files` passes, all hooks, with any raised
   baseline justified in the pull request description.
2. The full suite passes and its count is recorded; it is 1,123 before
   this phase.
3. `tools/publish-pr-review.sh` exists, shellcheck reports nothing at
   any severity, and it is reached from `publish-pr-review/action.yml`
   through `${GITHUB_ACTION_PATH}/../tools/` and from nowhere else.
4. `.github/workflows/pr-review-publish.yml` declares exactly
   `actions: read`, `contents: read`, `pull-requests: write` and
   `issues: write`, and contains no `actions/checkout` step.
5. A `review` bundle's posted call carries the manifest's `head_sha` as
   `commit_id`, pinned by a test that fails when the field is dropped.
6. A body whose only mention sits inside a code fence is posted; the
   same mention outside one is refused. Both are tests.
7. A bundle whose `head_sha` is absent from the named pull request is
   refused, and one whose `head_sha` is merely stale is posted with a
   warning. Both are tests.
8. Every mutation in the phase's mutation script is killed, the script
   is kept, and its count is stated in the pull request description and
   the execution notes.
9. `docs/actions.md` and `docs/consuming.md` describe the publisher,
   and no fact about it -- the artifact's name, its retention, the
   scopes, the trigger -- is stated differently on two pages or in
   `action.yml`'s input descriptions.
10. The template pull request against shakenfist/development is open,
    and `docs/audits/ci-review-automation.md`'s verdict for every
    adopter is unchanged by it.
11. Nothing in this phase posts to a pull request outside a test.

## Execution notes

**Back brief answered 2026-12-23 (AEDT).** All four points took the
plan's default. The guard is a separate script rather than a `--check`
mode on the renderer. D15 refuses a bundle whose `head_sha` is absent
from the named pull request rather than warning and posting. Step 3e
stays in this phase, so phase 4 copies a template rather than inventing
one. This session may push the branch and open its pull request, as it
could for phases 1 and 2; the shakenfist/development pull request 3e
needs is a different repository and is asked for separately when it is
ready.

**3b ran before 3a.** The table lists the script first, but as written
3a's script calls a guard 3b creates while 3b also edits 3a's script,
which is a forward reference whichever runs first. Running the guard
first and leaving the call site to 3a removes it. 3b's brief was
narrowed to say so: it delivers `live-mention.py` and its tests and
touches nothing else, and it reported the invocation contract -- argv
or stdin, exit 0 silent, exit 1 with the offender on stderr, exit 2 for
usage -- for 3a to wire up.

**The plan spelled API paths with gh's `{owner}/{repo}` placeholder,
and step 3a proved that wrong.** gh expands it by running `git` against
a checkout, so it fails outside a repository -- measured: `unable to
expand placeholder in path: failed to run git`. The publisher's job
checks nothing out by design, so every such path would have failed at
runtime. The script interpolates `${GITHUB_REPOSITORY}` instead, which
the manifest has already been made to agree with, and passes `--repo`
to the `gh pr` calls. Both briefs are corrected above. `GH_REPO` would
also have worked and is the shorter fix, but interpolating is explicit
at the call site, where a reader is looking.

**Three smaller departures in 3a, all kept.** A marker already on the
pull request exits 0 rather than refusing: the explanation is there, so
there is nothing to do, and red would fire on every push to a fork
whose diff is too large. A marker query that fails still exits
non-zero, because then nothing was posted and nobody was told. The body
limit is counted in bytes rather than characters, which bounds the
character limit from above and errs towards refusing. And the sha
format is deliberately unvalidated, so a test may use a short sha --
though the commits-membership test compares whole lines, so a short sha
in a real manifest would be refused rather than matched.

**Mutation totals, 2026-12-23 (AEDT): 41 mutants, 41 killed.** Thirteen
from step 3b at
`/srv/nobackups/claude-tmp/claude-1000/s/449752721543/scratchpad/3b/mutate-3b.sh`
and twenty-six from step 3c at `.../3c/mutate-3c.sh`, each killed by the
test named for it, with a mutant that merely errors elsewhere counted as
surviving. Two more were run by the management session on findings of its
own: making the script honour an absolute `body_file`, and removing the
no-head refusal. Both killed, and the script was restored from a saved
copy and compared each time rather than checked out. Two of 3b's mutants
survived its first run; both were weak tests rather than weak code and
were fixed before the step reported.

**A binding gap was found in review, not in testing.** An empty manifest
`head_sha` skipped both of the checks D15 asks for, so a bundle could
skip them by leaving the field out -- and the brief for 3a had specified
that, so 3c wrote a test asserting it. The justification was wrong
rather than incomplete: it named the comment-triggered re-review lane as
a producer with no event head, but that lane calls the reviewer action
directly, passes no `delivery`, and stages nothing, while the reusable
workflow that does stage is reached only from a `pull_request` event. A
bundle naming no head is now refused unless the producing run had none
either.

**Step 3d solved a case this plan did not state.** A run that staged
nothing uploads no artifact, and `actions/download-artifact` fails a
step for a name it cannot find rather than yielding an empty directory.
The action asks the Actions API first and gates the download on the
answer, which `continue-on-error` could not do: that reports a download
that failed as a run that staged nothing, discarding a review already
paid for.

**Two documentation sweeps, both of claims this phase falsified rather
than inherited.** `ARCHITECTURE.md` said the bot never reviews a fork
pull request, which the external-review label falsified before this plan
and which a row added two lines above now contradicted outright. In
shakenfist/development, `docs/ci-review-automation.md` carried a two-row
template table, the sentence that both files are project-agnostic, and a
copy block for two files; the template README counted the workflows
rather than naming them. A third instance of that phrase was checked and
left, being about the two trigger workflows that read `pr-bot-trigger`'s
outputs.

**Counts.** shakenfist/actions 1,123 unit tests before the phase and
1,226 after; `pre-commit run --all-files` twelve hooks, no baseline
raised. shakenfist/development 3,651 tests, eleven hooks, and its
self-audit fails only `reading-guide` and `review-coverage`, which fail
identically in a clean checkout.

## Back brief

To be answered before step 3a runs. The first two are gates.

1. **The guard's home** (3b). `review-pr-with-claude/live-mention.py`
   as a second small script, or a `--check` mode on `render-review.py`?
   The plan's default is the separate script, because the publisher is
   not the renderer and importing the renderer to post would couple the
   two; but `MENTION` lives in the renderer, and a second file that
   imports it is a second place to keep in step. Cheap to propose,
   expensive to redo once tests are written against it.
2. **D15's strictness** (3a). The plan refuses a bundle whose
   `head_sha` is absent from the pull request. That is a refusal path
   D4 had deliberately rejected, and it can only fire after a
   force-push or a forged bundle. Confirm that refusing is wanted, or
   say it should warn and post like a stale head.
3. Whether this session may push the phase 3 branch and open its pull
   request, as it was permitted for phases 1 and 2.
4. Whether the shakenfist/development template pull request (3e) is
   wanted in this phase at all, or deferred to sit with phase 5's
   rollout, where the other adopters are.

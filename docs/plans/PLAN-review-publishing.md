# Publish the automated review from a second, write-scoped workflow

## Prompt

Before responding to questions or discussion points in this document,
explore the repositories it names thoroughly. Read the relevant files
and ground your answers in what they actually say. Do not speculate
about the code when you could read it instead. Flag any uncertainty
explicitly rather than guessing.

This plan resolves shakenfist/actions#329. It changes three
repositories and then the fleet:
shakenfist/actions (the reviewer action and a new publisher workflow),
shakenfist/shakenfist (the first adopter), shakenfist/development (the
template and the security model documentation), and every other
adopter by template re-sync. The plan lives here because the action
does. Each repository gets its own pull request, and they must land in
order.

shakenfist/development's `PLAN-TEMPLATE.md` supplies the shared blocks
this plan follows -- the execution model (implementation in
sub-agents, review in the management session), the effort ladder, the
model roster, the review checklist and the push-audit phase -- and
they are not repeated here. This repository has no `PLAN-TEMPLATE.md`
of its own.

**Planning effort:** high. The change moves where a write-scoped token
posts, touches the one action no pull request can integration-test, and
lands in a repository where a merge to `main` is a deploy to every
consumer at once. **Review effort:** high.

## Situation

Read on 2026-12-22 against shakenfist/actions `main` at `328ba0b`,
shakenfist/shakenfist `develop` at `d9b374f14a` and
shakenfist/development `main` at `b103037`. Line numbers are at those
commits; re-grep before relying on one.

**What happens.** shakenfist/shakenfist#5376 is a pull request from a
fork. A maintainer read it, labelled it `external-review-ok` and
approved its run. The label gate did its job -- in run 50961871522,
`External contribution gate` is `completed/success` -- and the reviewer
ran: 39 turns, 8m44s, $3.60, `claude_subtype=success`, extraction `ok`,
JSON `Valid`, markdown rendered. Step 8 then failed:

```
failed to create review: GraphQL: Resource not accessible by
integration (addPullRequestReview)
```

**Why.** GitHub downgrades `GITHUB_TOKEN` to read-only for a
`pull_request` event whose head is a fork, and a workflow's
`permissions:` block cannot raise it again. Every job in that run
reports `Contents: read`, `Issues: read`, `PullRequests: read`, while
`functional-tests.yml:707-710` asks for `pull-requests: write` and
`issues: write`. The posting step is `gh pr review "${pr_number}"
--comment` (`review-pr-with-claude/review-pr-with-claude.sh:1012`),
which is `addPullRequestReview` and needs write.

So the fork-review gate opens the door to a room with no way out. The
review is produced in full and discarded, and the pull request is left
with a red job and no explanation. Two samples on the same pull
request: run 50961871522 at $3.60 over 39 turns, and run 50971673434 at
$3.379672 over 40 turns and 529131 ms. The review is not recoverable
afterwards either -- the step log records the CLI's envelope metadata
and never `.result`.

**It is not a merge blocker, and the priority follows from that.**
`develop`'s ruleset requires exactly three contexts -- `Can see
status`, `Can enqueue` and `Can merge` -- and `automated_reviewer`
appears in neither `can_enqueue`'s nor `can_merge`'s `needs`, so
shakenfist/shakenfist#5376 reads `mergeStateStatus=UNSTABLE` rather
than blocked. This is money and a misleading signal, not a stuck
merge.

**It is worse than one dead step.** Three places post, and all three
need the same scope:

* step 8, `gh pr review --comment`, the review itself (`:1012`);
* `review_unavailable()`, `gh pr comment` (`:159`), which is the
  handler built to explain a run that produced no review -- a diff too
  large, a turn budget exhausted, a response truncated;
* `post_unparsed_review()`, `gh pr comment` (`:283`).

So the lane cannot even say why it said nothing. A reader of the pull
request sees a failed check and must dive the log, which is the
complaint `review_unavailable()` exists to answer.

**What the documentation says, and why this was not foreseen.**
shakenfist/development's `docs/ci-review-automation.md` tells an
adopter that a reusable workflow "cannot grant itself more token scope
than its caller has, so without the block the reviewer cannot post"
(Step 2). That is true between caller and callee and silent on the
fork downgrade, which overrides both. This repository's `AGENTS.md`
carries the same belief as a trap: "For `pr-auto-review.yml`, keep the
`permissions:` block: removing *that* does break the reviewer." Both
read as though the block is sufficient. Neither is wrong about the
same-repository case, and both will mislead the next reader.

**What is already right, and must stay right.** The gate is sound and
is not what this plan changes: `pr-auto-review.yml`'s `external_gate`
reads the label live from the API rather than from the event payload,
because the maintainer applies it after the run was created.
`.github/fork-exposure.json` in shakenfist/shakenfist already declares
`functional-tests.yml:automated_reviewer` as `READS_PR_CODE` with an
accurate reason. `pr-re-review.yml` refuses fork pull requests outright
because `issue_comment` does carry a write token, and that refusal
stays.

## Mission and problem statement

Deliver the review the project has already paid for, on a pull request
from a fork, without ever putting a write-scoped token in the same job
as somebody else's branch.

The mechanism is the standard two-stage split. The reviewer stops
posting and instead renders its output to a build artifact. A second
workflow, triggered by `workflow_run`, downloads that artifact and
posts it. A `workflow_run` job runs in the base repository's context
with a token that is write-scoped regardless of where the head came
from, and it checks out nothing: the write credential and the
untrusted branch are never in the same place.

Out of scope: the lane that would give a contributor a verdict with no
human in the loop at all. That is
[shakenfist/shakenfist#5315](https://github.com/shakenfist/shakenfist/issues/5315)
-- `pull_request_target`, base-branch tooling and a four-part test of
what is safe to run unattended. This plan does not replace it and makes
it less urgent.

## Decisions

**D1. The publisher is the only delivery path, for every pull request,
not a fork-only branch beside the inline post.** Two reasons. A
fork-only path runs a few times a year and rots unnoticed, whereas one
path is exercised on every pull request in the fleet and a break in it
is visible the same day. And it is the only version in which the
reviewer job can give up `pull-requests: write` altogether -- which
makes "a fork's tree is read by a job that cannot write to GitHub" a
property of the job rather than a mitigation resting on a label.

**D2. Every step is additive, and the default moves last.** A merge to
`main` here is a deploy to every consumer with nothing in between
(`AGENTS.md`, "The one thing to understand first"). So the action gains
a `delivery` input whose default is `inline`, today's behaviour,
and each adopter flips to `artifact` only after its own publisher
workflow is live on its default branch. Changing the default, and
removing the `inline` path, is a later change that happens once no
adopter is left on it -- not part of this plan.

**D3. The bundle is a directory with a body file and a manifest.**
`bundle.json` carries `schema`, `kind`, `pr_number`, `head_sha`,
`repository`, `body_file`, and for the handler paths `reason` and
`marker`. `head_sha` is the sha the *event* carried, so it names the
commit whose merge ref was reviewed; a checkout with no `ref:` takes
`refs/pull/N/merge`, not the head itself. It is deliberately not the
script's own `head_sha`, which `gh pr view --json headRefOid` reports
when the handler runs and can already be newer than what was read. The
script therefore holds it as `event_head_sha`, the two names being
distinct because the file needs both. `kind` is `review` or `comment` and decides the API call:
step 8 posts a pull request review, the two handlers post an issue
comment, and those are different calls that the publisher must
reproduce rather than flatten into one.

`marker` is load-bearing and not decoration. `review_unavailable()`
posts at most one copy of each explanation per pull request, and it
does that by reading the pull request's comments for a marker only it
emits. Once delivery moves, the job that reads is no longer the job
that posts, so **the publisher performs that check** for a `comment`
bundle. Without it a fork pull request with a too-large diff collects
one explanation per push, which is the failure mode the marker was
introduced to stop.

The bundle is written to a directory the action creates under
`RUNNER_TEMP` and names, not to the script's `output_dir`: that is a
`mktemp -d` with a `trap cleanup EXIT` that `rm -rf`s it
(`review-pr-with-claude.sh:70-75`), so anything the upload step needs
must survive the script's own exit.

**D4. The publisher's checks on the bundle are integrity checks, and
the plan says so rather than dressing them as a boundary.** `pr_number`
reaches `bundle.json` from `INPUT_PR_NUMBER`, a workflow expression,
and `head_sha` from the event; no fork-controlled code executes in the
producing job, because Claude Code is given Read, Grep and Glob
confined to the checkout, no shell and no token. So the manifest is
machine-written from trusted inputs, and what the publisher is
defending against is a bug, a stale artifact or a mixed-up run -- not
an attacker. It therefore checks that `repository` matches
`github.repository`, that `schema` is the one it knows, that `kind` is
one of the two, that the body is non-empty and within GitHub's comment
size limit, and that `pr_number` resolves to a pull request in this
repository. An empty `head_sha` is "unknown", not a
mismatch: off a `pull_request` event there is no
`github.event.pull_request.head.sha` to pass, as on the
comment-triggered re-review lane. Otherwise it reports `head_sha`
against that pull request's current head and warns on a mismatch
without refusing, because a head that has
moved is normal and the review names the commit it read. The stricter
alternative -- refuse, on the grounds that a newer head means a newer
review is coming -- was considered and rejected on 2026-12-22: it holds
for a fork, which is reviewed per head, and fails for an internal pull
request, which is reviewed once per pull request and would simply lose
the review, with the re-review trigger as its only recovery. The
security boundary is that no fork code runs in the producing job, and
it is where it should be.

**D5. The posting logic is a script under `tools/`, with unit tests.**
`AGENTS.md` caps inline workflow shell at about five lines, and
`review-pr-with-claude` is one of the four actions no pull request can
integration-test -- the pre-merge cover is its unit test and nothing
else. `tools/publish-pr-review.sh` is driven in
`tests/test_publish_pr_review.py` against the stub `gh` pattern
`tests/test_review_pr_with_claude.py` already establishes, whose
`FAKE_GH_POSTED` records posted bodies.

**D6. The trigger lives in the adopter, the logic lives here.** A
`workflow_run` workflow only fires from a file on the repository's
default branch, so the trigger cannot be a reusable workflow in this
repository. Each adopter gets a thin stub naming its own CI workflow in
`workflows:` and calling `pr-review-publish.yml@main`, with the run id
passed as an explicit input rather than read from the inherited event.

**D7. No bundle is a green no-op, and the conclusion of the producing
run is not consulted.** Most runs produce no bundle: a bot commit, an
already-reviewed pull request, any adopter still on `inline`. The
publisher exits 0 and quietly in that case, or the Actions list fills
with red runs nobody can act on. It also runs whatever the producing
run concluded, because a reviewer job that uploaded a bundle and then
failed is exactly today's bug, and refusing to publish on a red
upstream would reproduce it.

**D8. The already-reviewed check stays in the producing job.** It
decides whether to spend money, so it has to run before the money is
spent. The residual is named rather than papered over: that check now
runs a minute or two before the post instead of immediately before it,
so two runs in quick succession could each produce a bundle.
`cancel-in-progress` on the pull request number
(`pr-auto-review.yml`) covers push-over-push, which is the case that
actually happens.

**D9. The documentation changes last, in one phase, after the
behaviour is live.** `AGENTS.md`'s trap and
shakenfist/development's `docs/ci-review-automation.md` Step 2 both
become wrong when delivery moves -- and the latter is misleading
already. They are corrected in phase 6 rather than ahead of the code,
so no document ever describes a state that is not deployed.

**D10. `review-posted` keeps its name.** Its meaning widens to "a
review was posted, or handed to the publisher", and a new
`review-bundle` output names the artifact. Nothing outside this
repository reads either output today -- only the action, its test and
`docs/actions.md` mention them -- so this costs no consumer anything,
and renaming would.

**D11. The reviewer already defuses `@mentions`, so the publisher
asserts rather than rewrites.** This decision was first taken on a
false premise, and is recorded with the correction rather than quietly
dropped. Settled in its narrowed form on 2026-12-23.

The premise was that nothing defuses `@mentions` in a review body, and
that the publisher was the place to fix it. That is wrong.
`render-review.py` runs the whole rendered body through
`break_mentions()` at its last line, and does it more carefully than
shakenfist/shakenfist's `tools/neutralise-pr-body.sh`: it breaks
*every* mention including character references and mentions inside code,
on the stated grounds that deciding what GitHub will render as code
means parsing markdown as GitHub does, and a reading that errs towards
code leaves a mention live in text the pull request chose.
`render-unparsed-review.py` fences the whole response in a fence longer
than any backtick run in it and breaks the bot's own mention. The two
handler bodies are static heredocs carrying no model text but two
integers. So all three bundle bodies are already safe, and a
neutraliser in the publisher would be a second pass over text that has
had one.

The closing-keyword half was never needed: GitHub honours those in a
pull request description and a commit message, not in a comment.

What is left is smaller and real. The publisher posts a body it did not
render, so it cannot know the body came through `render-review.py` at
all -- a later body path that skipped it would be posted raw. The
narrowed decision is therefore an assertion in
`tools/publish-pr-review.sh`: refuse to post a body carrying a live
mention, as a guard on a property the renderer is responsible for
holding. A few lines and a test, not a script.

## Open questions

None outstanding. Three were settled on 2026-12-22, before any step
ran, and are recorded where they belong rather than here: whether to
defuse `@mentions` in the body is D11, whether to file a tracking issue
is shakenfist/actions#329, and whether to post a review whose head has
since moved is D4.

A question that reopens belongs here again rather than in a commit
message.

**Q2. Should a run that is paid for and delivers nothing be counted?**
Raised by Michael on 2026-12-23, out of this plan's own evidence: the
only way to tell a run that posted a review from one that posted
nothing is to dig the log for `review_posted`, which is how both this
plan and the other session's handover had to establish it. The action
already emits `review-posted`, `review-skipped`, `claude-cost-usd`,
`claude-turns` and `claude-subtype` per run, so the data exists and
only the aggregation is missing. The case worth counting is narrow:
cost spent, nothing posted, and `review-skipped` empty -- money gone
with no reason recorded, which is exactly shakenfist/actions#329's
shape and would have shown up the day it shipped. The precedent for how
is `merge-failure-triage.yml`, which writes a schema'd document the
private-ci conductor tallies. Not this plan's to build: it spans
shakenfist/actions and shakenfist/private-ci and is not on the
publishing critical path. Recorded here so the evidence is not lost,
and to be filed separately.

## Execution

| Phase | Plan | Status | Merged |
|-------|------|--------|--------|
| 1. The reviewer emits a bundle (shakenfist/actions) | - | Complete | `1aba3ef` (#330) |
| 2. Interim: a fork's review is staged, not lost (shakenfist/actions) | - | Complete | `2383f13` (#331) |
| 3. The publisher workflow (shakenfist/actions) | - | Not started | |
| 4. First adopter (shakenfist/shakenfist) | - | Not started | |
| 5. Fleet rollout | - | Not started | |
| 6. Documentation and the corrected claims | - | Not started | |
| 7. Push audit | - | Not started | |

### Phase 1: the reviewer emits a bundle

Additive and inert: with `delivery` unset nothing about today's
behaviour changes, which is what lets it land before the publisher
exists.

| Step | Effort | Model | Isolation | Brief for sub-agent |
|------|--------|-------|-----------|---------------------|
| 1a | high | opus | none (the worktree above) | **The bundle.** In `review-pr-with-claude/review-pr-with-claude.sh`, read D3 and D4 of this plan and the script's inputs block (`:1-70`), `review_unavailable()` (`:108-176`), `post_unparsed_review()` (`:277-295`) and step 8 (`:1006-1024`) first. Add `INPUT_DELIVERY` to the header comment and read it into `delivery`, defaulting to `inline`; anything that is neither `inline` nor `artifact` falls back to `inline` with a warning, following the `review_scope` precedent at `:37-41` and for the same reason -- a typo should cost a delivery path, not invent one. Add a `stage_bundle()` helper taking kind, body file, reason and marker: when `delivery` is `artifact` it copies the body into `${INPUT_BUNDLE_DIR}` and writes `bundle.json` there with the D3 fields (`schema` 1, `repository` from `GITHUB_REPOSITORY`, `head_sha` from a new `INPUT_HEAD_SHA`), and when it is `inline` it does nothing. Call it from all three posting sites, each of which becomes "stage, or post as now" rather than "post": step 8, `review_unavailable()` (which keeps its earlier-copy check on the `inline` path only -- the publisher cannot be asked to dedup against comments the producing job already read) and `post_unparsed_review()`. `ci_output "review_posted"` stays `true` where the bundle was staged, per D10. Nothing is posted when `delivery` is `artifact`. Run `python3 -m unittest discover -s tests -t .` and `pre-commit run --all-files`. Commit subject: `reviewer: stage the review as a bundle.` |
| 1b | high | opus | none | **The action.** In `review-pr-with-claude/action.yml` add the `delivery` input (default `inline`, documented as D2 describes, saying that `artifact` posts nothing and needs a publisher workflow on the default branch) and a `review-bundle` output naming the artifact. Before the script step, create the bundle directory under `runner.temp` and pass it as `INPUT_BUNDLE_DIR`, plus `INPUT_HEAD_SHA` from `github.event.pull_request.head.sha`. After it, upload with `actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9 # v7` -- the pin the fleet already uses -- named `pr-review-bundle`, `if-no-files-found: ignore`, `retention-days: 14`, and `if: always()` so a bundle staged before a later failure still reaches the publisher (D7). Composite steps take no `timeout-minutes` (`AGENTS.md`); do not add one. Update `docs/actions.md`'s input and output tables and its "When the reviewer cannot produce a review" section, which currently promises a comment on the pull request for every handler path. Commit subject: `reviewer: a delivery input and a bundle artifact.` |
| 1c | high | opus | none | **The tests.** Extend `tests/test_review_pr_with_claude.py`, following its stub-`gh` harness rather than searching the script's text. Prove, each with a name that says what it proves: a run with `delivery` unset posts exactly as it does now and writes no bundle; a run with `delivery=artifact` posts nothing at all (assert `FAKE_GH_POSTED` is empty and no `gh pr review` or `gh pr comment` appears in `FAKE_GH_LOG`) and leaves a `bundle.json` whose fields match the inputs, with `kind` `review`; the diff-too-large and turn-budget handlers stage a `comment` bundle carrying their `reason` and `marker` and post nothing; an unusable `delivery` value falls back to `inline` with a warning. Then mutation-check the new assertions with the `mutation-check` skill -- a test that passes when `stage_bundle()` writes nothing is worth nothing. Run `python3 -m unittest discover -s tests -t .`. Commit subject: `tests: the reviewer's bundle delivery.` |

### Phase 2: a fork's review is staged rather than lost

Phase 1 shipped the staging path and nothing could reach it. Every
caller in the fleet calls `pr-auto-review.yml`, which forwards
`pr-number`, `review-scope` and `external-contribution` to the action
and had no `delivery` to forward. So the input existed and no caller
could set it, and phase 4's step saying to pass `delivery: artifact`
in `functional-tests.yml` would have been rejected: the caller calls
the workflow, not the action.

The fix is better than the plan it corrects. Delivery is decided in
`pr-auto-review.yml`, from the same fork test it already applies twice,
rather than exposed to callers -- for the reason the caller's own
comment gives about the fork rules, that a project must not be able to
lose one by editing its own CI, and because this is not a preference. A
fork's run holds a read-only token whatever the caller grants, so
posting there is refused by construction; which delivery works is a
property of the event.

Until the publisher exists this leaves a fork's review in the artifact
instead of on the pull request. That is the lesser loss -- the work
survives and a maintainer can read it -- and it is a decision taken on
2026-12-23 with that trade understood, not a side effect.

One thing had to come with it. A staged review is a green job with an
untouched pull request, which from outside is indistinguishable from a
run that reviewed nothing, so step 8 now says in the job summary that
the review was staged and where it went. Without that the only way to
learn a review exists is to read the step log, which is the complaint
`review_unavailable()` was built to answer.

### Phase 3: the publisher workflow

| Step | Effort | Model | Isolation | Brief for sub-agent |
|------|--------|-------|-----------|---------------------|
| 3a | high | opus | none | **The script.** Write `tools/publish-pr-review.sh` per D4 and D5: it takes the bundle directory, validates the manifest, and posts with `gh pr review --comment --body-file` for `kind` `review` or `gh pr comment --body-file` for `comment`. For a `comment` bundle it first reads the pull request's comments for the manifest's `marker` and posts nothing if an earlier copy is there, per D3; a query it cannot answer posts nothing, matching `review_unavailable()`'s reasoning that every retry of a failing run would otherwise post again. Absent bundle directory or manifest means exit 0 having said so (D7). A validation failure is a non-zero exit with the reason in `GITHUB_STEP_SUMMARY`. It posts with `--body-file` only, never an interpolated body, and executes nothing from the bundle. Per D11 it refuses to post a body carrying a live `@mention` rather than rewriting one: `render-review.py` already breaks every mention before a body reaches a bundle, so this is a guard on a property the renderer owns, and a body that trips it means a rendering path has changed and wants a human, not a silent repair. shellcheck is gated at `error` and no new findings at any level are acceptable (`AGENTS.md`). Commit subject: `tools: publish a staged pull request review.` |
| 3b | high | opus | none | **The tests.** `tests/test_publish_pr_review.py`, driving the script against a stub `gh` in the harness style of `tests/test_review_pr_with_claude.py`. Cover: a `review` bundle posts a review and not a comment; a `comment` bundle the reverse; a missing bundle exits 0 and posts nothing; a manifest naming another repository, an unknown `schema`, an unknown `kind`, an empty body and an oversized body each exit non-zero and post nothing; a head-sha mismatch warns and still posts (Q1); a `comment` bundle whose marker already appears on the pull request posts nothing, and one whose comment query fails posts nothing; and a body carrying a live mention is refused rather than posted or rewritten. Mutation-check the validation assertions. Commit subject: `tests: the review publisher.` |
| 3c | high | opus | none | **The workflow.** `.github/workflows/pr-review-publish.yml`, a `workflow_call` reusable workflow taking `run_id`. Per D6 to D8: `runs-on: [self-hosted, static]`, `timeout-minutes: 10`, `permissions:` naming `actions: read`, `contents: read`, `pull-requests: write` and `issues: write` -- `actions: read` is not optional, because naming any scope sets every unnamed one to none and the download is an Actions API read, which `shakenfist/shakenfist`'s `merge-failure-triage.yml` already documents. Download with `actions/download-artifact@9000827ccba6bdab643e8b6fd33ac0654aef8333 # v8`, passing `run-id` and `github-token`. `concurrency` on the run id with `cancel-in-progress: false`. It checks out nothing. Write the header comment to say why `workflow_run` and not a job in the producing run, in the manner of `merge-failure-triage.yml`'s: the fork token downgrade, with the error it produces. If the header or the `permissions:` rationale runs past fifteen lines it needs a `tools/comment-block-baseline` entry and a sentence in the pull request description justifying the length. Document the workflow in `docs/consuming.md` and `docs/actions.md`. Commit subject: `publish the automated review from a write-scoped workflow.` |
| 3d | medium | opus | none | **The adopter stub, as a template.** In shakenfist/development, `templates/ci-review-automation/pr-review-publish.yml`: the `workflow_run` trigger naming the adopter's CI workflow, `types: [completed]`, no `branches:` filter -- a fork's head branch is named whatever the contributor chose, so the gate is `github.event.workflow_run.event == 'pull_request'` in the job `if:` -- plus a `workflow_dispatch` with a `run_id` input, which is the only way to exercise the lane before it is on a default branch. Add it to the template README's table and its opt-in checklist, and to `docs/templates.md` if it lists templates individually. Separate pull request from phase 3's; it lands in another repository. Commit subject: `templates: a publisher for the automated review.` |

### Phase 4: first adopter

Two commits, in this order, and the second only after the first is on
`develop` and a `workflow_dispatch` smoke test has published something.
Flipping `delivery` before the stub is live stops reviews being posted
at all.

| Step | Effort | Model | Isolation | Brief for sub-agent |
|------|--------|-------|-----------|---------------------|
| 4a | medium | opus | none | **The stub.** In shakenfist/shakenfist, `.github/workflows/pr-review-publish.yml` from the template, naming `Functional tests`. Land it on `develop`, then smoke-test it with `workflow_dispatch` against a run id that produced no bundle, and confirm it exits green having said so. Commit subject: `ci: publish the automated review from a write-scoped workflow.` |
| 4b | medium | opus | none | **The flip.** Phase 2 already staged a fork's review from `pr-auto-review.yml`, so what is left here is extending that to every pull request per D1, in the callee rather than in `functional-tests.yml` -- the caller has no `delivery` input and is not getting one. Leave its `permissions:` block alone in this commit: dropping `pull-requests: write` is phase 6's, once the documentation that explains why it is safe lands with it. **By the management session.** Then ask Michael to re-approve shakenfist/shakenfist#5376's pending run, and watch it: the review should appear as a comment from the publisher rather than the reviewer. Record the run ids and the outcome in this plan's Back brief. If it does not post, do not retry blind -- the publisher's job summary says which check refused. |

### Phase 5: fleet rollout

The `template-resync` skill, one worktree and one pull request per
adopter, each landing the stub before its flip. The adopters are the
repositories calling `pr-auto-review.yml`; enumerate them from the
fleet rather than from memory, and record the list in the Back brief.
A repository whose CI workflow is not `functional-tests.yml` needs its
own name in the stub's `workflows:`, which is the one customisation the
template carries.

### Phase 6: documentation and the corrected claims

| Step | Effort | Model | Isolation | Brief for sub-agent |
|------|--------|-------|-----------|---------------------|
| 6a | high | opus | none | **The security model.** In shakenfist/development, `docs/ci-review-automation.md`: Step 2's claim that the caller's `permissions:` block is what lets the reviewer post is true only for a same-repository head, and the fork downgrade overrides it. State the downgrade by name, with the `addPullRequestReview` error, and say that a fork's review is delivered by the publisher. Revisit "What this does not cover", which says a fork's review cannot be refreshed, in the light of what now posts. Commit subject: `docs: a fork pull request downgrades the reviewer's token.` |
| 6b | medium | opus | none | **This repository's trap.** In `AGENTS.md`, the trap reading "For `pr-auto-review.yml`, keep the `permissions:` block: removing *that* does break the reviewer" is wrong once delivery has moved. Rewrite it to say what each scope is now for and which job holds it. A convention changed, so `AGENTS.md` is the right home; do not add the reasoning there, which belongs in `docs/`. Commit subject: `agents: the reviewer no longer posts its own review.` |
| 6c | high | opus | none | **Drop the write scope.** Remove `pull-requests: write` from `pr-auto-review.yml` and from each adopter's reviewer job, leaving `contents: read`, and update shakenfist/shakenfist's `.github/fork-exposure.json` reason for `functional-tests.yml:automated_reviewer`, which currently rests the case on the label. This is the phase's point and D1's payoff, and it is last because it is the step that cannot be undone by a revert alone -- a fork review already in flight would lose its delivery. Confirm first, from a real run, that nothing in the reviewer job still calls a write endpoint. Commit subject: `reviewer: the review job no longer needs a write token.` |

### Phase 7: push audit

Run `PUSH-AUDIT.md` over the whole series, in this repository and in
each other repository the plan touched, per the shared
`plan-push-audit-phase` block. It closes itself out in its own pull
request and records no `Merged` cell.

## Success criteria

A pull request from a fork that a maintainer has read, labelled and
approved gets the review the project paid for, on the pull request,
without any job that holds a write-scoped token having seen the
contributor's branch. A run that produces no review still says why. No
adopter's reviews stop arriving at any point in the rollout, and no
document in the fleet is left claiming that the caller's `permissions:`
block is what makes posting work.

## Definition of done

1. On shakenfist/shakenfist#5376, or another labelled fork pull
   request, the review appears on the pull request and the publisher's
   run is what posted it. Checked from the run and the pull request,
   not inferred.
2. With `delivery` unset the reviewer posts exactly as it does today:
   the existing inline tests in `tests/test_review_pr_with_claude.py`
   pass unchanged, with no edits to their assertions.
3. With `delivery: artifact` the reviewer makes no `gh pr review` and
   no `gh pr comment` call at all, asserted from the stub `gh` log and
   mutation-checked.
4. A producing run that staged no bundle leaves the publisher green and
   silent, proven by a `workflow_dispatch` against such a run id.
5. An explanation from `review_unavailable()` is posted at most once
   per pull request per reason on the artifact path, as it is on the
   inline path, asserted in the publisher's tests and mutation-checked.
6. `tools/publish-pr-review.sh` posts nothing and exits non-zero for a
   manifest naming another repository, an unknown `schema`, an unknown
   `kind`, an empty body and an oversized body.
7. The publisher refuses to post a body carrying a live `@mention`,
   and the existing `break_mentions()` coverage in
   `tests/test_render_review.py` still passes untouched.
8. Nothing in shakenfist/development's `docs/ci-review-automation.md`
   or this repository's `AGENTS.md` still presents the caller's
   `permissions:` block as sufficient for posting. Checked by reading
   both, not by grep alone.
9. `pr-auto-review.yml` no longer requests `pull-requests: write`, and
   a fork review still posts after that change.
10. `pre-commit run --all-files` and `python3 -m unittest discover -s
    tests -t .` are green here, and each other repository's own checks
    are green in its pull request.

## Execution notes

**2026-12-22 (AEDT).** Phase 1 started. Two corrections to this plan
were made before any step ran, both found while briefing it:

* The plan had no *Success criteria* or *Definition of done*, which
  this repository's plans carry; both are now above.
* D3 said what `marker` was for but not who checks it. Moving delivery
  out of the producing job silently dropped `review_unavailable()`'s
  one-copy-per-reason guarantee, so a fork pull request with a
  too-large diff would have collected an explanation per push. D3 now
  puts that check in the publisher, and steps 3b and 3c carry it.

This session may push the phase 1 branch and open its pull request in
shakenfist/actions without asking again.

**Step 1a** landed with three corrections made in review. The header
comment listed seven of the nine inputs `action.yml` sets, because the
block was at the ratchet's fifteen-line cap and two new inputs had been
documented at their assignment instead. Naming all three artifact
inputs on one line, pointing at the assignments for the detail, makes
the header whole again and keeps the block at fifteen. The first
attempt at that added three lines on the belief that the blank line
below split the block: blank lines are transparent to
`source-size-ratchet.py`, so the whole header is measured as one block
and the ratchet caught it at eighteen.
A comment said `INPUT_HEAD_SHA` was "the commit the workflow checked
out", which names the wrong object -- the checkout takes the merge ref
-- and D3 above now says which sha it is and why. Two extras from the
step were kept deliberately: a `delivery` of `artifact` with no bundle
directory falls back to `inline` with a warning, which only this
repository's own bug can reach; and a staging failure calls
`review_failed` rather than returning, because every call site is an
`if`, where `set -e` does not apply, and a half-written bundle would
otherwise fall through to posting from the job that may hold no write
token.

**Step 1b** landed as briefed. Three findings came out of it. The
first falsified D11, which is corrected above, and the step table for
phase 3 carries a note so 3a is not briefed as written. The second is
that `review-bundle` cannot be sourced from a script output --
`test_every_output_the_script_writes_is_published` pins the script's
`ci_output` keys to the action's outputs, and the script emits no
bundle key -- so the output is derived from the input and names the
artifact that delivery *would* use, which the documentation says
plainly. The third is that `INPUT_HEAD_SHA` is empty off a
`pull_request` event, which is now in D4 as "unknown rather than a
mismatch".

Worth knowing for phase 3: the upload step's `path` is the bundle
directory, so `body.md` and `bundle.json` sit at the root of the
downloaded artifact, not under a directory. The artifact name is fixed,
so two reviewer steps in one run would collide on upload; there is one
reviewer job per run across the fleet, and the publisher downloads by
name, so this is left alone and written down rather than fixed.

**Step 1c** landed as briefed: thirteen tests and a sixteen-mutant
set with nothing surviving. The mutant that matters was reproduced in
review rather than taken on the report -- with a staging failure
returning instead of failing the run, the script prints "PR review
complete!" and sets `review_posted=true` while `mkdir` has failed and
nothing has been staged. The stub's knob list hit the comment-block cap
for the second time in this phase and was reflowed rather than
baselined; the list format is close to its limit, so the next knob
added will want a `tools/comment-block-baseline` entry and a sentence
justifying it.

**D11 was settled on 2026-12-23** in its narrowed form, after step 1b
falsified the premise it was taken on. The neutraliser step is gone
from phase 3 and the publisher asserts instead.

**Staging leaves a fork head unsuppressed, and the publisher is what
re-arms it.** The already-reviewed gate asks the API for reviews the
bot has posted on the head commit. Under `delivery: artifact` the bot
posts nothing, so that query cannot find a previous review of a fork
head and the gate can never trip: a re-run, or any second run against
an unchanged head, pays for a full review again at the figures in the
Situation above, and stages a second bundle. This is not introduced
here -- before this branch the fork path never posted a review either,
because the token refused the call, so the gate was already blind.
What changes is that the job is green rather than red, so it persists
quietly instead of being an X somebody triages. Phase 3 must not land
the publisher without noticing that posting is also what restores
deduplication; a marker-style check against staged bundles cannot
substitute, because the run holds no state across runs. Recorded as
evidence on shakenfist/actions#332, which counts what gets paid for
twice.

**The bundle's retention is 14 days, not 1.** One day was chosen when
the only reader was a publisher downloading minutes later. For as long
as the artifact is a fork review's sole copy the reader is a person,
and a contribution reviewed on a Friday evening would have expired
before anybody looked -- so the justification for staging at all held
for 24 hours rather than generally. The job summary names
`pr-review-bundle` for the same reason: downloading it is how the
review reaches anyone.

**Phase 1 merged as `1aba3ef` (#330) on 2026-12-23** and immediately
showed that nothing could reach it: `pr-auto-review.yml` had no
`delivery` to forward. Phase 2 above is that correction, and it moves
the decision to the callee rather than the caller.

A second session reviewing shakenfist/shakenfist#5376 reached the same
root cause independently and handed its findings over. Two are kept
here: the second cost sample in the Situation, and that the rendered
review cannot be recovered from the step log. It also asked whether
`gh pr comment` is refused by the same token, which it had left open.
It is: the reviewer job reports `Contents: read`, `Metadata: read`,
`PullRequests: read` and no `Issues` grant at all, and a comment on a
pull request needs `pull-requests: write`. That is why phase 1 moved
all three posting sites and not only step 8.

Michael settled all three open questions on 2026-12-22: a review
whose head has moved is posted with a warning rather than refused
(D4), `@mention` neutralisation is folded into the publisher
(D11) rather than left as a known gap, and shakenfist/actions#329 was
filed as the tracking issue.

## Back brief

To be written as the phases land: the run ids from phase 4, the
adopter list from phase 5, and anything the live lane did that this
plan did not predict.

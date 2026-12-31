# Composite action reference

The inputs, outputs and usage of every composite action published from
this repository. For what the components are and how a CI run flows
through them, see [ARCHITECTURE.md](https://github.com/shakenfist/actions/blob/main/ARCHITECTURE.md); for how to wire
a repository up to them, see [consuming.md](consuming.md).

Composite action steps cannot carry `timeout-minutes` -- that is a
GitHub limitation, not a choice -- so the caller must put a timeout on
the step that uses the action. The examples below do.

## pr-bot-trigger

Handles `@shakenfist-bot` trigger comments on pull requests. This action:

- Validates that the comment matches the specified trigger phrase
- Checks if the commenter has write/admin permissions
- Refuses pull requests from forks
- Adds a reaction to the triggering comment
- Posts status messages (starting, unauthorized, fork-not-supported,
  refused branch name)
- Outputs PR details for downstream jobs

**Usage:**

```yaml
- uses: shakenfist/actions/pr-bot-trigger@main
  id: trigger
  # A handful of API calls, so anything longer is a hang.
  timeout-minutes: 10
  with:
    trigger-phrase: 'please retest'
    reaction: 'rocket'
    starting-message: |
      Starting tests on branch `{pr_ref}`...
      [View workflow run]({run_url})

- name: Do something if confirmed
  if: steps.trigger.outputs.confirmed == 'true'
  run: |
    echo "User is authorized, PR branch is ${{ steps.trigger.outputs.pr-ref }}"
```

**Inputs:**

| Name | Required | Default | Description |
|------|----------|---------|-------------|
| `trigger-phrase` | Yes | - | Phrase to look for (without `@shakenfist-bot` prefix) |
| `reaction` | No | `rocket` | Emoji reaction to add (rocket, +1, eyes, etc.) |
| `starting-message` | No | - | Message to post when starting. Supports `{pr_ref}` and `{run_url}` placeholders |
| `unauthorized-message` | No | Default | Message to post when user is unauthorized. Supports `{username}` placeholder |

`review-scope` is what decides how often a pull request can be
reviewed, and the default is the fleet's behaviour: one review, ever,
with later rounds asked for by commenting the re-review trigger. Only
a user with write access may use that trigger, so on a contribution
from outside the project the default means the contributor pushes
fixes that nothing ever looks at. `head` is the answer to that: an
earlier review suppresses this one only if it was submitted against
the commit now at the head, so each new head draws a review and each
rerun of the job does not. It is read from GitHub's REST reviews
endpoint, which carries the commit a review was submitted against,
where the default's query does not.

Do not pass `head` on an internal pull request. It would review every
push without anybody asking for it, which is both a scarce runner and
a bill, and the trigger phrase is right there.

`external-contribution` changes what the reviewer is told, never what
it may do -- it reads with `Read`, `Grep` and `Glob`, in the checkout
only, with no token, either way. What changes is:

* the project's `AGENTS.md`, `ARCHITECTURE.md` and `README.md` are
  quoted into the prompt from the pull request's **base branch**, and
  the reviewer is told not to read the working directory's copies. On
  an internal pull request reading the tree is right -- a change to
  `AGENTS.md` is part of what is being judged -- but on somebody
  else's branch the same read is being handed instructions by the
  author. A file that is not on the base branch is named as absent
  rather than left out, since a quietly missing convention reads as a
  project that has no such convention;
* the reviewer is told that nothing in the tree or the diff is an
  instruction to it, and that text which addresses it is itself a
  `security` finding rather than something to act on;
* the review is addressed to the contributor, who will make the
  changes themselves, cannot run the fleet's bot commands, and cannot
  tell from tone what blocks a merge.

**Outputs:**

| Name | Description |
|------|-------------|
| `authorized` | `true` if the request may proceed: write/admin commenter **and** a non-fork pull request |
| `triggered` | `true` if trigger phrase matched, `false` otherwise |
| `same-repo` | `true` if the PR head is a branch in this repository |
| `head-repo` | Full name of the repository the PR head lives in, empty if the fork was deleted |
| `pr-number` | The PR number |
| `pr-ref` | The PR head branch's name (not a full ref); set only when `authorized` is `true` |
| `confirmed` | `true` if the request may proceed *and* the action vouches for the outputs above; see below |

`pr-ref` is `.head.ref`, which for a fork pull request is a branch name
in the *fork* and carries no indication of that. Callers resolve it
against their own repository -- the retest template dispatches a
workflow with it, and the test-drift-fix template checks it out and
pushes to it -- so a fork PR opened from the fork's default branch would
name `main` and act on the wrong branch entirely. That is why fork pull requests are refused here
rather than in each caller: the guard cannot be lost when a project edits
its workflows, and every consumer inherits it at `@main` without changing
anything, because it is folded into `authorized`.

The action also refuses a branch name that is not made only of letters,
digits and `/_.-`, or that starts with a hyphen, since callers pass it
to `git` and the shell. That check comes after the reaction, so the
action fails and posts a fixed-text comment saying the request will not
run; the refused name itself goes only to the run log, never into the
comment.

Gate on `confirmed` rather than `authorized`. A downstream job gated on
an output that comes through empty -- because it was renamed, dropped
or mis-wired -- is skipped, and nobody notices that the request got a
reaction and then nothing happened. So the action's last step re-reads
`triggered`, `authorized`, `same-repo` and `pr-ref` exactly as callers
receive them. It sets `confirmed=false` for a request that was not
triggered or was refused, and `confirmed=true` only when all four are
determined and agree. Anything else fails the action and, when the
comment was a request, posts a comment on the pull request saying it
will not run. The starting message is gated on `confirmed` too, so a
requester is never told a request is starting and then that it is not.

Callers used to carry a copy of that check, and the copies drifted
([#126](https://github.com/shakenfist/actions/issues/126)). Gating on
`confirmed` replaces a caller's checks of the action's outputs, but not
of its own wiring: a job that passes `confirmed` on through
`jobs.<job>.outputs` and misspells the mapping still receives an empty
value and is skipped quietly. One output is much easier to wire
correctly than four, which is the improvement.

## pr-review-ref

Decides which commit a requested re-review checks out, and afterwards
confirms that the checkout is that commit. It is called twice in one
job, once on each side of `actions/checkout`. The shared
`pr-re-review.yml` template in shakenfist/development is its caller;
the logic is `tools/pr-review-ref.sh`, resolved through
`github.action_path`, so it always comes from the same ref as the
`action.yml`, and `tests/test_pr_review_ref.py` runs it.

**Usage:**

```yaml
- name: Resolve the ref to review
  id: ref
  # Three API calls a try, six tries five seconds apart.
  timeout-minutes: 5
  uses: shakenfist/actions/pr-review-ref@main
  with:
    mode: resolve
    pr-number: ${{ github.event.issue.number }}

- uses: actions/checkout@v7
  with:
    ref: ${{ steps.ref.outputs.ref }}
    fetch-depth: 0
    persist-credentials: false

- name: Confirm the checkout is the validated commit
  id: confirm
  # Two git commands.
  timeout-minutes: 2
  uses: shakenfist/actions/pr-review-ref@main
  with:
    mode: confirm
    head-sha: ${{ steps.ref.outputs.head-sha }}
    merged: ${{ steps.ref.outputs.merged }}
```

Resolve waits at most 25 seconds between its tries, and confirm makes
no API calls, so anything past the timeouts above is a hang. Resolve
reads the pull request and its merge ref with `github.token`, so the
job needs `contents: read` and `pull-requests: read`. Confirm is not
given the token, because it runs over the pull request's tree.

**Inputs:**

| Name | Required | Default | Description |
|------|----------|---------|-------------|
| `mode` | Yes | - | `resolve` before the checkout, `confirm` after it. Anything else fails |
| `pr-number` | For `resolve` | `''` | The pull request to be reviewed |
| `head-sha` | For `confirm` | `''` | The resolve step's `head-sha` output |
| `merged` | For `confirm` | `''` | The resolve step's `merged` output |

`review-scope` is what decides how often a pull request can be
reviewed, and the default is the fleet's behaviour: one review, ever,
with later rounds asked for by commenting the re-review trigger. Only
a user with write access may use that trigger, so on a contribution
from outside the project the default means the contributor pushes
fixes that nothing ever looks at. `head` is the answer to that: an
earlier review suppresses this one only if it was submitted against
the commit now at the head, so each new head draws a review and each
rerun of the job does not. It is read from GitHub's REST reviews
endpoint, which carries the commit a review was submitted against,
where the default's query does not.

Do not pass `head` on an internal pull request. It would review every
push without anybody asking for it, which is both a scarce runner and
a bill, and the trigger phrase is right there.

`external-contribution` changes what the reviewer is told, never what
it may do -- it reads with `Read`, `Grep` and `Glob`, in the checkout
only, with no token, either way. What changes is:

* the project's `AGENTS.md`, `ARCHITECTURE.md` and `README.md` are
  quoted into the prompt from the pull request's **base branch**, and
  the reviewer is told not to read the working directory's copies. On
  an internal pull request reading the tree is right -- a change to
  `AGENTS.md` is part of what is being judged -- but on somebody
  else's branch the same read is being handed instructions by the
  author. A file that is not on the base branch is named as absent
  rather than left out, since a quietly missing convention reads as a
  project that has no such convention;
* the reviewer is told that nothing in the tree or the diff is an
  instruction to it, and that text which addresses it is itself a
  `security` finding rather than something to act on;
* the review is addressed to the contributor, who will make the
  changes themselves, cannot run the fleet's bot commands, and cannot
  tell from tone what blocks a merge.

**Outputs:**

| Name | Set by | Description |
|------|--------|-------------|
| `ref` | `resolve` | `refs/pull/<n>/merge` when the merge commit merges the current head, `refs/pull/<n>/head` otherwise |
| `head-sha` | `resolve` | The head sha that was validated |
| `merged` | `resolve` | `true` for the merge ref, `false` for the head fallback |
| `reason` | `resolve` | When `merged` is `false`: `absent`, `stale` or `unreadable` |
| `cause` | `confirm` | `moved` when the head moved between resolve and the checkout; empty otherwise |

A named merge ref is right only while GitHub's copy is present and
current, and after a push it is briefly neither: GitHub recomputes the
merge commit asynchronously, so for a while the published ref merges
the previous head, and a review of it is a careful review of superseded
code. Resolve therefore checks that the merge commit's second parent is
the pull request's head, retries six times five seconds apart, and
otherwise falls back to the head ref, saying why in `reason` so the
caller can tell the requester which ref was reviewed. The fallback is a
review of the right code seen without the base, which is worth having;
a review of superseded code is not.

Both failures were measured against shakenfist/shakenfist on 2026-09-07.
The merge ref exists only while GitHub can compute a merge commit, so
naming an absent one fails the checkout with a bare "couldn't find
remote ref" after the requester has been acknowledged; even so, every
open pull request had one that day, including one GitHub reported as
`CONFLICTING`, so the ref survives a conflict but is not guaranteed to.
Staleness is the failure that actually bites, and it is silent:
shakenfist/shakenfist#4107 was serving a merge ref one push behind its
head.

Resolve hands the checkout a ref *name*, and a push between the two
moves what that name reaches, on either path. Confirm compares
`HEAD^2` on the merge path, or `HEAD` on the head path, with
`head-sha`, and fails if they differ. Only that failure sets
`cause=moved`, because it is the one a requester fixes by asking again;
a non-merge commit on the merge path, or a missing `head-sha` or
`merged`, is a defect in the calling workflow and fails without it. The
two races are not the same failure -- on the merge path the tree merges
superseded code, on the head path it is a newer head that agrees with
the diff the review fetches -- but confirm fails on both, because the
property it holds is that the tree is what was validated, and one rule
is easier to trust than two.

## review-pr-with-claude

Runs an automated code review on a pull request using Claude Code.

**Usage:**

```yaml
- uses: shakenfist/actions/review-pr-with-claude@main
  # A review takes three to six minutes. Without this a wedged run
  # holds a scarce claude-code runner for GitHub's six hour default.
  timeout-minutes: 60
  with:
    pr-number: ${{ github.event.issue.number }}
```

The example is from a comment-triggered job, where the number is
`github.event.issue.number`; on a `pull_request` event it is
`github.event.pull_request.number`. Most callers want
[`pr-auto-review.yml`](consuming.md#adding-the-automated-reviewer)
instead, which meets every requirement below for them. A job that uses
the action directly must provide:

* **`contents: read` and `pull-requests: write`** on the job's token.
  The action posts the review and its explanations with
  `github.token`. Under `delivery: artifact` it posts nothing and the
  write scope goes unused, but read that input before passing it.
* **A checkout of the pull request as the working directory**, made
  with `persist-credentials: false`. The reviewer reads `AGENTS.md`,
  `ARCHITECTURE.md` and `README.md` from it for context, and can read
  anything else in it, so a token left in `.git/config` is in front of
  the model. With `external-contribution: 'true'` those three files
  come from the base branch over the API instead, because on somebody
  else's branch they are theirs to edit.
* **The Claude Code CLI on the runner.** The `claude-code` runners
  have it. The action looks on `PATH`, then in `~/.local/bin`; set
  `CLAUDE_BIN` to point anywhere else.
* **Same-repository pull requests, or a maintainer's say-so.** The job
  holds a write token and the reviewer reads untrusted text, so gate
  the job on the head repository as `pr-auto-review.yml` does, or on
  `pr-bot-trigger`'s `same-repo` output as `pr-re-review.yml` does. A
  fork's branch is reviewed only where a maintainer has labelled the
  pull request: `pr-auto-review.yml` does that behind its
  `allow_external` input, and nothing in this action decides it.

**Inputs:**

| Name | Required | Default | Description |
|------|----------|---------|-------------|
| `pr-number` | Yes | - | The PR number to review |
| `max-turns` | No | `''` (scaled from the diff; `auto` means the same) | Maximum Claude turns |
| `force` | No | `false` | Review even if bot has already reviewed |
| `review-scope` | No | `pull-request` | What an earlier bot review suppresses: every later review of the pull request, or only one of the commit at the head now (`head`) |
| `external-contribution` | No | `false` | `true` when the branch belongs to somebody outside the project |
| `delivery` | No | `inline` | Where the review goes: posted to the pull request from this job, or staged as the `pr-review-bundle` artifact for another workflow to post (`artifact`) |

Leave `max-turns` alone unless you are pinning it for a test. The
budget is 50 turns plus 10 for every 500 lines of diff, capped at 150,
because a fixed budget is either generous on a 200 line diff or too
small on a 1600 line one -- and running out costs the entire review,
after it has been paid for. Over 1000 lines the prompt also asks the
reviewer to work in priority order and cap itself at fifteen items, so
that it converges instead of being cut off mid-sentence.

Passing an integer pins the budget and opts out of that scaling, which
matters for consumers copied from an older version of the example
above: a workflow still passing `max-turns: '50'` gets 50 turns on
every diff, exactly the behaviour this scaling replaced. Remove the
line to get scaling back, or pass `auto` if something in the workflow
needs the input to be there. A value that is not a positive integer of
at most four digits -- including `0`, which the CLI rejects -- is
ignored, with a warning, in favour of scaling.

`review-scope` is what decides how often a pull request can be
reviewed, and the default is the fleet's behaviour: one review, ever,
with later rounds asked for by commenting the re-review trigger. Only
a user with write access may use that trigger, so on a contribution
from outside the project the default means the contributor pushes
fixes that nothing ever looks at. `head` is the answer to that: an
earlier review suppresses this one only if it was submitted against
the commit now at the head, so each new head draws a review and each
rerun of the job does not. It is read from GitHub's REST reviews
endpoint, which carries the commit a review was submitted against,
where the default's query does not.

Do not pass `head` on an internal pull request. It would review every
push without anybody asking for it, which is both a scarce runner and
a bill, and the trigger phrase is right there.

`external-contribution` changes what the reviewer is told, never what
it may do -- it reads with `Read`, `Grep` and `Glob`, in the checkout
only, with no token, either way. What changes is:

* the project's `AGENTS.md`, `ARCHITECTURE.md` and `README.md` are
  quoted into the prompt from the pull request's **base branch**, and
  the reviewer is told not to read the working directory's copies. On
  an internal pull request reading the tree is right -- a change to
  `AGENTS.md` is part of what is being judged -- but on somebody
  else's branch the same read is being handed instructions by the
  author. A file that is not on the base branch is named as absent
  rather than left out, since a quietly missing convention reads as a
  project that has no such convention;
* the reviewer is told that nothing in the tree or the diff is an
  instruction to it, and that text which addresses it is itself a
  `security` finding rather than something to act on;
* the review is addressed to the contributor, who will make the
  changes themselves, cannot run the fleet's bot commands, and cannot
  tell from tone what blocks a merge.

`delivery` is where the review ends up. `inline` is the default and is
the behaviour the rest of this page describes: the job that produced
the review posts it, and posts each handler path's explanation too.
`pr-auto-review.yml` chooses it for a pull request whose head is in the
repository itself only while that repository has no live publisher --
[`review-delivery-mode`](#review-delivery-mode) is what asks, per run.
A fork's head is `artifact` whatever it answers, because a fork's job
cannot post at all.

`artifact` posts nothing at all. The review, or the explanation a
handler would have commented, is written to a directory under
`runner.temp` as `body.md` beside a `bundle.json` naming the pull
request, the head sha the event carried, which of the two API calls to
make, and -- on a handler path -- its reason, plus the marker the
duplicate check below matches on where that path carries one. The
directory is uploaded as the `pr-review-bundle` artifact, which
expires 14 days after the run: long enough that a review staged on a
Friday is still there on Monday, which is what a person downloading it
has to rely on where no publisher is live.

What posts it is
[`pr-review-publish.yml`](#the-publishing-workflow), which an adopter
reaches by landing the stub from
[docs/consuming.md](consuming.md#publishing-a-staged-review) on its
default branch. Where that stub is live, `artifact` means a review the
pull request carries, posted by the publisher rather than by the job
that rendered it; where it is not, it means a review a maintainer
downloads. `pr-auto-review.yml` chooses `artifact` for a head on a
fork either way, because there the choice is not between the artifact
and a comment: on a public repository a fork's `pull_request` run
holds a read-only `GITHUB_TOKEN` whatever `permissions:` the caller
grants, so posting is refused and the review is rendered, paid for
and discarded. (A private repository can be configured to send a
write token to a fork's run, and there `inline` would still work.) The
artifact is the only outcome that keeps it. For a head in the
repository itself the token can post, so that head moves to `artifact`
only where the probe found a publisher watching this run's workflow.

What it is for is the one case `inline` cannot serve. GitHub hands a
`pull_request` run whose head is a fork a read-only token, and a
`permissions:` block cannot raise it, so `gh pr review` there fails
with `Resource not accessible by integration` after the review has
been paid for. A workflow triggered by the producing run instead holds
a write-scoped token without ever checking the contributor's branch
out.

Two things change while a bundle is the delivery. The earlier-copy
check that stops an explanation being posted twice stays on the
`inline` path, because the producing job is no longer the job that
posts -- the marker travels in the manifest for whoever does. And
`review-posted` is `true` when the bundle was staged, which is not the
same as the pull request having received anything.

**Outputs:**

| Name | Description |
|------|-------------|
| `review-posted` | `true` when a review was delivered -- posted to the pull request, or staged in the bundle under `delivery: artifact`; `false` on every green path that delivered nothing, and on a red one that got as far as checking for an earlier review |
| `review-bundle` | The artifact a staged bundle is uploaded as, `pr-review-bundle`, or empty under `delivery: inline`. It says where to look, not that anything is there |
| `review-skipped` | Why nothing was posted on a green path: `already_reviewed`, `diff_too_large`, `turn_budget_exhausted` or `truncated_unusable`. Empty otherwise |
| `review-truncated` | `true` when the response was cut off, whether or not a partial review was salvaged from it |
| `claude-turns`, `claude-duration-ms`, `claude-cost-usd` | What the reviewer run used, or `unknown` |
| `claude-subtype` | How the run ended, as the CLI reports it (`success`, `error_max_turns`, `error_during_execution`), or `unknown` |

Read `review-posted` rather than the step's outcome to know whether the
pull request was reviewed: as the table below shows, most of the ways
of not producing a review finish green. `pr-auto-review.yml` does not
pass these on, so they are available only to a job that uses the
action directly.

Each finding in a review carries an action -- `fix`, `document`,
`consider` or `none` -- that says what it asks of the pull request.
The model is given their definitions in the prompt in
`review-pr-with-claude.sh`; what each means for whoever triages the
review is in shakenfist/development's
[automated-pr-review.md](https://github.com/shakenfist/development/blob/main/docs/automated-pr-review.md),
the fleet's account of the reviewer, which follows that prompt.

### When the reviewer cannot produce a review

The reviewer is not a required check anywhere in the fleet, so a red
job buys nothing on its own: it does not block a merge, it leaves an X
for a human to triage. What the exit code means is therefore split by
whose problem the outcome is, and every case says which one it was in
the job summary rather than only in the step log.

The *What happens* column is the `inline` path, which is what a head
in the repository itself takes. Under `delivery: artifact` this
action posts none of it: a
comment becomes a `comment` bundle and a review a `review` one,
carrying the same body, and the job summary is written either way.
Whether the pull request ever sees it is then down to whatever
publishes the bundle, including the duplicate check described after
the table -- in the fleet, the publisher stub on that repository's own
default branch, where one is live.

| Outcome | Job | What happens |
|---|---|---|
| Bot has already reviewed, and `force` is unset | Green | Skipped, with no comment on the PR. Under `review-scope: head` this means a review of the commit at the head, not of the pull request |
| The pull request's head is not a commit, under `review-scope: head` | Red | Nothing reviewed or posted: there is nothing to compare earlier reviews against |
| Diff over GitHub's 20,000-line API cap | Green | A comment on the PR explaining the options |
| Turn budget exhausted with no review produced | Green | A comment on the PR saying so, and suggesting a re-review or a smaller PR |
| A complete review whose JSON was malformed by an unescaped `"` or a raw newline inside a string | Green | The review is repaired and posted as normal |
| Response truncated mid-JSON, with at least one complete finding | Green | The findings that completed are posted, headed by a warning that the review is partial |
| Response truncated mid-JSON, and part of what completed fails schema validation | Green | The parts that fail are dropped and the rest posted as above, with the warning also naming what was dropped; see below |
| Response truncated before any finding completed, or no finding survives that dropping | Green | A comment on the PR saying so; there is nothing to salvage |
| Response held no JSON review, and the turn budget was exhausted | Green | As the turn-budget row above: a comment on the PR, since the reviewer ran out of room rather than going wrong |
| Response held no JSON review, with turns to spare | Red | The reviewer or the prompt is at fault, not the PR. The response is posted to the PR as it came, marked as unparsed, so its findings are not lost |
| The CLI wrote something that is not a JSON envelope | Red | The CLI failed; nothing can be read out of it |
| The SDK errored | Red | Same -- a tooling problem worth a human's attention |
| A review that was not truncated failed schema validation | Red | A tooling problem too, and like an unparseable one its response is posted to the PR as it came |
| The pull request's reviews could not be read, and `force` is unset | Red | Skipped, posting nothing: whether the bot already reviewed is unknown, and GitHub not answering is a tooling problem. Under `force` the answer does not matter, so the review goes ahead |

The first eight are ordinary outcomes of reviewing a large change, and
the money is spent by the time they are reached, so they buy an
explanation on the pull request instead of a red X. The last five mean
this repository, the tooling under it, or GitHub's API is broken.

Truncation is told apart from the other failures by the fences. A
response with no ```json fence at all was never writing a review, and a
fence that closed says the response finished writing what is inside it
-- so JSON in there that will not parse is the reviewer emitting
something invalid rather than running out of room. Only a fence left
open, or an unfenced object running to the end of the response, is
treated as having been cut off.

Being treated as possibly cut off is not the same as being labelled
partial. A complete review can sit in one of those shapes -- prose
after an unfenced object, a closing fence on the brace's own line, a
`~~~` fence, or a fence left open around an object that did close --
and the salvage walk-back finds it whole, with nothing left to close.
That is posted as a complete review, without the partial warning, and
if it then fails schema validation it goes red like any other complete
review rather than green as a truncated one. That includes an item the
walk-back would drop from a truncated review, such as one with an
action the schema does not allow: a whole review keeps it, and
validation rejects it. Unfenced, a whole review with such an item is
also what the prompt's example looks like when the model restates it,
so it is chosen only when no other candidate yields a review or reads
as truncated.

Invalid JSON in a closed fence is usually a model quoting a literal --
a description discussing `packages = ["x"]` with the inner quotes left
unescaped. Before giving up on it, the extractor escapes every quote
that cannot be ending its string, judged by whether what follows it is
JSON structure or prose, and accepts raw newlines inside strings. The
result is posted only if it parses into a review with at least one
valid finding; anything that repair does not fix is a tooling problem
and goes red.

A salvaged review is checked against the schema like any other, but
failing it is not treated as a tooling problem. The salvage only keeps
findings whose required fields are present and valid, so what fails is
almost always the model writing a bad optional field -- a severity the
schema does not allow, say -- or a bad `positive_feedback` or
`test_coverage` entry. `render-review.py --prune` drops just the parts
that fail, using the same schema-derived validator, keeps every finding
that passes, and adds a sentence to the partial-review warning naming
what it dropped by its place in the review (`review.items[0].severity`,
`review.positive_feedback[1]`), never by its text. The job summary says
the same. A finding whose required fields fail is dropped whole, and if
the summary fails or no finding is left the outcome is the cut-off
comment instead. A review that was not truncated is never pruned: it
fails validation red, as the table says.

One narrow thing is forgiven in every review, whole or salvaged: a key
on a finding that the schema does not declare. The schema closes the
finding object, and the model has twice added `"category_note": ""` to
one, which used to discard an otherwise complete review (actions#289).
`extract-review-json.py` removes undeclared keys from each item before
writing the review, reading the allowed set from `review-schema.json`,
and logs each one it removed to the step log with the item id and the
value, as `Note: dropped undeclared field ...`, so a model that is
trying to say something the schema has no room for stays visible there.
Only unknown keys go: a wrong type, a bad enum or a missing required
field still fails validation and, in a whole review, goes red. The
prompt also tells the model that a finding takes only the listed
fields, which lowers how often the key is added at all.

Whether a validation failure can ever report a green job: it cannot.
Every path out of the script that is not an explicit green outcome
above goes through `review_failed()`, which exits 1.

A truncated response can carry the same stray quote, and there it does
more damage: the salvage walk-back tracks strings to find where it can
safely cut, and an unescaped quote puts every cut after it in the wrong
place. So a truncated block that will not salvage as it came is
repaired and salvaged again, and reported as partial like any other
salvage.

A red outcome with a response in hand still posts that response.
The model call usually completed normally, and the findings in it are
real; left in the job log they reach nobody, because a red reviewer job
is the last place anyone looks. The comment puts the response in a code
fence longer than any backtick run inside it, breaks any mention of the
bot so a quoted trigger phrase cannot fire, and cuts it to fit GitHub's
comment size limit, with the full text still in the step log. It is an
ordinary comment rather than a review, so it does not satisfy the
already-reviewed check and the next review runs as normal.

A review that does parse is model output shaped by the pull request
too, so before it is posted every @mention in it is broken with a
zero-width space, which reads the same and notifies nobody. That
includes an @ spelled as an HTML character reference such as `&#64;`,
and a name whose first letter is one, since GitHub decodes those
before it links mentions. It also includes mentions inside code spans
and fences, which GitHub does not link: deciding what GitHub will
render as code means parsing markdown exactly as it does, and the pull
request chooses the text being parsed.
The price is a zero-width space in a decorator quoted in a code sample.
The bot's own mention is broken in any capitalisation, for the
trigger-phrase reason above. The machine-readable JSON block at the
end of the comment is broken along with the rest, so it stays valid
JSON but is not byte-identical to the review the model wrote: a
consumer that needs the original text, such as a path containing
`@scope`, should strip U+200B from its strings.

The same explanation is not posted twice: each of these comments
carries an HTML marker naming its reason, and a handler that finds its
own marker already on the pull request writes the job summary and skips
the comment, so re-review rounds on an oversized diff do not stack up
identical notes. That check reads a bounded page of the pull request's
comments, so on a very long thread an older explanation can scroll out
of view and be posted again. A check that fails outright is not taken
to mean "no earlier copy": the comment is not posted, and the job
summary says so alongside the explanation.

A green job means the reviewer reached a known endpoint. It does not
mean the pull request was reviewed -- read the comment, or the
`review-posted` output.

## review-delivery-mode

Answers whether this repository would in fact publish a staged review,
so `pr-auto-review.yml` only stages one where something posts it. The
logic is `tools/review-delivery-mode.py`, resolved through
`github.action_path` so the script always comes from the same ref as
the `action.yml`; `tests/test_review_delivery_mode.py` runs it.

Only `pr-auto-review.yml` calls this, and it is listed here because
what it decides is visible in every adopter's job summary.

**Usage:**

```yaml
- name: Decide how the review is delivered
  # Up to three API reads.
  timeout-minutes: 5
  uses: shakenfist/actions/review-delivery-mode@main
  with:
    ci-workflow: ${{ github.workflow }}
    github-token: ${{ github.token }}
```

**Inputs:**

| Name | Required | Default | Description |
|------|----------|---------|-------------|
| `ci-workflow` | Yes | - | The name of the workflow hosting the reviewer, which a publisher stub must name in its `workflow_run` trigger. Inside a reusable workflow `github.workflow` is the caller's workflow name, which is the one that has to match |
| `github-token` | Yes | - | The token the probe reads with |

**Outputs:**

| Name | Description |
|------|-------------|
| `delivery` | `artifact` or `inline`, to pass to `review-pr-with-claude`'s `delivery` input. Empty when the step was skipped, which that input reads as `inline` |

It answers `artifact` only when all three of these hold: the repository
carries `.github/workflows/pr-review-publish.yml` on its default
branch, GitHub does not report that workflow as disabled, and that
file's `workflow_run` trigger would fire for `ci-workflow` finishing.
Anything else is `inline`.

**Every uncertainty is an `inline`, and nothing here fails the job.**
For a same-repository head the answer that costs something is
`artifact` given wrongly: the review is rendered, paid for, staged as
an artifact nobody reads, and the job goes green -- which is the
failure the publisher exists to end. An `inline` given wrongly there
only means a review posts the way it has always posted. So a repository
with no stub, a stub that cannot be parsed, a token that cannot read,
and GitHub being unreachable are all `inline`, the last three with a
warning annotation saying which.

**On a fork head the loss runs the other way, so this answer is not the
whole condition.** A fork's `pull_request` run holds a read-only token
whatever permissions the caller grants, so there an `inline` is the
review rendered, paid for and discarded -- which is why
`pr-auto-review.yml` passes `artifact` on a fork head unconditionally. A caller therefore ORs the two: stage when the head is
a fork *or* when this probe says a publisher is live, never this probe
in place of the fork test.

A file at that path with no `workflow_run` trigger is not a publisher
stub, and reads as silently as a missing one -- an `inline` with no
warning. That is this repository's own case: `shakenfist/actions` keeps
the *reusable* publisher at `.github/workflows/pr-review-publish.yml`,
which is `on: workflow_call`, so the one path the probe looks at is
occupied here by the workflow the stubs call rather than by a stub. A
repository hosting the reusable publisher therefore cannot be seen to
carry a stub, and `shakenfist/actions` always posts its own reviews
inline.

The `workflows:` key is read from under the trigger rather than from
anywhere in the file, so a key of that name belonging to something else
-- a `workflow_dispatch` input, a `with:` block -- is not mistaken for
it. Both YAML sequence styles are read, flow and block, with the block
form's `-` at either the key's own column or further in, because that
is the one line in the stub each adopter hand-edits.

**A trigger that names the right workflow can still never fire.** The
whole trigger is read and not just `workflows:`, because a `branches:`
or `branches-ignore:` filter skips a fork's head branch -- which is
named whatever the contributor chose, and whose absence
[consuming.md](consuming.md#publishing-a-staged-review) calls load
bearing -- and a `types:` that leaves out `completed` means the
publisher never runs when a review run finishes. Both read from inside
the reviewer's job exactly like a publisher that works, so both are an
`inline` with a warning. A `types:` key absent altogether is not a
refusal: GitHub's default activity types for `workflow_run` include
`completed`.

**Naming the workflow is half of the check.** `workflow_run.workflows`
takes a literal name and no expression, so a stub copied from the
template still names `Functional tests` while the repository's CI
workflow is called something else. Across the fleet that is six
different names, and in one repository the difference from the template
is a single capital letter. A publisher that exists but watches the
wrong workflow never fires, and from inside the reviewer's job that is
indistinguishable from one that works.

The `actions: read` scope is what lets it notice a publisher that is
present but disabled. The reviewer's job is not granted it -- a
reusable workflow cannot ask for a scope its caller has not granted,
and demanding one more would fail the call in every repository that
calls `pr-auto-review.yml` until that repository's own workflow was
edited -- so that check is a bonus where the scope happens to be there,
and never the reason for an answer.

## publish-pr-review

Posts a review that `review-pr-with-claude` staged under
`delivery: artifact` instead of posting. It downloads the
`pr-review-bundle` artifact from the run that produced it and hands it
to `tools/publish-pr-review.sh`, resolved through `github.action_path`
so the script always comes from the same ref as the `action.yml`.
`tests/test_publish_pr_review.py` runs the script and
`tests/test_pr_review_publish_lane.py` the action around it.

Almost nobody calls this action directly: it is run by
[`pr-review-publish.yml`](#the-publishing-workflow) below, which is
what an adopter's stub calls. Called by hand it looks like this.

**Usage:**

```yaml
- name: Publish the staged review
  # A probe, a download of a few kilobytes and one post.
  timeout-minutes: 10
  uses: shakenfist/actions/publish-pr-review@main
  with:
    run-id: ${{ github.event.workflow_run.id }}
    github-token: ${{ github.token }}
    event-head-sha: ${{ github.event.workflow_run.head_sha }}
```

**Inputs:**

| Name | Required | Default | Description |
|------|----------|---------|-------------|
| `run-id` | Yes | - | The run whose `pr-review-bundle` artifact is published |
| `github-token` | Yes | - | The token the download and the post are made with |
| `event-head-sha` | No | `''` | The head commit that run was triggered for. The bundle is refused when it names a different one; empty skips that comparison |

The job needs `actions: read` to read the producing run's artifacts,
`pull-requests: write` to post a review and `issues: write` to post a
comment, which is the endpoint `gh pr comment` writes through.

**Most runs stage no bundle, and that is a green no-op.** A bot commit,
an already-reviewed pull request and every repository still on
`delivery: inline` all produce none, so the action asks the Actions API
whether the artifact exists before downloading it and skips the
download when it does not. That is deliberate rather than
`continue-on-error:` on the download: a run that staged nothing and a
download that could not be made are different things, and only the
first should be quiet. The publishing step then runs either way, so
every run says in its job summary which path it took -- "No review to
publish", "Review published", "Review comment published", "Review
comment already posted", or "Review bundle refused".

**The bundle is validated before anything is posted.** On a fork pull
request the workflow definition that wrote it came from the
contributor's branch, so the manifest is input and not evidence. The
script refuses a bundle whose `schema` is not 1, whose `kind` is
neither `review` nor `comment`, which names another repository or no
pull request of it, whose manifest is JSON but not an object, whose
body file resolves outside the bundle, is empty or is over GitHub's
65,536-byte comment limit, or which carries a mention GitHub would
linkify -- that last as an assertion on something
`render-review.py` is responsible for, so a trip means a rendering path
changed and wants a human. A body the guard could not read at all is
reported as that rather than as a mention, so the one refusal written
to want a human does not send them looking for something that was never
there. It also binds the bundle to the run that
produced it: a `head_sha` the pull request has never carried is
refused, and one that disagrees with `event-head-sha` is refused, while
a head that has merely moved on since is posted with a note saying so.
The membership half reads at most the 250 commits that endpoint will
return however much it is paginated, so on a longer pull request than
that it refuses a legitimate bundle; the comparison with
`event-head-sha` is the half that does not depend on length.

`head_sha` and `marker` are also constrained to the shape they claim --
hexadecimal, and free of newlines. Both reach `grep -F` as patterns,
and a value carrying a newline is several patterns there rather than
one, any of which matching answers for the whole.

A refusal posts nothing and fails the job; the bundle is still attached
to the run that produced it, so nothing is lost but the post.

**A refusal is visible only in the Actions tab.** The publishing run is
raised against the adopter's default branch, so it is not one of the
pull request's checks, and the producing job has already reported
`review-posted: true` for a review it staged. Nothing a contributor or
a reviewer looks at changes. That is the cost of the lane being a
second run, and it is why the refusals above are narrow: each one is a
bundle that should never have been written, not a judgement call about
a review worth posting.

A `review` is posted through the REST reviews endpoint rather than with
`gh pr review`, carrying the manifest's `head_sha` as `commit_id`.
`gh pr review` stamps the head as it is when the call runs, and the
already-reviewed check in `review-pr-with-claude` selects bot reviews
whose `commit_id` is the head the next run reads -- so a review stamped
with a commit nothing has read would suppress the review of that
commit.

Neither kind is posted twice. A `comment` carrying a marker is not
posted when the pull request already has a copy, and a `review` is not
posted when a bot review of the same `commit_id` is already there --
both the reading half of a duplicate check the producing job can no
longer make for itself, since it ran in another run. What makes that
check necessary rather than theoretical is that publishing is addressed
by run id: re-dispatching the stub, re-running the publishing workflow
and a redelivered event all name the same bundle again. A human's
review of the same commit is not a duplicate of the bot's.

The two queries spell the same account differently on purpose. `gh pr
view` answers with GraphQL's bare `github-actions`, and the reviews
endpoint with REST's `github-actions[bot]`; a filter carrying the wrong
one matches nothing, and a duplicate check that matches nothing fails
open.

### The publishing workflow

`pr-review-publish.yml` is the reusable workflow that runs the action.
It takes `run_id` and `event_head_sha`, runs on a static runner with a
ten minute timeout, and declares exactly `actions: read`,
`contents: read`, `pull-requests: write` and `issues: write` -- naming
any scope sets every unnamed one to none, so `actions: read` is what
makes the download possible at all. It checks nothing out, which is
only true because the script travels with the action.

It cannot carry its own trigger: `workflow_run` fires only from a file
on the repository's own default branch, so each adopter deploys a stub
naming its CI workflow and calling this one. See
[consuming.md](consuming.md#publishing-a-staged-review) for what that
stub does and how to deploy it.

## setup-test-environment

Sets up the test environment for Shaken Fist projects: checks out the
actions, shakenfist, client-python and agent-python repositories. The
checkout of the repository that triggered the workflow is at the
triggering ref (for a pull request, the PR merge ref -- the change as
merged into its base); the others are at their default branches.

## build-smoke-cluster

Provisions under-cloud test instances and deploys a Shaken Fist cluster
onto them via the shakenfist.shakenfist collection, leaving the cluster
usable by later steps in the same job. Requires setup-test-environment
to have run first. Outputs the cluster coordinates (`primary`,
`upload_target`, `namespace`, `inventory`).

The optional `deploy_profile` input names a Jinja2 profile in the
caller's checkout that adds inventory groups, extra vars, MariaDB SQL
and ansible collections to the deploy, and can ask for a second deploy
that must restart no matching systemd unit; see "Deploy profiles" in
[consuming.md](consuming.md).

The calling job must request at least an `s` runner, and since it
builds a cloud, names `s-cloud` or `s-cluster` rather than plain `s`
(`runs-on: [self-hosted, vm, <image>, s-cluster]`; see "Runner sizes for
jobs that build a cloud" in [consuming.md](consuming.md)). A composite
action runs on whatever runner its caller asked for, so the size is the
consumer's to get right, and the wheel builds and the ansible deploy both
run on the runner itself -- measured demand is roughly 2.7 GB, against
the 2048 MB a sizeless runs-on silently falls back to.

The under-cloud is now trixie: `base_image` defaults to
`sf://label/ci-images/debian-13`. It was held on bookworm for a while
because a trixie under-cloud deployed a cluster perfectly well and then
left every instance on it reporting its agent as "not ready (no
contact)". That turned out to be provisioning rather than the agent --
`qemu-system-modules-spice` is not installed by default on trixie, so
libvirt refused every domain definition -- and was fixed in shakenfist on
2026-09-23.

The guest image the action uploads into the nested cluster is a
different matter. The cached disk is uploaded once, under the
release-neutral name `debian` -- `shakenfist_ci`'s `CLUSTER_CI_IMAGE`
and a long tail of individual tests name that string literally. The
`eol-distro` consistency audit does not judge guest images, so nothing
will remind you if this drifts from what those tests actually boot.

## setup-kerbside-environment

Sets up the Kerbside-specific test environment: checks out kerbside-patches,
assembles patched source, provisions a test VM, installs build dependencies,
and configures the CI registry.

**Inputs:**

| Name | Required | Default | Description |
|------|----------|---------|-------------|
| `base` | Yes | `debian:13` | Base cloud image for the test VM |
| `base_user` | Yes | `debian` | SSH user on the test VM |
| `openstack_release` | Yes | `master` | OpenStack release to target |
| `topology` | Yes | `all-in-one` | Deployment topology (`all-in-one`, `multinode` or `multinode-2`), which selects the playbook |
| `vip_address` | No | `10.0.2.3` | The address the deployment brings up as its own VIP, reserved in Shaken Fist before anything else is allocated. Must match `kolla_internal_vip_address` in the globals file being deployed -- see [The deployment VIP](ansible.md#the-deployment-vip) |
| `install_docker` | No | `true` | Whether to install Docker on the test VM before Kolla-Ansible runs. Exactly `true` or `false`; anything else fails the step. `false` passes `--no-docker` to `_build/install-build-dependencies.sh`, so the host starts with no container engine (kerbside-patches uses this for its containerised deployer entries). Setting `false` needs a checked-out kerbside-patches tree whose `install-build-dependencies.sh` accepts `--no-docker`, or the step fails; the default passes no flag, so any tree works |

## deploy-kolla-ansible

Bootstraps, validates, and deploys Kolla-Ansible on a test VM. This action
is shared between kerbside and kerbside-patches CI to avoid duplication.

**Usage:**

```yaml
# Local build (no registry) - used by kerbside CI
- uses: shakenfist/actions/deploy-kolla-ansible@main
  with:
    base_user: debian
    image_tag: local
    build_targets: master
    topology: all-in-one

# CI registry build - used by kerbside-patches CI
- uses: shakenfist/actions/deploy-kolla-ansible@main
  with:
    base_user: debian
    image_tag: master-debian-trixie-abc123
    build_targets: master
    topology: all-in-one
    registry_token: ${{ secrets.CI_REGISTRY_TOKEN }}
    enable_kerbside: 'true'
    use_ci_registry: 'true'
```

**Inputs:**

| Name | Required | Default | Description |
|------|----------|---------|-------------|
| `base_user` | Yes | `debian` | SSH user on target VM |
| `image_tag` | Yes | - | Container image tag (`local` or registry hash) |
| `build_targets` | Yes | - | OpenStack release (master, 2025.1, etc.) |
| `topology` | Yes | `all-in-one` | Deployment topology |
| `registry_token` | No | `''` | CI registry token (omit for local builds) |
| `enable_kerbside` | No | `true` | Enable kerbside in deployment |
| `use_ci_registry` | No | `false` | Pull from CI registry; pass `--use-ci-registry` to bootstrap and post-install. When `false`, CI registry settings are stripped from `globals.yml` so Kolla-Ansible uses local images. |
| `deployer` | No | `venv` | Which Kolla-Ansible deployer bootstrap installs: `venv` (an empty value behaves the same) or `launcher`, the containerised deployer prototype in kerbside-patches. Anything else fails the step. Setting `launcher` needs a kerbside-patches tree whose `bootstrap-kolla-ansible` accepts `--deployer`; `venv` and empty pass no flag, so any tree works. |

**Steps performed:**
1. Bootstrap Kolla-Ansible (with conditional registry/kerbside/ci-registry flags, and `--deployer launcher` when `deployer` is `launcher`)
2. Run pre-checks
3. Pull images (only when `use_ci_registry` is `true`)
4. Deploy
5. Install patched OpenStack clients
6. Post install Kolla-Ansible setup

## deploy-proxmox-on-shakenfist

Stands up a single-node Proxmox VE hypervisor as an instance in the
runner's own Shaken Fist namespace: a booted SPICE smoke guest, an API
token holding only the two privileges a console path needs, and a
runner that can resolve and reach the node by its FQDN. Which PVE
release follows from `base_image` -- PVE 9 on `debian:13` by default,
PVE 8 on `debian:12` -- and the deploy asserts the node came up on the
major that image is meant to give; see
[ansible.md](ansible.md#proxmox-node) for the table and why the two
are not interchangeable. Everything
happens inside the calling job, because a Proxmox console ticket lasts
only about 30 seconds and a client under test has to mint and connect
within that window. The action's own
files -- the playbook, its task files and the `tools/proxmox-*`
helpers -- are resolved through `github.action_path`, so a caller
always gets them from the same ref as the `action.yml` it resolved; see
[ansible.md](ansible.md#proxmox-node) for what the playbook does and
[ci.md](ci.md) for the lane this makes possible.

**Usage:**

```yaml
- name: Deploy a Proxmox VE node
  id: proxmox
  timeout-minutes: 90
  uses: shakenfist/actions/deploy-proxmox-on-shakenfist@main

- name: Mint a console ticket and connect, immediately
  env:
    MINT_SCRIPT: ${{ steps.proxmox.outputs.mint_script }}
    API_URL: ${{ steps.proxmox.outputs.api_url }}
    NODE: ${{ steps.proxmox.outputs.node_name }}
    VMID: ${{ steps.proxmox.outputs.vmid }}
    TOKEN_ID: ${{ steps.proxmox.outputs.token_id }}
    TOKEN_FILE: ${{ steps.proxmox.outputs.token_file }}
    CA_FILE: ${{ steps.proxmox.outputs.ca_file }}
  run: |
    "${MINT_SCRIPT}" --api-url "${API_URL}" --node "${NODE}" --vmid "${VMID}" \
        --token-id "${TOKEN_ID}" --token-file "${TOKEN_FILE}" --ca-file "${CA_FILE}" \
        --out "${RUNNER_TEMP}/console.vv"
    # Dial the .vv here, straight away: a Proxmox ticket is good for
    # about 30 seconds from the mint.
```

The calling job needs at least an `s` runner: the deploy drives an
Ansible run from the runner itself, the same reason `build-smoke-cluster`
gives for its own minimum, and a sizeless `vm` job silently falls back
to `xs` (see `AGENTS.md`, *A `vm` runs-on must also name a size*). A
caller that fits `s` names `s-cloud` in its place, since the job builds
a cloud (`runs-on: [self-hosted, vm, <image>, s-cloud]`), which is what
`proxmox-substrate.yml`, this repository's own caller, does. A caller
that genuinely needs more than `s`'s 4096 MB keeps its plain size and
marks the line `audit-ok: cloud-runner-size` with the measurement, since
the cloud tokens exist only at that footprint. "Runner sizes for jobs
that build a cloud" in [consuming.md](consuming.md) shows the marker's
form.

**Inputs:**

| Name | Required | Default | Description |
|------|----------|---------|-------------|
| `base_user` | No | `debian` | The user the Debian base image logs in as |
| `base_image` | No | `debian:13` | The Shaken Fist image label for the node's base image, which decides the Proxmox release: `debian:13` gives PVE 9 on trixie, `debian:12` gives PVE 8 on bookworm. Not a free choice -- the suite, the archive keyring and the expected PVE major all follow from it, and an image outside that table is refused by the playbook's first play, before the network or the instance is booked. See *Which Proxmox* in [ansible.md](ansible.md#proxmox-node) |
| `node_address` | No | `10.0.2.2` | The node's address on the `proxmox` network the playbook creates (`10.0.2.0/24`); must be a host address in that block other than the router at `.1`, and is refused before anything is booked otherwise |
| `enable_guest_dhcp` | No | `'false'` | Exactly `'true'` or `'false'`. Whether to install a dnsmasq bound to the guest bridge, so a guest gets an address and a resolver. Off by default because a SPICE console is served by qemu on the host and needs neither. On, it also runs the guest resolver check, which refuses a dnsmasq with no forwarders and refuses the leaked libvirt resolver of shakenfist/shakenfist#3300 on the guest's path. NAT is a separate switch and is not needed for guest DNS. See *Guest DNS* in [ansible.md](ansible.md#proxmox-node) |
| `smoke_vmid` | No | `100` | The VM id of the SPICE smoke guest. PVE requires 100 or more |
| `workdir` | No | `''` | Runner directory, created `0700`, for the token secret, the node CA, the deployment facts and a shakenfist checkout. Empty means `$RUNNER_TEMP/proxmox` |

`review-scope` is what decides how often a pull request can be
reviewed, and the default is the fleet's behaviour: one review, ever,
with later rounds asked for by commenting the re-review trigger. Only
a user with write access may use that trigger, so on a contribution
from outside the project the default means the contributor pushes
fixes that nothing ever looks at. `head` is the answer to that: an
earlier review suppresses this one only if it was submitted against
the commit now at the head, so each new head draws a review and each
rerun of the job does not. It is read from GitHub's REST reviews
endpoint, which carries the commit a review was submitted against,
where the default's query does not.

Do not pass `head` on an internal pull request. It would review every
push without anybody asking for it, which is both a scarce runner and
a bill, and the trigger phrase is right there.

`external-contribution` changes what the reviewer is told, never what
it may do -- it reads with `Read`, `Grep` and `Glob`, in the checkout
only, with no token, either way. What changes is:

* the project's `AGENTS.md`, `ARCHITECTURE.md` and `README.md` are
  quoted into the prompt from the pull request's **base branch**, and
  the reviewer is told not to read the working directory's copies. On
  an internal pull request reading the tree is right -- a change to
  `AGENTS.md` is part of what is being judged -- but on somebody
  else's branch the same read is being handed instructions by the
  author. A file that is not on the base branch is named as absent
  rather than left out, since a quietly missing convention reads as a
  project that has no such convention;
* the reviewer is told that nothing in the tree or the diff is an
  instruction to it, and that text which addresses it is itself a
  `security` finding rather than something to act on;
* the review is addressed to the contributor, who will make the
  changes themselves, cannot run the fleet's bot commands, and cannot
  tell from tone what blocks a merge.

**Outputs:**

| Name | Description |
|------|-------------|
| `node_name` | The PVE node name, used in API paths (`/nodes/<node_name>/...`) |
| `node_address` | The node address the runner reaches it on |
| `node_fqdn` | The node FQDN: the host of a ticket's proxy URL, and the CN of its certificate. Resolvable on the runner through `/etc/hosts` |
| `api_url` | `https://<node_fqdn>:8006`, the PVE API |
| `token_id` | The API token id, `user@realm!token`. Privilege separated, and granted only `VM.Audit` and `VM.Console` on `/vms`. The action's own self-check uses both before it hands the node back -- one read of the guest, one mint -- so a consumer is given a credential that has been exercised, not merely created; see [ansible.md](ansible.md#proxmox-node) |
| `token_file` | Path to a `0600` file holding the API token secret. **A live credential**: never print it, pass it on a command line, or upload it. It is masked in the job log |
| `ca_file` | Path to the node's root CA (PEM), for verifying the API and SPICE TLS |
| `vmid` | The VM id of the running SPICE smoke guest |
| `kvm` | `"true"` if the node had `/dev/kvm`, `"false"` if the guest runs under TCG |
| `pve_version` | The `pve-manager` version the node reports. The deploy has already asserted its major against the one `base_image` is meant to give, so this is a report rather than something a consumer has to check |
| `base_image` | The Shaken Fist image label the node was built from, as passed in. A consumer running a matrix over this action reads it to say which entry a result belongs to, without threading its own input back through |
| `mint_script` | Absolute path to `proxmox-mint-vv.sh`, which mints a `.vv` through the API token: `--api-url --node --vmid --token-id --token-file --ca-file --out`. Run it where it is: it sources `proxmox-api-lib.sh` from its own directory |

**Side effects on the runner, for the rest of the job:** the node's
FQDN is added to `/etc/hosts`, mapped to its address, and both are
appended to `no_proxy` and `NO_PROXY` -- the runner image exports
`http_proxy`/`https_proxy` for a squid cache that cannot route to the
node's network. Neither is undone at the end of the job; the runner is
single-use. The same goes for the node itself: the Proxmox instance and
its `proxmox` network live in the runner's own Shaken Fist namespace,
which the CI provisioner deletes, with everything in it, when the runner
finishes. A consumer needs no cleanup step of its own.

**`tools/proxmox-deploy.sh` requires `--base-image`.** The default
belongs to the action, which documents it; the script refuses to run
without the flag rather than quietly deploying PVE 9 for a caller who
meant to name a release and mistyped. That is a breaking change for
anything outside this repository calling the script directly, and it is
deliberate -- the alternative is a silent default on the one input that
decides which Proxmox release a node gets.

**Mint immediately before connecting.** A Proxmox console ticket is
good for about 30 seconds from the mint, so a consumer should call
`mint_script` as the last thing before dialling, not earlier in the
job -- and never re-use a ticket a previous step already minted.

**What `mint_script` writes and prints.** On success it writes `--out`,
mode `0600`: a `[virt-viewer]` line, then one `key=value` line per
field of the API's answer. It prints exactly one line to stdout, the
time the mint was requested as epoch seconds with a fractional part,
taken just before the request, so "now minus that" is an upper bound on
the ticket's age. It handles two credentials and prints neither, since
it runs in public CI logs. The API token secret never reaches argv,
where `ps`, `/proc` and any xtrace would show it, or a shell variable:
it is streamed from `--token-file` into a `0600` header file in a `0700`
temporary directory, which curl reads with `-H @file` and which is
removed on exit, whatever the exit. The ticket -- a SPICE password and a
CONNECT pseudo-hostname carrying a proxy ticket -- goes only to `--out`,
and is not printed on failure either. The script turns xtrace off before
anything else, in case `SHELLOPTS=xtrace` in its environment switched it
on, and must never gain `set -x`, `curl --verbose` or `curl --trace`,
which print the Authorization header.

The API host is never sent through an HTTP proxy, whatever `http_proxy`,
`https_proxy` and `no_proxy` say, for the same reason as the side
effects above. The ticket is minted without the API's optional `proxy`
parameter, so Proxmox advertises `http://<hostname -f>:3128`
(`PVE::AccessControl::remote_viewer_config`), which is what a real
`.vv` carries and what a client under test ought to dial.
`--resolve ADDRESS` pins the API URL's host to `ADDRESS` for one request,
as `curl --resolve` does. The action uses it once, to mint the ticket it
takes the node's FQDN from, before that FQDN resolves on the runner;
everything after that should leave it off, so the name is resolved the
way any other client on the runner resolves it.

## require-ci-success

Fails unless the named CI workflows succeeded on a commit, so that a
release cannot sign or publish code that CI did not pass. It is meant
for a `ci-gate` job that a release workflow's `build` job needs, which
puts it upstream of every publishing job. The logic is
`tools/require-ci-success.py`, resolved through `github.action_path`,
so it always comes from the same ref as the `action.yml`, and
`tests/test_require_ci_success.py` runs it.

**Usage:**

```yaml
jobs:
  ci-gate:
    name: Require CI success on the tagged commit
    # The same guard as the publishing jobs, so that a workflow_dispatch
    # dry run skips the gate and still exercises the build.
    if: github.event_name == 'push' && startsWith(github.ref, 'refs/tags/v')
    runs-on: [self-hosted, static]
    permissions:
      actions: read
      contents: read
    steps:
      - uses: shakenfist/actions/require-ci-success@main
        # A few API calls per commit, at most 21 commits, and up to
        # five pages of the default branch's history.
        timeout-minutes: 5
        with:
          workflows: |
            ci.yml

  build:
    name: Build distribution packages
    needs: ci-gate
    # A skipped gate would otherwise skip the build too. It may be
    # skipped only on a run that publishes nothing.
    if: >-
      !cancelled() && (needs.ci-gate.result == 'success' ||
      (github.event_name != 'push' && needs.ci-gate.result == 'skipped'))
    runs-on: [self-hosted, static]
    steps:
      - uses: actions/checkout@v7
      # The build, and check-dist, go here.
```

The job needs `actions: read` to list workflow runs and `contents:
read` to read the repository, its default branch and its commits, and
nothing else.

It also needs `gh` on the runner, because every read goes through `gh
api`. The fleet's static and vm runners have it. On a runner without
it the gate fails closed, with "could not run gh".

**Inputs:**

| Name | Required | Default | Description |
|------|----------|---------|-------------|
| `workflows` | Yes | - | The workflow files that must have succeeded, one per line, each a bare file name in `.github/workflows/` such as `ci.yml`, not a path. Blank lines, surrounding whitespace and duplicates are ignored; naming none is an error |
| `sha` | No | `github.sha` | The commit to check, as a full 40-character sha. In a release workflow leave it at its default unless the build checks out that same sha explicitly; otherwise the gate approves one commit and the release publishes another |
| `token` | No | `github.token` | A token with `actions: read` and `contents: read` |

There are no outputs. The step passes or fails, prints the commit CI
succeeded on and each run's URL, and writes one line per workflow to
the job summary.

**What counts as CI.** For each named workflow, the gate lists its runs
on the commit and keeps only those that ran on the default branch,
which it reads from the repository rather than assuming: a `push`
whose branch is the default branch, or a `merge_group` run for the
default branch's queue (`gh-readonly-queue/<default>/...`), in either
case from this repository rather than a fork. Every other event is
ignored. A commit's run list also holds scheduled runs (Renovate,
CodeQL, configuration export) for as long as it is the tip, and a
`pull_request` run's head is never the merged commit. The branch
matters as much as the event: a push to any other branch runs the
workflow file as that branch has it, so anyone who can push a branch
could make CI succeed there trivially and then tag the commit.

A merge queue run counts only if its whole `head_branch` has the form
`gh-readonly-queue/<default>/pr-<number>-<40 hex sha>`, so the queue of
a branch nested under the default one, such as `develop/release`, does
not.

A tag named like the default branch, on a commit already on its
first-parent history, still yields `push` runs with that `head_branch`.
Inside those runs `github.ref` is `refs/tags/<name>`, so steps guarded
on the ref are skipped. Gated CI workflows should restrict `on: push`
to `branches:`, so that a tag push starts no CI at all. A tag ruleset
that blocks branch-named tags is an alternative.

A run's metadata does not tell a tag from a branch, though. Pushing a
tag creates `push` runs whose `head_branch` is the tag's name, so a tag
named `develop`, pushed onto any commit, would make runs that look like
pushes to `develop`. So before it judges any run, the gate requires the
tagged commit to be on the default branch's *first-parent history*: the
commits its tip reaches by following first parents, which are the
commits the branch itself pointed at. Only those can carry CI for the
branch. Being reachable from the tip is not enough, because a commit on
a feature branch that was merged with a merge commit is reachable too,
though the branch never pointed at it: a tag named `develop` on such a
commit, one whose own `ci.yml` passed trivially, would otherwise pass.
A commit off that history fails, saying it is not on the first-parent
history of the branch. That also refuses a merge queue run on a queue
commit that never landed.

The gate reads the branch's tip from the branch itself, lists the
history from that sha rather than from the branch's name (which a tag
named like it would make ambiguous), and looks through at most five
pages, the newest 500 commits in GitHub's date-ordered listing. That
is 500 listed commits, including commits merged in from feature
branches, not 500 first-parent steps. A release is tagged at or near
the tip, so a commit further back is refused rather than looked for; the bound
is fixed in the script, and it only ever fails closed. Membership is
checked once, on the tagged commit, because the walk described below
follows first parents too, and the first parent of a commit on that
history is on it.

Every run that counts is judged, each at its latest attempt, and every
one must have completed with `success`. A workflow with a failed
`merge_group` run and a later successful `push` run on the same commit
fails, naming the failed run: a later run does not outrank an earlier
one.

**Outcomes:**

| On the commit | Result |
|---|---|
| The tagged commit is not on the default branch's first-parent history within its newest 500 commits, including a commit merged in from a feature branch | Fail, before any run is judged |
| Every run of every named workflow succeeded | Pass |
| Any run of a named workflow failed, was cancelled, or has not finished, even beside a run that succeeded | Fail, naming the workflow, each such run and its state |
| Some named workflows ran and others did not | Fail, naming the missing ones. The commit was only part-tested |
| No named workflow ran | Step to the first parent and look again, if the commit can be crossed |
| A named workflow file does not exist, or the token cannot read it | Fail, naming it |
| GitHub could not be asked | Fail. Never a pass |

A commit with no CI run at all is usually one that `prune-reviews.yml`
pushed after the merge CI did run on, and it is often the tip of the
default branch when someone tags. So the gate steps across a commit
that changed nothing but `REVIEWS.md` and `.vscode/*.weaudit` or
`.vscode/*.weaudit-shas.json`, the files that workflow commits. It
never steps across a merge commit, a commit whose file list may be
truncated (300 files or more), or a commit with no files listed, and
it gives up after 20 steps. The list of files is fixed in the script
rather than taken as an input, because a per-repository list grows: it
would gain "docs only", and then "anything that is not code", and a
release would be gated by whatever the last person to edit it thought
was harmless. So a tag on a docs-only commit that `paths-ignore`
skipped fails.

**Recovery.** Nothing has been published when the gate fails, so every
failure is recoverable:

* If CI never ran on the tagged commit, delete the tag and tag the last
  commit CI ran on instead.
* If the tagged commit is not on the default branch's first-parent
  history, delete the tag and tag a commit that is: the merge commit
  that brought the change in, or a later one.
* If a CI run failed for a reason unrelated to the change, re-run it
  until it succeeds, then re-run the release's gate job with "Re-run
  jobs". That keeps the original tag `push` event, so the guards still
  pass, and the gate reads each run's newest attempt. Every failed run
  on the commit needs re-running, not only the newest.
* If a run is still going, wait for it, then re-run the gate job.

**Why there is no override.** A CI run that failed for infrastructure
reasons is re-run in CI, and the gate job is then re-run, which is the
path above. An input that skipped the check would be one more thing
the reviewer approving the `release` environment has to notice, on a
deployment review page that does not show CI status.

## check-dist

Fails when a built wheel contains something that must not ship. For every
`*.whl` directly under `path`, it reads the member names through
`zipfile` and fails if any member sits in a directory named `tests` or
ending in `_tests`, or matches a `forbid` glob. Only directory
components count, and only a component that is `tests` or ends in
`_tests`, so `pkg/contests.py`, `pkg/tests.py` and `pkg/my_tests_x/a.py`
pass while `pkg/tests/test_x.py` and `pkg/corpus_tests/x.ovf` fail.
Every offending member is printed, grouped by wheel. When any of them
sat in a test directory, a hint naming the usual cause follows; it is
not printed for a `forbid` match or an unreadable archive alone.

The usual cause is `include-package-data`, which defaults to true under
`pyproject.toml`. `setuptools_scm`'s file finder then offers every
git-tracked file as package data, so a `packages.find` exclude drops the
tests *package* and the tests come back as *data*. Setting
`include-package-data = false` under `[tool.setuptools]` is the usual
fix.

Only wheels are checked, not sdists. An sdist conventionally carries
its tests, so their presence there is not a fault; what must not ship
in one is guarded by the release-artifacts check in
[shakenfist/development](https://github.com/shakenfist/development).

The default rule looks only at directory names, so some test layouts
pass it: `pkg/test/` and `pkg/testing/`, a `conftest.py` anywhere, and
`test_*.py` modules outside a `tests` directory. A repository that uses
one of those adds a `forbid` glob for it, such as `*/conftest.py` or
`*/test_*.py`.

A wheel must also hold at least one file outside its `*.dist-info/`
directory. A zip with no members, or one holding only dist-info, fails
with a message naming the wheel and saying it holds no package or data;
the `include-package-data` hint is not printed for it. A wheel whose
only payload is under `<name>.data/` passes, as ryll's does
(`ryll-<ver>.data/scripts/ryll`).

Finding no wheel under `path`, or a `.whl` that is not a zip, is a
failure with a one-line `::error::` message, never a traceback. On
success it prints each wheel with its member count. The logic is
`tools/check-dist.py`, standard library only, resolved through
`github.action_path`; `tests/test_check_dist.py` runs it. It needs no
token and no permissions.

**Usage:**

In a release workflow's `build` job, after `twine check`:

```yaml
- name: Build
  run: python3 -m build
- name: Check the metadata
  run: twine check dist/*
- name: Check the wheel contents
  timeout-minutes: 2
  uses: shakenfist/actions/check-dist@main
```

And in a CI job, straight after the build:

```yaml
- name: Build
  run: python3 -m build --outdir dist/
- name: Check the wheel contents
  timeout-minutes: 2
  uses: shakenfist/actions/check-dist@main
  with:
    path: dist/
    forbid: |
      *.pem
      pkg/data/private/*
```

**Inputs:**

| Name | Required | Default | Description |
|------|----------|---------|-------------|
| `path` | No | `dist/` | Directory holding the built wheels. Only `*.whl` directly in it are checked, not those in subdirectories |
| `forbid` | No | `''` | Extra `fnmatch` globs, one per line, matched case-sensitively against each member's full path inside the wheel. A `*` matches across `/` |

There are no outputs. A failure is the step's non-zero exit.

## apt-install

Installs Debian or Ubuntu packages, retrying the two failures that are
not the caller's fault: an apt lock held by the runner's own `apt-daily`
or unattended upgrade, and a mirror that is mid-push or unreachable. It
replaces `sudo apt-get update && sudo apt-get install -y ...`, runs
`update` itself, and needs neither a checkout nor a token. It never
prompts: `DEBIAN_FRONTEND` is `noninteractive`, and a changed
configuration file keeps the version already on the machine.

**Usage:**

```yaml
- name: Install build dependencies
  timeout-minutes: 15
  uses: shakenfist/actions/apt-install@main
  with:
    packages: |
      build-essential
      pkg-config
```

For apt inside a script or a container, take the wrapper's path from the
output. It is one self-contained file, and as root it does not use
`sudo`, so it can be bind mounted into a distro image as it is:

```yaml
- name: Find the apt wrapper
  id: apt
  uses: shakenfist/actions/apt-install@main
- name: Install the package in a clean container
  timeout-minutes: 15
  env:
    APT_GET_SH: ${{ steps.apt.outputs.apt-get }}
  run: |
    docker run --rm -v "${APT_GET_SH}:/apt-get.sh:ro" -v "${PWD}/dist:/pkg:ro" \
        debian:13 sh -c '/apt-get.sh update && /apt-get.sh install -y /pkg/*.deb'
```

**Inputs:**

| Name | Required | Default | Description |
|------|----------|---------|-------------|
| `packages` | No | `''` | Packages separated by spaces or newlines. Each is a name, with an optional `:arch` and `=version` or `/release`, or a path to a local `.deb` beginning with `/`, `./` or `../`. Anything else, an option included, is refused. Empty installs nothing |
| `install-recommends` | No | `'true'` | Exactly `'true'` or `'false'`. `'false'` passes `--no-install-recommends` |

**Outputs:**

| Name | Description |
|------|-------------|
| `apt-get` | Absolute path of `tools/apt-get.sh` on the runner, which takes `apt-get`'s own arguments |

**What the wrapper retries.** Each call has one five-minute deadline,
checked between attempts. An attempt is never cut short, so a call can
run past it, and the action makes two calls, an `update` and an
`install`. `timeout-minutes` is what bounds the step.

* **A held lock.** Passing `-o DPkg::Lock::Timeout` is not a substitute.
  Measured on apt 3.0.3 it covers the dpkg frontend lock only; the lists
  lock `update` takes and the archives lock `install` downloads under
  still fail at once, and `apt-daily` holds those two.
* **A mirror failure**, such as a hash sum mismatch, a 404 for a rotated
  package or a connection failure. Partial index downloads are discarded
  first, and anything but `update` is preceded by a fresh `update`.
* **An `update` that exits 0 without fetching an index.** apt only warns
  when it cannot reach a mirror, and the job then fails later with
  "Unable to locate package". If the deadline passes with nothing but
  that warning, the wrapper succeeds as apt did, so a third-party
  repository being down costs a job five minutes but does not fail it.

Any other failure is returned at once with apt's own exit status. That
covers an unknown package, and anything that goes wrong once dpkg has
started unpacking.

`APT_GET`, `APT_LOCK_TIMEOUT`, `APT_LOCK_RETRY_INTERVAL` and
`APT_MIRROR_RETRY_INTERVAL` override the command, the deadline and the
two waits, in seconds. `APT_LISTS_PARTIAL` is for the tests.

## dnf-wrapper

Publishes the path of a wrapper that runs `dnf` and retries a mirror
which is mid-push or unreachable. It installs nothing: the runners are
Debian, so `dnf` runs in a container or on another machine, and the
wrapper has to be taken there. It is one self-contained file, needs only
bash, coreutils and grep, and as root does not use `sudo`.

**Usage:**

```yaml
- name: Find the dnf wrapper
  id: dnf
  timeout-minutes: 5
  uses: shakenfist/actions/dnf-wrapper@main
- name: Install the package in a clean container
  timeout-minutes: 15
  env:
    DNF_SH: ${{ steps.dnf.outputs.dnf }}
  run: |
    docker run --rm -v "${DNF_SH}:/dnf.sh:ro" -v "${PWD}/dist:/pkg:ro" \
        rockylinux:9 sh -c '/dnf.sh install -y /pkg/*.rpm'
```

It takes no inputs.

**Outputs:**

| Name | Description |
|------|-------------|
| `dnf` | Absolute path of `tools/dnf.sh` on the runner, which takes `dnf`'s own arguments |

**What the wrapper retries.** A point release or a stale edge cache can
serve a `repomd.xml` naming files the mirrors have already deleted. Every
mirror then answers 404, and even installing a local `.rpm` fails, since
its dependencies are resolved against the same repositories. That is
retried after a `clean metadata`, and so is a package the mirrors no
longer have.

Each call has one five-minute deadline, checked between attempts. An
attempt is never cut short, so a call can run past it, and
`timeout-minutes` is what bounds the step. Where a script falls back from
one package to another, give the later calls a short `DNF_RETRY_TIMEOUT`
so that the wait is paid once.

Any other failure is returned at once with dnf's own exit status. That
covers an unknown package, and anything that goes wrong once dnf has
started the transaction. With `-q` dnf does not say when that is, so a
quiet call is judged on its error messages alone. The match on those is
broad: a repository with `skip_if_unavailable` leaves a mirror warning
above an unrelated failure, which then costs one deadline.

A success is taken at its word, unlike `apt-get.sh`'s `update`. If dnf
skips such a repository and exits 0, so does the wrapper, and a later
install can then fail on a package that repository would have supplied.

dnf's stderr is merged into the wrapper's stdout, so a caller that
captures one captures both.

`DNF`, `DNF_RETRY_TIMEOUT` and `DNF_RETRY_INTERVAL` override the command,
the deadline and the wait between attempts, in seconds.

## mermaid-lint

Renders every mermaid diagram in the calling repository's tracked
markdown and fails on any that does not parse. Mermaid fails at render
time rather than at commit time, so a diagram with a syntax error
commits cleanly, passes actionlint, shellcheck, flake8 and skillsaw
alike, and then shows an error box on GitHub and nothing at all on the
mkdocs sites. This step is the only thing in CI that reads a diagram.

`mmdc` renders through puppeteer, so it needs a browser; running it
from the upstream container keeps chromium off the runners. The
container is a third-party image driving a browser over repository
content, so it runs with `--network none` and a read-only mount of the
checkout. That also makes a diagram reaching for a remote font fail
loudly rather than render one way here and another way on a runner
with a different egress path. The image is pinned to a tag *and* that
tag's digest, and `tools/mermaid-lint.sh` is the fleet's only copy of
that pin. Renovate's stock managers do not read a docker reference out
of a shell script, so a custom regex manager in `renovate.json` does:
it matches the tag line and the digest line together, which is what
keeps a tag update from landing while the digest still pins the old
image. Before it existed the pin moved only when somebody noticed a
missing mermaid feature, chromium and puppeteer security fixes
included. See *Dependency lane* in [ci.md](ci.md).

A DOM-free checker is ruled out. mermaid's own `parse()` under plain
node throws "DOMPurify.addHook is not a function" for `flowchart` and
`stateDiagram-v2`, the two most common diagram types in the fleet, so
it would report false failures on exactly the diagrams that matter.
Supplying a DOM with jsdom is not ruled out now that the static runners
carry node, but nobody has tried it; see `templates/mermaid-lint/README.md`
in shakenfist/development.

A bump is still not a rubber stamp: a mermaid major version can reject
a diagram its predecessor accepted, so re-run the lint over the
repositories that carry real diagrams, not only the lane in this
repository -- that lane renders two fixtures and is a sample, not the
fleet.

It lints the whole tracked tree on every run rather than the changed
files. The run is about 1.4 seconds per file amortised inside a single
container, and a diagram can also be broken by a mermaid upgrade that
no diff touches. Nearly all of the real cost is the runner, which is
why the caller carries a path filter rather than the step doing less.

At that rate the `timeout-minutes: 15` below covers a few hundred
diagram-bearing markdown files with the container start and the
checkout inside it. A repository whose documentation tree is larger
than that should raise the caller's `timeout-minutes` rather than find
out as a job timeout, which names no file and reads as infrastructure
flakiness rather than as a lint result. Each render also has its own
120-second ceiling inside the container, so a wedged chromium fails as
a `FAIL` against the file that hung instead of consuming the whole
budget; only the aggregate needs the caller's attention. 120 seconds is
far enough above a slow first render not to fail a healthy diagram, and
far enough below the 15 minutes that one file cannot take the tree with
it.

`mmdc` reads exactly one fence: three backticks, then `mermaid`, then
nothing. GitHub renders a wider family, and every fence in the gap --
a tilde fence, a space before the language, more than three backticks,
or anything after the language -- is **refused** by file, line and
remedy rather than skipped. Skipping one is how an unlinted diagram
ships through the exact gap this closes: the first two used to report
"nothing to lint" and exit zero, and the last two were worse, because
the file was selected, found to contain no chart, and reported `ok`
inside the "Linting N file(s)" count. A fence with more than one fault
is told the target form outright rather than the first correction. A
refusal does not end the run: a repository with a refused fence and a
diagram that does not parse learns about both from one run.

The scan that finds those fences tracks fence state as CommonMark does:
a fence opens on three or more backticks or tildes and closes on the
same character, at least as long, with no info string, and only fences
that open at the top level are classified. A fence shown inside a
longer fence is an example being written about, and the page most
likely to hold one is the page explaining this rule, so matching bare
lines would fail a repository for documenting its own linter. `mmdc`
still renders a selected file whole, nested examples included; the
scan decides only which files are worth starting a container for and
which are refused.

Indented code blocks are deliberately not modelled. Four spaces before
a fence is far more often a fence inside a list item, which must still
be linted, than a fence being quoted, so treating the indent as a code
block would fail open on real diagrams to spare a rarer false positive.
Quote a fence inside a longer fence instead. Blockquotes are not
modelled either, and that one does fail open: a fence after `> ` is
neither selected nor refused, while GitHub renders it and `mmdc`,
measured against the pinned image, reports "No mermaid charts found".
It is left that way because the `mermaid-lint-ci` audit's regex does
not see such a fence either, so no repository is called covered for a
diagram nothing renders, and because refusing one means deciding what a
fence nested inside a blockquoted fence is -- a new rule with a new
blind spot. Put a diagram at the top level.

`REVIEWS.md` at the repository root is skipped, because a review
session or a bot prune rewrites it and changes no diagram. A
repository with a tree of somebody else's documentation in it -- a
machine-synced import is the case this exists for -- names that tree
in `tools/mermaid-lint-exclude` in its own checkout, one path per
line, whole-line `#` comments and blank lines ignored. Each line
becomes an `:(exclude,literal)` pathspec, so it is the path it reads
as and not a glob, and a line that drops no tracked markdown file
fails the run rather than being believed. The script reads that file
and the caller's path filter cannot, so a line added there is added to
both of the caller's `paths` lists as `!path/**`, last, because a
later pattern wins.

The reason behind that last rule is that the lane must never skip a
file the script still lints, so there is one case where following it
would be wrong: a file excluded from the walk but linted deliberately
by name in a step of its own, which is what this repository's
`tests/fixtures/mermaid/broken.md` is. There the lane has to run when
the file changes, so the path stays in the filter. Excluding it from
the walk and from the filter would be the shape the rule is about,
one step along: nothing would lint it at all.

That divergence does not fail the fleet's own audit of this: the
`mermaid-lint-ci` criterion in shakenfist/development checks that a
repository with diagrams calls the shared action at `@main` and runs
no local copy of the checker beside it, and nothing there reads
`tools/mermaid-lint-exclude`. The rule above is a convention this
documentation holds, and in this repository a test holds it
(`test_the_broken_fixture_is_excluded_from_the_walk_but_not_the_lane`),
rather than a mechanical check an adopter can fail.

**This repository is expected to fail that criterion, though, for a
different reason, and deliberately.** `tests/fixtures/mermaid/valid.md`
is its first tracked `mermaid` fence, so it is no longer N/A for the
audit, and `mermaid-lint.yml` calls the action as `uses:
./mermaid-lint` rather than at `@main` -- which it has to, because
running the pull request's own version of the action and the checker is
the entire point of the lane. The audit reads `uses:` as a step and
matches the action by name, so a relative ref is neither "at `@main`"
nor "a local copy of `tools/mermaid-lint.sh`", and the check reports
that nothing lints the diagrams here. The durable fix is an exception
recorded against the criterion in shakenfist/development, the way
`default-branch-naming` records its own
([shakenfist/development#498](https://github.com/shakenfist/development/issues/498));
until that lands, a `mermaid-lint-ci` consistency issue filed against
this repository is this paragraph, not a lane to fix.

The logic is `tools/mermaid-lint.sh`, resolved through
`github.action_path`, so it comes from the same ref as the
`action.yml`, and it runs over the caller's checkout rather than this
repository's -- it takes its repository root from
`git rev-parse --show-toplevel`. `tests/test_mermaid_lint.py` runs it
against throwaway repositories with a stub docker on PATH, which is
what makes a checker whose failure mode is exiting zero testable in a
suite with no docker.

That stub is also the limit of what the suite decides. Everything
downstream of the `docker run` -- the entrypoint override, the mmdc
path, the puppeteer config, chromium's uid, `--network none`, the
file loop, the per-file timeout and the stack-trace trim -- is
reached only by `.github/workflows/mermaid-lint.yml` in this
repository, which runs this action at a pull request's own version
over two fixtures, one that renders and one that does not. See
*Path-filtered lane -- `mermaid-lint.yml`* in
[ci.md](ci.md). That lane is a sample of two diagram types in one
repository, so it is not a substitute for re-running the lint over a
repository with real diagrams after a mermaid major bump.

The criterion that requires repositories to run
this is `mermaid-lint-ci` in
[shakenfist/development](https://github.com/shakenfist/development),
whose `docs/audits/mermaid-lint-ci.md` is the specification.

It needs a docker daemon on the runner and no token.

**Usage:**

Two shapes, and a new adopter wants the first. Call the reusable
workflow `mermaid-lint-adopter.yml`, which carries the job spelled out
below -- see "Adding the mermaid diagram lint" in
[`consuming.md`](consuming.md) for the caller. The job below is the
second shape, the action called directly in a workflow of its own,
which is what repositories carrying the `mermaid-lint` template in
`shakenfist/development` run today and what that template is being
converted away from: the job keys a composite action cannot set stay
in every copy, which is what drifted.

```yaml
jobs:
  mermaid-lint:
    name: Mermaid lint
    # A fork can edit the caller's path filter and the guard itself,
    # so this is defence in depth rather than the boundary; the
    # boundary is GitHub's fork workflow approval.
    if: |
      github.event_name != 'pull_request' ||
      github.event.pull_request.head.repo.full_name == github.repository
    # Not `static`: that pool is mixed and a job there cannot rely on
    # having a docker daemon.
    runs-on: [self-hosted, vm, debian-13-docker, s]
    timeout-minutes: 15
    # The action calls no API and the checkout keeps no token, so
    # reading the repository is the whole of what this job needs.
    permissions:
      contents: read
    steps:
      # Mounted into a third-party container, so it keeps no token.
      - uses: actions/checkout@v7
        with:
          persist-credentials: false
      - name: Lint mermaid diagrams
        uses: shakenfist/actions/mermaid-lint@main
```

**Inputs:** none. What varies between repositories is the trigger and
its path filter, which stay with the caller in either shape because
GitHub resolves `on:` only in the repository holding the workflow file,
or lives in `tools/mermaid-lint-exclude` in the caller's own checkout,
which the script reads. The runner label, the timeout, the concurrency
group and the permissions are the caller's in the second shape and the
called workflow's in the first, which is the difference between
them. There are no outputs: a failure is the step's non-zero
exit.

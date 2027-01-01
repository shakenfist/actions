Thanks for your work on this. I appreciate it. Some final
checks before I push.

## How to use this runbook

This repository is not a service and not a package. It is the
composite actions, reusable workflows and helper scripts that
every Shaken Fist repository runs in CI, and every one of them
resolves it at `@main`, unpinned. A merge here is a deploy to the
whole fleet on its next CI run, with nothing in between, and a
pull request cannot integration-test most of what it changes:
`uses:` takes no expression, so nothing can be pointed at the
branch (`docs/ci.md` explains why, and names the one action that
is the exception). `canary.yml` bounds how long a bad merge goes
unnoticed after it lands; it does not stop one landing. This
checklist is the gate that comes before the push instead, and
the briefs below are written for that blast radius.

The audit splits into two waves:

**Wave 1 -- mechanical.** Lint, the unit tests, the secret scan,
then the grep-level checks on the diff. Always run wave 1 first;
wave 2 is only worth spending on if wave 1 passes.

**Wave 2 -- judgment.** Four independent sub-agents that read
code and apply judgment. They can be spawned in parallel.

The management session reviews all findings, fixes any issues,
and confirms the push.

<!-- shared-block: audit-range-rule v1 -->
Audit range (shared block; do not edit -- the canonical copy lives
in shakenfist/development at
`templates/shared-blocks/audit-range-rule.md`):

- Fetch first. The default range runs from the remote-tracking
  default branch to `HEAD`, with three dots. Never diff against a
  local branch: a stale one silently adds other people's work to the
  audit.
- Write each command's range as
  `"${AUDIT_RANGE:-origin/<default-branch>...HEAD}"`, with this
  repository's default branch spelled out. A bare `$AUDIT_RANGE`
  that is unset leaves `git diff` comparing the working tree with
  the index, which is empty on a clean checkout, so every check
  passes over nothing.
- Work that has already landed is outside the default range. Audit
  it from its recorded landings: `<sha>^1..<sha>` for a merge
  commit, `<first>^..<last>` for commits that landed directly. Read
  several landings one at a time and pool the findings, or read the
  union of their diffs. Never use one span from the first landing to
  the last: it also holds unrelated work.
- A sub-agent's shell inherits nothing. Give every reviewer the
  resolved range, or a patch file made from it, including when
  another document sends a reviewer to a brief in this file.
- Every review reports the insertions and deletions it read. An
  empty diff, or totals that do not match the range, means the work
  was not audited, not that it passed.
<!-- shared-block-end -->

Every diff command below reads its range from `AUDIT_RANGE`,
defaulting to `origin/main...HEAD`.

Landed work matters more here than in most repositories, because
plans in other repositories land phases here. A plan whose
push-audit phase reaches a phase that merged in this repository
audits that merge with this runbook, against this repository's
conventions, and cites the result -- it does not audit it with its
own.

For wave 2 the management session substitutes the concrete range
for the expansion in each brief, and a report whose totals do not
match the range is re-run rather than triaged: it is the one check
on this that does not depend on the agent noticing its own mistake.

## Wave 1: Mechanical checks

There is no `tox` and no `pyproject.toml` here, deliberately --
see `AGENTS.md` -- so wave 1 is four commands rather than one:

```
# actionlint over .github/workflows/, shellcheck at error severity,
# flake8, skillsaw, check-yaml and the hygiene hooks, plus the unit
# tests. ci.yml runs the same command on every pull request
pre-commit run --all-files

# The unit tests on their own, verbosely. pre-commit runs them too,
# but only prints them on failure; this is the run whose count of
# tests you can read. Needs PyYAML and Jinja2 (python3-yaml,
# python3-jinja2)
python3 -m unittest discover -s tests -t . --verbose

# Secret scan over history reachable from HEAD, with a positive
# control. Needs gitleaks and a full clone, not a shallow one
tools/gitleaks-scan.sh

# ansible's own --syntax-check over the playbooks in ansible/.
# pre-commit's check-yaml only parses them; this resolves module
# names, so it needs ansible.posix and the shakenfist.shakenfist
# collection installed. Run it whenever the diff touches ansible/,
# on a machine that has them, and say so if you could not
tools/ansible-syntax-check.sh
```

Then the grep-level checks on the diff:

```
git fetch origin

# Lines over 120 characters in new Python
git diff "${AUDIT_RANGE:-origin/main...HEAD}" -- '*.py' | grep -nE '^\+[^+].{120,}'

# Touched source files long enough for `source-file-size` in 2a to
# be worth raising, with their length before the change beside it:
# growth of a file over 800 lines is a question, and a file that
# grows past its baseline entry's 5% headroom, or newly crosses
# 1500, needs the stated reason the block asks for. Judging it is
# wave 2's job; this only produces the numbers. YAML is listed
# because here the workflow is the executable artifact, and
# smoke-cluster.yml is the file most often touched. Both lengths
# come from git, not the worktree, so a two-dot AUDIT_RANGE over
# landed commits measures those commits. --diff-filter=d leaves out
# deleted paths. A new file has no "before" and shows 0, and so does
# a renamed one: --no-renames lists it as an addition, so check
# `git diff --stat -M` before reading a (was 0) as new code. If either
# end of the range does not resolve -- an unfetched ref, or a
# merge-base that fails -- nothing is listed and the error says so,
# rather than every "before" silently reading the index. -z keeps
# unusual path names unquoted. A file is listed when either end is
# over 800, so one that shrank below the line is listed too: a
# shrink is where the reviewer checks that rationale comments were
# not what went
RANGE="${AUDIT_RANGE:-origin/main...HEAD}"
case "${RANGE}" in
    *...*) BASE=$(git merge-base "${RANGE%%...*}" "${RANGE##*...}") ;;
    *) BASE="${RANGE%%..*}" ;;
esac
END="${RANGE##*..}"
if ! git rev-parse -q --verify "${BASE}^{commit}" > /dev/null ||
        ! git rev-parse -q --verify "${END}^{commit}" > /dev/null; then
    echo "size listing: cannot resolve ${RANGE}; nothing listed" >&2
else
    git diff --name-only -z --no-renames --diff-filter=d "${RANGE}" \
            -- '*.py' '*.sh' '*.yml' |
        while IFS= read -r -d '' f; do
            after=$(git show "${END}:${f}" | wc -l)
            before=$(git show "${BASE}:${f}" 2> /dev/null | wc -l)
            if [ "${after}" -gt 800 ] || [ "${before}" -gt 800 ]; then
                echo "${after} (was ${before}) ${f}"
            fi
        done | sort -rn
fi

# shellcheck at its default severity over the touched shell.
# pre-commit gates at error only because of a pre-existing backlog;
# a change must not add findings at any level. tools/run_remote has
# no extension, so it is named explicitly. Where shellcheck is not on
# PATH, pre-commit has installed one in its own cache. The tree's
# existing warnings are backlog; only findings on lines the diff
# touched are findings against the change
SC=$(command -v shellcheck || \
    find ~/.cache/pre-commit -path '*/bin/shellcheck' -type f | head -1)
git diff --name-only -z --diff-filter=d \
    "${AUDIT_RANGE:-origin/main...HEAD}" -- '*.sh' 'tools/run_remote' | \
    xargs -0r "${SC}"

# Interface removed from an action or a reusable workflow. Callers
# resolve both at @main, so a removed or renamed input, output or key
# fails a consumer branch nobody touched. Report only: a removed key
# also matches here when it was never an input, and the management
# session says which hits are interface
git diff "${AUDIT_RANGE:-origin/main...HEAD}" -- '*/action.yml' | \
    grep -nE '^-  [a-z][a-z0-9_-]*:\s*$'
git diff "${AUDIT_RANGE:-origin/main...HEAD}" -- \
    '.github/workflows/smoke-cluster.yml' \
    '.github/workflows/pr-auto-review.yml' \
    '.github/workflows/export-repo-config.yml' \
    '.github/workflows/issue-link-check.yml' | \
    grep -nE '^-      [a-z][a-z0-9_-]*:\s*$'

# Inventory groups removed. Consumer playbooks name these groups,
# and the legacy names are kept until every consumer has moved
git diff "${AUDIT_RANGE:-origin/main...HEAD}" -- 'tools/ci-make-inventory.py' | grep -nE '^-'

# Rules from AGENTS.md that a grep can see: no secrets: inherit,
# even in a usage example; no timeout-minutes inside a composite
# action; every new runs-on checked against the label rules
git diff "${AUDIT_RANGE:-origin/main...HEAD}" | grep -nE '^\+.*secrets:\s*inherit'
git diff "${AUDIT_RANGE:-origin/main...HEAD}" -- '*/action.yml' | grep -nE '^\+.*timeout-minutes'
git diff "${AUDIT_RANGE:-origin/main...HEAD}" -- '*.yml' | grep -nE '^\+.*runs-on'

# Hand edits to generated review files. REVIEWS.md and everything
# under .vscode/ except review-scope.toml are written by
# tools/review-tracking.sh
git diff "${AUDIT_RANGE:-origin/main...HEAD}" --name-only -- \
    'REVIEWS.md' '.vscode/' ':!.vscode/review-scope.toml'

# TODO / FIXME / HACK / XXX, and new suppressions. A new shellcheck
# disable must carry a comment saying why the expansion is intended
git diff "${AUDIT_RANGE:-origin/main...HEAD}" | \
    grep -nE '^\+.*\b(TODO|FIXME|HACK|XXX)\b'
git diff "${AUDIT_RANGE:-origin/main...HEAD}" | \
    grep -nE '^\+.*(# noqa|# type: ignore|shellcheck disable)'

# Documentation touched at all (warns if none)
git diff "${AUDIT_RANGE:-origin/main...HEAD}" --name-only -- 'docs/*' '*.md'
```

Exit condition: wave 1 passes when `pre-commit`, the unit tests
and the secret scan are clean, the ansible syntax check is clean
or recorded as not run, and each grep has either no hits or hits
the management session has looked at and accepted. The greps
report; they do not block.

`REVIEWS.md` needs no change in a pull request that changes code
or documentation. A change that adds or removes a file matched by
`.vscode/review-scope.toml` moves the header count, and a change
that edits a file carrying a review mark stales that mark, but the
`prune-reviews` workflow corrects both on the next push to main --
so do not prune, regenerate or commit the file here. Say instead
which marks the change stales. Never re-stamp -- the mark attests
that a person read that exact content. A review session is the
exception: `stamp` regenerates the file, and the marks are
committed together, as `docs/ci.md` describes.

## Wave 2: Deeper review

Only run wave 2 after wave 1 passes.

### 2a. Code quality

| Setting | Value |
|---------|-------|
| Model | sonnet |
| Effort | medium |

**Brief for sub-agent:**

The mechanical sweep has already extracted TODO/FIXME comments,
new suppressions, removed interface keys, `runs-on` lines and
shellcheck findings. Take that report as input, and triage each:
blocking or advisory, and why.

Then the judgment-level review of
`git diff "${AUDIT_RANGE:-origin/main...HEAD}"` (the management
session replaces that expression with the resolved range). The
composite `action.yml` files are linted by nothing -- actionlint reads
workflows only -- so read every changed one as though no tool
had:

- **Unpinned fan-out.** For each changed workflow or composite
  action, which callers resolve it at `@main`, and what does
  this change do to a caller that does not pass the new input?
  A default is a fleet-wide decision here, not a local one.
  Answer it by grepping the fleet (sibling clones under
  `~/src/shakenfist/`, or `gh search code --owner shakenfist`),
  not this repository: consumers call these actions and run
  `tools/` scripts out of their own checkout of this one, so a
  script with no caller here is usually still live.
- **Gate exhaustiveness.** For any step condition keyed on an
  input's value, is there an input value for which a step runs
  and the step it depends on does not, or for which nothing runs
  at all and the job still succeeds? Enumerate the values rather
  than reading the conditions one at a time; a job that goes
  green having done nothing is the failure nobody notices.
- **Additive changes.** A removed or renamed input, output, job
  output or inventory group breaks consumers that have not moved
  yet. The pattern is to add the new name, keep the old one for a
  release cycle, and remove it once every consumer branch has
  moved. A removal is blocking unless the pull request names the
  consumers it checked.
- **References that look wrong but are not.** The `@main` pins
  inside `smoke-cluster.yml` are correct: a relative reference in
  a reusable workflow resolves against the caller's checkout.
  Relative references in `ci.yml` and `canary.yml` are also
  correct, because those run only here. A diff that "fixes"
  either is blocking.
- **Runner labels.** Every label must be in
  `.github/actionlint.yaml`. A static runner is
  `[self-hosted, static]` exactly -- an extra label asks for a
  runner that does not exist, and the job waits forever. A `vm`
  runner must also name a size, or it silently gets the
  smallest; anything that builds wheels or drives an ansible
  deploy needs at least `s`.
- **Composite action limits.** No `timeout-minutes` on a
  composite step; the timeout belongs on the consumer's step,
  and the usage examples in `docs/actions.md` show where.
- **Inline shell.** More than about five lines of shell in a
  workflow or action step belongs in a script under `tools/`,
  where it can be run and tested outside CI.
- **Remote-only scripts.** Some `tools/` scripts are copied to a
  cluster node by `tools/run_remote` and run there, and cannot be
  exercised locally or in CI. A change to one is untested until
  the canary runs; hold it to a higher standard of reading, and
  say which scripts in the diff are of this kind.
- **Python is run in place.** The helpers are executed directly
  by workflow steps, on the runner or on a cluster node, with no
  install step. A new third-party import is a new dependency on
  every machine that runs the script; PyYAML and Jinja2 are the
  only ones the tests assume.

<!-- shared-block: log-context v1 -->
Log context (shared block; do not edit -- the canonical copy
lives in shakenfist/development at
`templates/shared-blocks/log-context.md`):

- A warning or error about a request, connection or object says
  which one it was, and who asked, using what is in scope at that
  point. "Token is invalid, denying connection" with no client
  address is a finding: nobody can act on it.
- Attach the context once, where the request arrives, and log
  through that logger from then on, adding to it as more becomes
  known. Fields repeated at each call are the ones a new call
  forgets.
- Use the logger's structured fields rather than message text
  where it has them, and the names other components already use
  for the same thing, so that one query follows a request across
  all of them.
- Choose fields by name. Never log a whole request or object: it
  may carry a token, ticket or password.
- A message with no requester or object behind it, such as one
  about startup or configuration, needs none of this.
<!-- shared-block-end -->

<!-- shared-block: embedded-languages v1 -->
Embedded languages (shared block; do not edit -- the canonical
copy lives in shakenfist/development at
`templates/shared-blocks/embedded-languages.md`):

- A program in one language does not live inside a file of another:
  no Python in a shell heredoc or a `python3 -c` string, no shell
  script in a Python string. Linters, type checkers and reviewers
  read a file as the language its name says, so nothing checks the
  embedded program, and the container's quoting rules become traps
  inside it.
- The fix is to do the job in the container's own language, or to
  move the program to a file of its own that takes arguments. Length
  is not a defence: a short program is a short file.
- These are not findings:
  - Shell in a workflow `run:` step, a Makefile recipe or a
    Dockerfile, where the format requires it. More than about five
    lines is a candidate to move into a script, not a finding that
    needs a marker.
  - A short filter in awk, sed or jq, a regular expression or a
    database query: languages made to be written inside another.
  - Inline assembly through a language's own facility for it.
  - Text that is data where it sits: a fixture fed to the tool under
    test, or a template for a file being generated. A program the
    container writes out only in order to run it is not data.
- Anything else needs an exception at the site, in a comment reading
  `audit-ok: embedded-languages -- <reason>`. The reason says why a
  separate file cannot work, such as a script that must reach a host
  as one self-contained file. An embedded program with no marker, or
  a marker whose reason is only brevity or convenience, is a finding.
<!-- shared-block-end -->

<!-- shared-block: comment-proportion v2 -->
Comment proportion (shared block; do not edit -- the canonical
copy lives in shakenfist/development at
`templates/shared-blocks/comment-proportion.md`):

- A comment or docstring earns its length by saying what the code
  cannot: the contract, the units, the failure modes, the reason a
  surprising choice is correct. Restating the code in prose is not
  documentation.
- A comment describes the code as it is now. What a block replaced,
  what was removed and which fix came when belong in the commit
  message, not the comment.
- The one exception is a previous mistake that must not be made
  again and that the implementation does not make obvious. It is
  written as the lesson ("do not X: Y happens"), not as the story
  of learning it.
- Measurements, figures, comparisons of alternatives and prose
  about user-visible behaviour go stale in a comment: they belong
  in `docs/`, the comment keeping the conclusion and a pointer.
- When the code a comment describes changes, rewrite the comment to
  fit. A paragraph appended to an existing comment is a finding.
- Treat as candidates any added comment or docstring that is longer
  than the code it documents, and any comment block over roughly
  fifteen lines attached to a body under ten. These are candidates,
  not verdicts -- a subtle algorithm, a public API contract, or a
  hard-won bug explanation can justify the length. In configuration
  (a workflow, an action, an Ansible task) the commented code is
  often one line, so the test is whether each sentence is still a
  constraint on that line.
- Where the length is not justified the finding is advisory, and
  the fix is to cut the restatement rather than delete the comment:
  keep the why, drop the line-by-line narration of the what.
- Where a repository's `source-size-ratchet` baselines comment
  blocks, it ratchets their length alone, so a block the length
  rule accepts can still fail the hook. That asks for a baseline
  entry with a reason in the pull request, not a shorter comment.
<!-- shared-block-end -->

<!-- shared-block: source-file-size v3 -->
Source file size (shared block; do not edit -- the canonical
copy lives in shakenfist/development at
`templates/shared-blocks/source-file-size.md`):

- Where a repository tracks whole-file human review, a file's cost
  is its length times how often it is touched: every change
  discards the review of the whole file, and the next session
  re-reads all of it. That, rather than taste, is why length is
  worth raising in review at all.
- Treat a source file over roughly 800 lines as a candidate to
  split, and one over roughly 1,500 as wanting a stated reason to
  stay whole. These hold whether or not a repository tracks review
  per file: tracking is what makes the cost repeat and become
  measurable, not what makes a long file expensive to read.
- There is no cap, and no file is ever forced to split: a file
  already over 1,500 lines may stay exactly that long. What it may
  not do is grow more than 5% past its baseline entry, and no file
  may cross 1,500, without a reviewed edit to the repository's
  baseline of oversize files -- the ratchet in
  shakenfist/development's `templates/source-size-ratchet/`
  checks that on every commit.
  Raising an entry is allowed: it is the stated reason, asked for
  where a reviewer cannot scroll past it. Where a repository has
  not adopted the ratchet, the push auditor applies the same rule
  by hand.
- The push auditor reads the files the diff touches, not only the
  diff. A branch that grows a file already over 800 lines is a
  finding to raise even when its own addition is small, because
  per-diff review is how slow growth gets past: every step looks
  reasonable on its own. Under 1,500 the finding opens a question
  rather than recording a defect. A raised baseline entry is
  reviewed as the decision it is, and its reason belongs in the
  pull request description.
- Generated files, vendored trees and protocol or data tables are
  exempt: they are not read the way source is, and a tool that
  counts them -- the ratchet included -- is measuring the wrong
  thing, so they belong in its exclusion list, not its baseline.
- Split along a seam that already exists -- one module's public
  entry point, one check, one subcommand, one endpoint -- so that
  a later change touches one of the pieces rather than all of
  them. A file split at a line number rather than at a seam is
  worse than the long file it replaced.
- Length is never reduced by deleting the comments and docstrings
  that explain why the code is the way it is. Those are what make
  a long file reviewable, and trading them for a line count makes
  the review worse while making the number better. A diff that
  shrinks a baselined file by deleting rationale comments or
  docstrings is a finding, not a win: the ratchet counts lines and
  cannot tell the difference, so the reviewer has to. Cut
  duplicated scaffolding first; see `comment-proportion` for what
  earns its length.
<!-- shared-block-end -->

In this project: this repository carries the ratchet as
`tools/source-size-ratchet.py`, with its baseline in
`tools/source-size-baseline`. It runs as a pre-commit hook, so what
the ratchet enforces -- no file more than 5% past its baseline entry,
and no new file over 1,500 lines without one -- is checked on every
commit and again in CI, where the Lint job runs every hook. The
auditor therefore does not need to apply that by hand -- but it does
still own everything the ratchet does not fail: growth of a file over
800 lines, which the ratchet does not check at all; growth inside an
entry's headroom, which it only notes; whether a raised baseline entry
is the right decision, which is a judgement the hook cannot make; and
whether a file got shorter by losing rationale comments, which the
hook counts as a win. Where a file grows past its entry's headroom, or
newly crosses 1,500 lines, the branch raises or adds its entry and the
stated reason the block asks for goes in the pull request description.
See [docs/ci.md](docs/ci.md#the-source-size-ratchet).

<!-- shared-block: plan-references-in-code v2 -->
Plan references in code (shared block; do not edit -- the
canonical copy lives in shakenfist/development at
`templates/shared-blocks/plan-references-in-code.md`):

- Code, comments, docstrings, test names, fixture descriptions and
  configuration describe the software as it is now. Which plan,
  phase, step or decision produced a line is history, and the plan
  and the commit log already keep it. Do not write "added in phase
  5", "per decision 3", "pending step 5f" or "the phase-4 leaks
  pass": a reader of the code has not read the plan, and the
  number tells them nothing.
- A bare plan label is the same defect as the spelled-out citation:
  `D13`, `P7` (where a phase plan renumbers its decisions to avoid
  colliding with its master plan's), `F5` and `N1` (a survey's
  findings and its census). The citing file usually does not name its
  plan on the same line, so the pointer does not resolve even with
  every plan still in the tree. Retirement erases the referent
  silently: plan retirement rewrites `PLAN-*.md` pointers because
  they are machine-visible, but nothing machine-visible points at a
  bare `D5`.
- Where a comment cites a plan to explain why the code is the way
  it is, the explanation belongs in the comment. Write the reason
  -- the constraint, the measurement, the failure it prevents --
  and drop the citation. A pointer standing in for the reasoning
  costs every reader a detour, and rots when the plan is archived
  or renumbered.
- A plan link is acceptable only for work that is not built yet: a
  deliberate gap or refusal whose lifting is planned, where
  "deferred; see `PLAN-foo.md`" tells the reader the gap is known.
  The link comes out when the work lands. Prefer an issue link
  where one exists, and write a plan in another repository as an
  absolute URL; the `plan-source-references` audit checks that
  these links resolve.
- Plan documents and commit messages may cite phases and decisions
  freely; recording that history is their job.
- "Phase" in its ordinary sense -- a two-phase commit, a compiler's
  link phase -- is not a plan reference.
- A plan reference a diff adds to code is a finding to fix before
  pushing. References on lines the diff does not touch are backlog,
  not findings against the change.
<!-- shared-block-end -->

<!-- shared-block: python-version-discipline v1 -->
Python version and typing (shared block; do not edit -- the
canonical copy lives in shakenfist/development at
`templates/shared-blocks/python-version-discipline.md`):

- No syntax or standard library API newer than the floor in
  `requires-python`. Structural pattern matching, `X | Y` unions in
  annotations evaluated at runtime, `tomllib`, and
  `datetime.UTC` each raise on an interpreter the package still
  claims to support, and none of them fail in CI when CI runs only
  the newest version. This is the finding to look for first: it is
  a real break on a real user's machine, not a style point.
- New and modified code carries type hints, and mypy is expected to
  be clean over it. A project part way through a staged rollout is
  held to the new code, not to the whole tree.
- Prefer the walrus operator and f-strings where they make the code
  read better, subject to the floor above.
- Raising the floor in `requires-python` is a supported-platforms
  decision, not a convenience: it drops users. If it is genuinely
  right, the platforms table, `requires-python` and
  `constraints.python` in `renovate.json` all move together.
<!-- shared-block-end -->

- There is no `requires-python` here. The floor is the oldest
  interpreter a script meets: the runners are Debian 13, but
  scripts sent to cluster nodes meet whatever `base_image` a
  consumer passes to `smoke-cluster.yml`, which today includes
  Ubuntu 24.04 (Python 3.12). Grep the fleet's `base_image`
  values rather than trusting that list. Type hints and mypy are
  not expected of these helpers.

Report findings as a bullet list. For each, state the file, line,
and whether it is blocking or advisory.

### 2b. Test review

| Setting | Value |
|---------|-------|
| Model | sonnet |
| Effort | medium |

**Brief for sub-agent:**

Review `git diff "${AUDIT_RANGE:-origin/main...HEAD}"` for test
coverage (the management session replaces that expression with the
resolved range). The suites are plain `unittest` in `tests/`,
loaded by path through `tests/helpers.py` because the scripts they cover
have hyphens in their names. `docs/ci.md` ("What the unit tests
cover") says what each one is for.

- Does a changed Python helper, or a shell script with logic that
  can run locally, have a test that would have failed before the
  change? The verdict and collection scripts behind the headroom
  check are the model: shell with its decisions tested from
  Python.
- Do the structural tests still hold the thing they pin?
  `test_workflow_references.py` checks how workflows reference
  actions, `test_smoke_cluster_inputs.py` holds the `test_kind`
  values equal to the gates that consume them, and
  `test_documentation_links.py` enforces the link rules. A change
  that adds an input value, a workflow or a document those tests
  do not know about is the usual gap.
- For anything that can only run on a cluster node, say so, and
  say what the canary will and will not exercise. Untestable is a
  finding to record, not a reason to stay silent.
- Does any new test reach outside its fixture -- the network,
  `gh`, a real cluster? Those pass locally and fail in CI.
- Does any test skip itself when a dependency is missing? A skip
  is not a failure, which is why PyYAML is a hard requirement
  here rather than an optional one.

<!-- shared-block: functional-test-coverage v1 -->
Functional test coverage (shared block; do not edit -- the
canonical copy lives in shakenfist/development at
`templates/shared-blocks/functional-test-coverage.md`):

- The standard is "do we run the code to do the real thing, and
  does it work as intended". Every subcommand exposed on the command
  line, and every endpoint exposed by an API, should have a test
  that exercises it for real rather than against a mock of itself.
- For a change that adds or alters user-visible behaviour, the
  question to answer is which functional test would have failed
  before it and passes after. If there is none, that is the finding,
  and it is a finding about this change rather than a note for
  later.
- Unit tests are held to no coverage percentage, but a branch that
  is reachable from outside the process and has no test is worth
  naming. Error paths and argument validation are where this bites:
  they are the code most often written once and never run again.
- Mocking the system under test proves nothing. Mock the boundary --
  the network, the clock, the hypervisor -- and let the code being
  tested actually run.
- Where a gap is real but out of scope for the change in hand, say
  so plainly and record it, rather than silently widening the
  change or silently leaving it unsaid.
<!-- shared-block-end -->

<!-- shared-block: test-tooling-separation v1 -->
Test and tooling separation (shared block; do not edit -- the
canonical copy lives in shakenfist/development at
`templates/shared-blocks/test-tooling-separation.md`):

- For each test the change adds or moves, ask what it guards: does
  an operator or user run it, or does only this repository? Tests of
  our own scripts, CI workflows, functional suite helpers, lint
  configuration and documentation checks are of the second kind.
- In a Python package those live in a `tools/` directory beneath the
  package's `tests/`, so that a reader can tell which tests cover
  production code. One among the product tests is a finding.
- What a test guards decides it, not what it imports. A tooling test
  may import product code, and the `test-tooling-separation` audit
  cannot see that it is misplaced, so look for that case.
- Shipped templates, example configuration and deployment roles are
  product. So is a test holding product code and its documentation
  together.
- No product test imports from the tooling tests. A helper both need
  sits above the two.
- This does not apply to a repository whose product is its tooling,
  or to tests which sit outside a Python package.
<!-- shared-block-end -->

<!-- shared-block: evidence-controls v1 -->
Evidence discipline (shared block; do not edit -- the canonical
copy lives in shakenfist/development at
`templates/shared-blocks/evidence-controls.md`). This applies both to
the change under review and to the findings you report about it:

- A negative result asserted without a positive control is a
  finding. "Not found" and "the query never ran" are
  indistinguishable from the result alone, so a change that reports
  nothing found must also show something being found through the
  same code path. For a pattern-based check, show the pattern
  matching a line you know is present; a judgment review satisfies
  this by naming the files it read.
- A claim says what was compared, not what kind of check was run.
  "Matches HEAD plus the one staged file" is the claim; "verified
  against HEAD" implies more than was done, and the gap between the
  two is where overclaiming lives.
- Where a document asserts a count drawn from a file, the
  reconciliation is an explicit step and the command that did it is
  recorded. A figure and its evidence in separate files drift
  silently, and a reader cannot repeat a check nobody wrote down.
- A checksum proves the bytes are the ones stored. It cannot prove
  the right bytes were stored, so treat integrity and correctness
  as separate questions with separate evidence.
- Coordinating with other agents or sessions follows `docs/swarm.md`
  in shakenfist/development.
<!-- shared-block-end -->

Report findings as a bullet list grouped by file.

### 2c. Documentation review

| Setting | Value |
|---------|-------|
| Model | sonnet |
| Effort | medium |

**Brief for sub-agent:**

Check that documentation matches the current code state. Read
`git diff "${AUDIT_RANGE:-origin/main...HEAD}"` (the management
session replaces that expression with the resolved range) and
verify:

<!-- shared-block: readme-discipline v2 -->
README discipline (shared block; do not edit -- the canonical
copy lives in shakenfist/development at
`templates/shared-blocks/readme-discipline.md`):

- New user-visible features are documented in `docs/` (and
  `ARCHITECTURE.md` / `AGENTS.md` where appropriate), not by
  adding bullets to `README.md`.
- `README.md` is a pitch: what the project is, who it is for,
  minimal installation instructions, a small number of usage
  examples, and curated absolute links into `docs/`. It only
  changes when the pitch, the install story, or the
  documentation links change.
- README growth is itself a finding: if the diff adds README
  content that belongs in `docs/`, flag it as blocking and
  move it.
- A short section near the end that says where to arrange
  paid support, commercial development or sponsorship is part
  of the pitch, not growth. Keep it to a few lines and link to
  the page that holds the details, rather than copying them.
<!-- shared-block-end -->

<!-- shared-block: llm-doc-discipline v1 -->
AGENTS.md and ARCHITECTURE.md discipline (shared block; do not
edit -- the canonical copy lives in shakenfist/development at
`templates/shared-blocks/llm-doc-discipline.md`):

- `AGENTS.md` is a working guide: the conventions, invariants and
  gotchas an agent cannot infer by reading the code, plus curated
  links into `docs/`. It is loaded into every session, so every
  line costs context on every task.
- `ARCHITECTURE.md` is a map: the component inventory, how data
  moves between components, and why the shape is the way it is.
  A deep dive on one subsystem belongs in `docs/`, where humans
  benefit from it too.
- One canonical home per fact. If `docs/` covers it, link to it
  instead of restating it -- and the same rule applies between
  `AGENTS.md` and `ARCHITECTURE.md`.
- Neither file is a reference manual, a runbook, or a changelog.
  CLI flags, configuration keys, wire protocols, step-by-step
  procedures and plan history go to `docs/`.
- Growth in either file is itself a finding: if the diff adds
  content that belongs in `docs/`, flag it as blocking and move
  it.
<!-- shared-block-end -->

<!-- shared-block: reading-guide-discipline v1 -->
Reading guide discipline (shared block; do not edit -- the
canonical copy lives in shakenfist/development at
`templates/shared-blocks/reading-guide-discipline.md`):

- Where the project carries a reading guide,
  `docs/reading-guide.md` is an order to read its code in and
  what to look at in each file: the invariants a file keeps,
  where a mistake would be subtle, and what to read beside it.
  The top-level `README.md` links it, so somebody who was never
  told finds it anyway. The `reading-guide` consistency
  criterion decides which projects need one; this is what review
  asks of it once it is there.
- A diff that adds, moves, splits or renames a file the guide
  names leaves the guide wrong, and a guide describing code that
  is not there is worse than none. Fixing it belongs in the same
  branch; leaving it is a finding.
- The guide names code by symbol rather than by line number, and
  states the conventions that hold everywhere once, at the
  front, rather than a file at a time.
- **If the guide has to explain something that makes no sense,
  the finding is in the code and not in the guide.** A seam that
  has to be apologised for, a flow the reader is walked around
  rather than through, a file whose contents can only be
  explained by how it came to be: write the explanation down,
  and then raise the refactor it is asking for. A reading guide
  is the cheapest structural review a project gets -- nothing
  else makes somebody state, in order and in prose, what each
  part of the system is for -- and a design that cannot survive
  being stated that way has already told you something.
- That refactor is a finding, not a blocker on the branch under
  review. Say how large it looks and where it should land --
  here, or as a plan of its own -- and leave the decision with
  the operator.
<!-- shared-block-end -->

<!-- shared-block: diagram-discipline v1 -->
Diagram discipline (shared block; do not edit -- the canonical
copy lives in shakenfist/development at
`templates/shared-blocks/diagram-discipline.md`):

- A diagram of *structure or flow* -- components and the arrows
  between them, an ordered exchange of messages, a state machine
  -- is written as a fenced `mermaid` block, not drawn in ASCII.
  GitHub renders those natively and the mkdocs sites render them
  through `pymdownx.superfences`, so the same source is a picture
  in both places.
- Not every box of characters is a diagram. These stay as plain
  code fences, because mermaid cannot express them and would lose
  what they show: directory and file trees; memory maps, address
  space layouts and register or bit-field diagrams, where column
  alignment carries the meaning; wire-format and on-disk byte
  layouts; captured terminal output; and tables. The test is
  whether the picture is nodes and edges. Something that is a
  table with lines drawn on it is a table.
- Pick the diagram type that matches the claim: `flowchart` for
  components and data flow, `sequenceDiagram` for an ordered
  exchange between parties, `stateDiagram-v2` for a state
  machine, `erDiagram` for data relationships. A sequence drawn
  as a flowchart has thrown away the ordering it existed to show.
- A new ASCII box-and-arrow diagram in the diff is a finding.
  Converting one the diff already touches is in scope; converting
  every other diagram in the file is not, because a sweep is its
  own change and its own review.
<!-- shared-block-end -->

- In this repository the documentation consumers read is
  `docs/actions.md` (the composite actions, their inputs and
  outputs) and `docs/consuming.md` (the reusable workflows and how
  to call them). A new, changed or removed input or output that is
  not reflected in one of them is blocking: consumers have nothing
  else to read, and they are on `@main` already. Usage examples are
  copied verbatim, so an example must be correct as written --
  in particular, never `secrets: inherit`.
- `docs/ci.md` describes this repository's own CI, what is
  deliberately not linted, and the bot trigger phrases. A change
  to a lane, a lint, or a trigger belongs there.
- Links follow two rules `tests/test_documentation_links.py`
  enforces: every link in `README.md` is absolute, and a relative
  link inside `docs/` stays inside `docs/`, because `docs/` is
  republished without the tree above it.

<!-- shared-block: plan-phase-references v1 -->
Plan phase references (shared block; do not edit -- the canonical
copy lives in shakenfist/development at
`templates/shared-blocks/plan-phase-references.md`):

- Documentation outside plans directories describes the current
  state of the software, not the history of how it was built. Do
  not write "implemented in phase 5" or "since phase 3 of the
  two-tier CI plan": a reader wants to know whether a feature
  exists, not which phase of which plan delivered it.
- If a documented behaviour is implemented, describe it plainly.
  If it is planned but not yet implemented, link to the master
  plan in `docs/plans/` instead of citing a phase number.
- Reserve the word "phase" for plan documents. A procedural
  document describing a live multi-stage process (a release
  runbook, say) should call its stages "steps" or "stages", so
  that a phase reference in `docs/` is always a plan smell.
- The consistency audit greps `README.md` and `docs/` (excluding
  plans directories) for "phase <number>". Append
  `<!-- audit-ok: phase-reference -->` to a line only when the
  reference is genuinely not about an implementation plan.
<!-- shared-block-end -->

Report findings as a bullet list. "No documentation gaps found"
is a valid answer.

### 2d. Security review

| Setting | Value |
|---------|-------|
| Model | opus |
| Effort | high |

**Brief for sub-agent:**

Security review of
`git diff "${AUDIT_RANGE:-origin/main...HEAD}"` (the management
session replaces that expression with the resolved range). Read
the actual code, not just the diff summary.

The threat model is that of a supply chain. This repository holds
no data and has no users of its own; what it has is code that
every Shaken Fist repository executes at `@main` with that
repository's token, on self-hosted runners and on CI nodes it
provisions as root. A weakness here is a weakness in all of them,
from the next run.

- **Privileged triggers.** `pr-retest.yml` and `pr-re-review.yml`
  run on `issue_comment`, with the base repository's permissions.
  `pr-bot-trigger` must decide authorisation -- write access and a
  pull request from a branch in this repository, never a fork --
  before anything else runs. Any new step that checks out or runs
  pull-request-controlled content in that context is critical.
- **Injection into shell and into prompts.** Pull request titles,
  branch names, comment bodies and review text are
  attacker-controlled. Are any interpolated with `${{ }}` straight
  into a `run:` script, a `gh` argument, or the reviewer's prompt,
  rather than passed through `env:` as data?
- **Secrets and token scope.** Does any workflow widen
  `permissions:`? A reusable workflow here declares the secrets it
  reads under `on.workflow_call.secrets`, and callers pass them by
  name; `secrets: inherit` would hand every secret a consumer holds
  to whatever lands here next, and is blocking anywhere, including
  documentation. Is a token echoed, written to a file, or passed as
  an argument where `ps` can see it? `pr-auto-review.yml`'s
  `permissions:` block is load-bearing and must stay.
- **The automated reviewer.** `review-pr-with-claude` reads a pull
  request's diff, which is attacker-controlled input to a model
  holding a token. Does the change widen what the model's output
  can cause -- the tools it may call, the shape
  `review-schema.json` lets through, the text `render-review.py`
  posts from it?
- **What reaches CI nodes as root.** `tools/run_remote` scripts,
  `ansible/` and `ansible/files/` (cloud-init, netplan, log
  shipper and gather configuration) all run with root on nodes
  that later run consumers' tests. Downloads must be verified
  against a pinned checksum or signature; package sources must be
  ones we chose.
- **Self-hosted runners.** Does any new job run untrusted code on
  a static runner, or leave state behind for the next job?
- **Secret scanning.** Does the diff add anything that looks like
  a credential, or widen the allowlist in `.gitleaks.toml`? An
  allowlist entry is a decision that the scanner will not look,
  and needs a stated reason.

<!-- shared-block: path-traversal-review v1 -->
Path construction from outside data (shared block; do not edit --
the canonical copy lives in shakenfist/development at
`templates/shared-blocks/path-traversal-review.md`):

- Treat as a candidate any filesystem path built from a value the
  process did not choose: a request parameter, an image name, tag or
  digest, a layer path, an archive member name, a filename out of a
  configuration file or a database row.
- The question is not whether the value looks dangerous but whether
  the resulting path is *proved* to stay inside its intended base
  directory. Resolve the joined path with `os.path.realpath()` and
  verify it still starts with the base; a check on the untrusted
  component alone is defeated by symlinks and by encodings the
  check did not anticipate.
- Prefer a helper that cannot be forgotten at a call site --
  `safe_path_join()` in occystrap, or the framework's own
  (`send_from_directory` in Flask) -- over an inline guard repeated
  at each join.
- Archive extraction is the case most often missed: a member name
  inside a tarball or zip is attacker-controlled in exactly the same
  way as a request parameter.
- Where a bare join is correct because every component is
  process-chosen, say so in a comment rather than leaving the
  reader to re-derive it.
<!-- shared-block-end -->

Report findings with severity (critical / high / medium / low /
informational). For each, state the file, line, the vulnerability
class, and a recommended fix.

## Management session checklist

After all agents complete:

- [ ] Wave 1 passed (`pre-commit run --all-files`, the unit tests
      and `tools/gitleaks-scan.sh` clean; the ansible syntax check
      clean or recorded as not run; greps reviewed).
- [ ] Wave 2 findings reviewed, and each report's insertion and
      deletion totals match the range it was given.
- [ ] Any blocking findings from 2a/2b/2c fixed and re-verified.
- [ ] Security findings assessed -- critical and high must be
      fixed before push.
- [ ] Every removed or renamed input, output or inventory group
      has its consumers named, or is kept alongside its
      replacement.
- [ ] `docs/actions.md` and `docs/consuming.md` match the inputs
      and outputs as they now are.
- [ ] Generated files are generated, not hand-edited:
      `REVIEWS.md` and `.vscode/`.
- [ ] Stale review marks named in the pull request body, not
      pruned.
- [ ] Commit history is clean -- no fixups that should be
      squashed, no accidental files, no WIP messages.
- [ ] Branch is up to date with `main`.
- [ ] Ready to push -- remembering that merging is deploying, and
      the canary run on `main` after it is the first integration
      test this change gets.

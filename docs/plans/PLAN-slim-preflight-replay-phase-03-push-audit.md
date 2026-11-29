# Slim preflight replay, phase 3: push audit

## Prompt

Before responding to questions or discussion points in this
document, explore the repositories it names thoroughly. Read the
relevant files and ground your answers in what they actually say. Do
not speculate about the code when you could read it instead. Flag any
uncertainty explicitly rather than guessing.

This is phase 3, the last phase, of
[PLAN-slim-preflight-replay.md](PLAN-slim-preflight-replay.md). Read
the master plan's Situation, Decisions and Execution table first.
Phase 1 taught `sf_instance` to await placement (shakenfist/shakenfist
#4746); phase 2 turned it on for every slim topology node
(shakenfist/actions #221). This phase audits what phase 2 landed in
this repository, cites the audit phase 1 already ran in its own
repository, takes the plan's last measurement, and closes the plan.

Planning effort: medium. The diff is one merge of 484 added lines
across seven files, and the shape follows this repository's
`PUSH-AUDIT.md` rather than being invented here. The judgement in
this phase is not in the audit but in how the plan's last
done-criterion is read, because the mechanism phase 2 switched on was
broken by the server for the first three days of its soak (S3, S4,
D2). Review effort: medium, high for the security dimension, as the
runbook sets.

## Scope

In:

- Wave 1 and wave 2 of this repository's `PUSH-AUDIT.md`, over
  `AUDIT_RANGE=b3e68c42e84d^1..b3e68c42e84d` -- the merge of #221,
  which is the whole of what this plan landed here (D1).
- Citing shakenfist/shakenfist #4746's own `PUSH-AUDIT.md` run for
  phase 1, rather than re-running it (D1, and the shared block's
  rule for a phase that landed in another repository).
- The master plan's Definition of done item 5: the seven-day
  `measure-placement-refusals.py --outcomes` reading, read as D2
  says.
- Filing the three issues the master plan's Future work says to file
  (D5).
- Triage of every finding with the operator, the record of the audit
  in this plan, and the close-out of the plan.

Out:

- Fixing findings in this phase's pull request. They land as their
  own pull requests after this one merges (D4).
- Re-running phase 1's audit, or auditing the shakenfist module's
  diff against this repository's conventions. A runbook is written
  for one repository's blast radius.
- Hardening `sf_instance` against an absent `error_message`.
  shakenfist/shakenfist#4776 was fixed in the server (#4778) and
  that fix is live (S3). If the audit still wants the module to be
  defensive about it, that is a shakenfist issue, not a change here.
- Re-sizing `capacity_wait_budget`. placeable-claims phase 7 owns it.
- The `-released` and `-upgrade` topologies, as the master plan's
  Out of scope says.

## What the survey found

Checked on 2026-11-06 against shakenfist/actions `main` at `467629a`
and shakenfist/shakenfist `origin/develop` at `4f7c5ff6c7`. The
master plan's phase 3 section makes three factual claims -- that
phase 2 landed as one merge commit, that phase 1 is audited by
shakenfist's own runbook as part of its pull request, and that
findings land as their own pull request. All three hold. What the
survey found instead is about the plan's last done-criterion.

- **S1. Both phases are on their default branches, as merge
  commits.** `93a524e664` (shakenfist #4746, merged 2026-10-31
  08:59:05Z) is an ancestor of `origin/develop`; `b3e68c42e84d`
  (actions #221, merged 2026-10-31 09:16Z) is an ancestor of `main`.
  The actions merge carries five commits and a diff of 7 files, 484
  insertions, 9 deletions -- `ansible/tasks/create-topology-node.yml`
  (+50), `ansible/ci-topology-slim-primary.yml`,
  `ansible/ci-topology-slim-tier.yml`, `docs/ansible.md` (+20),
  `tests/test_capacity_wait.py` (+49), and the master plan and
  `docs/plans/index.md`, which landed in the same merge.
- **S2. Phase 2's deliverables are present, not merely ticked.**
  `create-topology-node.yml:49-64` holds the `ansible-doc` task and
  the `set_fact` that computes `sf_instance_has_await_placement`;
  `:93` passes `await_placement: "{{ true if ... else omit }}"`;
  `:94` sets `await_timeout` to 600 for an awaited node and 300
  otherwise; `tests/test_capacity_wait.py:139` is
  `test_every_topology_node_create_awaits_placement`;
  `docs/ansible.md:173` and `:219-220` carry the behaviour. On the
  shakenfist side the module has the option
  (`sf_instance.py:156, 1195`) and `docs/user_guide/ansible.md:285-287`
  documents it.
- **S3. The mechanism did not work for the first three days of the
  soak, for a server-side reason since fixed.** The first two real
  preflight capacity aborts on slim hypervisors after #221 both
  failed the build instead of being replayed
  (shakenfist/shakenfist#4776): `6ff56cb0` at 2026-11-03 03:14Z and
  `6c0e05c6` at 2026-11-03 11:01Z, both `t-xxxxx-4`, both reported as
  `instance ... is in state error: no error message`. The server's
  `_state_update()` wrote a fresh `State` with no message on the
  `preflight-error` -> `error` transition queued by
  `enqueue_delete_due_error()`, so `_preflight_capacity_abort()` had
  nothing to match. shakenfist/shakenfist#4778 ("Keep an object's
  error message across error transitions") merged to `develop` at
  2026-11-03 09:21:28Z and is **live on sfcbr**: the error -> error
  transition for instance `932c08b9` at 2026-11-04 22:17:37.560Z
  carried `"message": "Unable to find suitable node"`, where the
  11-03 11:01Z one did not. So sfcbr took the fix somewhere between
  2026-11-03 11:01Z and 2026-11-04 22:17Z; step 3c pins it.
- **S4. An interim reading says the criterion as written will fail,
  and why.** `measure-placement-refusals.py --outcomes --no-github`
  over 2026-10-31 09:16Z to 2026-11-06 01:55Z (5.7 of the 7 days)
  reports, for the `in-job-preflight` family at a 600s budget: 1
  rescued in 1m15s and **2 unreplayed**. The two unreplayed are
  named `t-xxxxx-4` at shape 4/8192/160 -- the two S3 occurrences.
  The one rescued is named `control-2` at shape 6/12288/400, which is
  not a slim topology node and does not come through
  `create-topology-node.yml`. So over the recorded window the
  criterion fails, entirely on refusals that predate the server fix,
  and the post-fix part of the window holds no slim-hypervisor
  preflight refusal at all. D2 says how to read that.
- **S5. The master plan's Future work says to file three issues and
  none exist.** Searched both repositories for every issue created
  since 2026-10-30 and by title: there is no client-python issue for
  `create_instance()`'s blocking wait excluding `preflight`, no
  shakenfist issue for `_check_instance()` not reading the existing
  record's `state`, and none for the test harness's `_Succeeded` /
  `_Failed` subclassing `SystemExit`. shakenfist/shakenfist#4568
  (the server-side preflight marker) already exists and needs
  nothing. D5 files the three.
- **S6. #207 is closed**, at 2026-10-31 08:59:07Z, by #221's body.
  Definition of done item 5's "record the reading on #207 before
  closing it, if it is still open" therefore does not apply; the
  reading is recorded in this plan only.
- **S7. Wave 1 can be run here, with one gap.** `pre-commit`,
  `ansible-doc`, `ansible-playbook`, PyYAML and Jinja2 are on this
  host, `ansible.posix` 2.2.2 and `shakenfist.shakenfist` are
  installed, and the installed `sf_instance` reports
  `await_placement` -- so `tools/ansible-syntax-check.sh` resolves
  the collection and the detection task can be exercised for real.
  `gitleaks` is not on `PATH`; `tools/gitleaks-scan.sh` takes
  `--gitleaks PATH`, and pre-commit's cache may hold a binary. Step
  3a either finds one or records the scan as not run, with the
  reason, as the runbook allows.
- **S8. No false claim needed correcting in the master plan's phase 3
  section.** Every file, option and command it names exists and
  behaves as described. The master plan is edited in this phase's
  close-out commit for three other reasons: the `Merged` cells for
  phases 1 and 2, Definition of done item 5's reading window (D2),
  and a Back brief entry recording the #4776 interlude. No later
  step should redo those.

## Decisions

### D1. What the audit reads, and what it cites

`AUDIT_RANGE=b3e68c42e84d^1..b3e68c42e84d`, exported once and used by
every command in the runbook. That is the whole of this plan's work
in this repository: one merge commit with two parents, on `main`'s
first-parent line, which the Definition of done checks with a script
rather than an assertion.

Phase 1 is cited, not re-run. #4746's body records: "`PUSH-AUDIT.md`
was run, and none of its reviews found anything blocking. The low
security finding, unknown states reported as placed, and the untested
paths it raised are fixed in d523f08." That is the shared block's
rule -- a phase that landed in another repository is audited against
that repository's conventions as part of its own pull request.

The accumulated-diff rule in the shared block is satisfied trivially
here: the plan landed one merge in this repository, so there is no
"what the phases did to each other" to look for. Say that in the
record rather than leaving it to be inferred.

### D2. The reading is split at sfcbr's #4778 deploy

This is the operator's decision, taken on 2026-11-06 with S3 and S4
in front of him. The reading is taken once, at the recorded soak end
(2026-11-07 09:16Z, Sat 20:16 AEDT), over the full window
2026-10-31 09:16Z to 2026-11-07 09:16Z, and read in two halves split
at the moment sfcbr began keeping error messages across error
transitions:

- The split is pinned from sfcbr's own log, not from #4778's merge
  time: the last error -> error transition that lost its message, and
  the first that kept it. `6c0e05c6` at 2026-11-03 11:01Z is a known
  loss and `932c08b9` at 2026-11-04 22:17:37.560Z a known keep, so
  the search is bounded; narrow it with the `set attribute` lines for
  `attribute: state` whose value is `error`.
- The pre-split half's refusals are reported with their cause
  (#4776), and do **not** count against the criterion. The plan's
  change was in place; the server was erasing the evidence it needed.
- The post-split half is where the criterion is judged. If it holds
  no `preflight` `unreplayed` refusal on a slim hypervisor **and at
  least one** such refusal in any outcome, the criterion is met. If
  it holds none at all, record it as **unfalsified rather than met**,
  and close the plan on the evidence that does exist: the module's
  unit tests (13 of them, each mutation-checked, per #4746's body),
  the `ansible_module_ci/004.yml` scenario that exercises the
  placement wait against a real cluster, step 2c's merge_group run
  41188064901 logging "was placed" for every hypervisor in all three
  slim jobs, and the `control-2` rescue of 2026-11-04, which shows
  the replay path working on sfcbr post-fix for a create that awaits.
- Do not quietly extend the soak to manufacture a refusal. Preflight
  aborts on slim hypervisors ran at three per week in the
  placeable-claims phase 4 window and at two in this one; waiting for
  one is waiting on sfcbr's luck. Say what would falsify the
  criterion later instead: private-ci runs this tool as a matter of
  course, and a `preflight` `unreplayed` refusal on a `t-xxxxx-N`
  name in a later sweep reopens the question.

An "unfalsified" close is the honest answer and the most likely one.
It is also the decision a reviewer is most likely to argue with, so
the record says plainly what was and was not observed.

### D3. Four read-only dimensions, as the runbook defines them

Wave 2 is the runbook's own four sub-agents, with their models and
efforts: 2a code quality (sonnet, medium), 2b test review (sonnet,
medium), 2c documentation review (sonnet, medium), 2d security
(opus, high). No fifth dimension is invented for a 484-line diff.
Each brief adds the three plan-specific questions below, because the
runbook cannot know them:

1. `create-topology-node.yml`'s detection task is the plan's `D5`:
   does it fail safe in every way it can fail -- `ansible-doc`
   missing, non-zero, valid JSON of an unexpected shape, the option
   present but renamed -- and does `omit` actually omit rather than
   pass a string?
2. The 300-second `await_timeout` for a placement-only node: is that
   number stated identically in the include, `docs/ansible.md` and
   the master plan, and is it reconcilable with the budget table
   `docs/ansible.md` keeps?
3. The master plan file and `docs/plans/index.md` are inside the
   range. Judge the plan as a plan -- `plan-phase-references`,
   `plan-file-conventions` -- not as user documentation, and do not
   report its prose as product documentation drift.

### D4. Findings land as their own pull request

This phase's pull request carries the record and the close-out.
Findings taken are fixed afterwards, one pull request per
repository, so that the record reads as the audit's result rather
than as a change under review. A finding that belongs to the
shakenfist module is filed there as an issue, not fixed here.

### D5. The three Future work issues are filed in this phase

The master plan's Future work says "File it as a client-python
issue" and "File it as a shakenfist issue" twice. Phase 3 is the last
phase, so nothing later will do it, and S5 shows nothing has. They
are filed in step 3e, before the pull request opens, and their
numbers are written into the master plan's Future work entries so a
reader can follow them. Each issue carries the plan's own analysis --
the file and line, why it matters, and why this plan did not fix it.

### D6. The close-out of phases 1 and 2 is its own commit

Per the `plan-phase-landing` shared block, a phase cannot record its
own merge commit, so phases 1 and 2 are closed out in the first
commit of this phase: `Status` `Complete` and the `Merged` cells
(`shakenfist/shakenfist 93a524e664 (#4746)` and `b3e68c42e84d
(#221)`), Definition of done item 5's window per D2, and the Back
brief entries phase 2 owed -- the two pull request numbers, the first
slim job after the merge, and the #4776 interlude. It reads as the
small factual change it is, separate from the planning diff.

### D7. Every finding is re-verified before it is recorded

A wave 2 report is a claim. The management session re-reads each
finding against the tree at `main` before it enters the record,
grades it blocking or advisory, and drops what does not survive.
Each report also states the range it read and its insertion and
deletion totals; a report whose totals are not 484 and 9 read
something other than the range it was given, and its findings are
discarded rather than reconciled.

### D8. The reading is taken without GitHub

`measure-placement-refusals.py`'s GitHub pass attributes in-job
refusals to workflow runs; the `--outcomes` table that Definition of
done item 5 reads is built from sfcbr's log alone. A sweep's GitHub
half costs on the order of a thousand REST calls from a budget shared
with the production conductor, for run ids the criterion does not
need. Run it `--no-github` and say so in the record. If triage wants
a run id for a specific refusal, fetch that one run by hand.

## Step plan

| Step | Effort | Model | Isolation | Brief for sub-agent |
|------|--------|-------|-----------|---------------------|
| 3a | medium | management session | n/a (this worktree) | **Wave 1.** Export `AUDIT_RANGE=b3e68c42e84d^1..b3e68c42e84d` and run `PUSH-AUDIT.md`'s wave 1 exactly as written: `git fetch origin` first, then `pre-commit run --all-files`, `python3 -m unittest discover -s tests -t . --verbose`, `tools/gitleaks-scan.sh`, `tools/ansible-syntax-check.sh ansible/ci-topology-slim-primary.yml ansible/ci-topology-slim-tier.yml`, then every grep-level check. `gitleaks` is not on `PATH` (S7): look for one under `~/.cache/pre-commit` or install one, and if neither works record the scan as not run with the reason, which the runbook's exit condition allows. Keep the raw output in the scratchpad; the greps report rather than block, so note the hits and what you make of them. Wave 2 does not start until this passes. No commit. |
| 3b | medium (high for 2d) | sonnet x3 + opus x1, in parallel | none, read-only | **Wave 2.** One sub-agent per dimension, briefs taken verbatim from `PUSH-AUDIT.md` sections 2a, 2b, 2c and 2d, each given `AUDIT_RANGE`, wave 1's output, and D3's three extra questions. Tell each that the range is already merged, so `origin/main...HEAD` is empty and the explicit range is not optional; that `docs/plans/` inside the range is a plan, per D3.3; and that it must state the range it read and its insertion and deletion totals. Read-only: no sub-agent edits a file. No commit. |
| 3c | medium | sonnet | none, read-only | **The reading.** Not before 2026-11-07 09:16Z (D2). From the private-ci checkout, run `python3 tools/measure-placement-refusals.py --start '2026-10-31T09:16+00:00' --end '2026-11-07T09:16+00:00' --outcomes --no-github`. Then pin the split: query sfcbr's Loki (tenant `sfcbr`, `{job="shakenfist"}`) for `set attribute` lines with `attribute: state` and value `error` between 2026-11-03 11:01Z and 2026-11-04 22:18Z, and report the last that carried no `message` and the first that carried one, with their instance uuids and timestamps. Report the `in-job-preflight` rows of the outcomes table for each half of the window, and for every `t-xxxxx-N` refusal its uuid, time, outcome and failing stage. State the figures; do not judge the criterion -- 3d does. No commit. |
| 3d | high | management session | n/a | **Triage. The gate.** Re-verify every wave 2 finding against the tree at `main` (D7), check each report's totals, dedupe, and grade blocking or advisory. Judge the criterion against 3c's figures per D2, and say which of met, unfalsified or failed it is and on what evidence. Then put the findings to the operator with AskUserQuestion: fix (own pull request), file an issue, or decline with a reason. No commit. |
| 3e | low | sonnet | none | **File the three Future work issues** (D5), one each: client-python's blocking `create_instance()` returning before placement (`apiclient.py:803`, the state list predates `preflight`); `sf_instance._check_instance()` never reading the existing record's `state`, so `state: present` adopts a dead `error` record with a matching spec; and the `_Succeeded` / `_Failed` outcome exceptions in `shakenfist/tests/test_ansible_sf_instance.py` subclassing `SystemExit`, which kills a stestr worker when a test expects the other one. Each issue states the file and line, what goes wrong, how it was found (this plan, phase 1 or its mutation testing), and that the plan declined to fix it and why. Do not open pull requests. Record the three numbers in the master plan's Future work entries. Commit subject: `plans: file the slim preflight replay follow-ups.` |
| 3f | medium | sonnet | none | **The record.** Write into this file, under "Step 3a-3d results": wave 1's verdicts command by command; each dimension's findings with their grade and resolution, and the sentence "the audit found nothing" where a dimension found nothing; the shared block's five checklist items, each with a verdict or a reason it does not apply; the citation of #4746's audit (D1); the reading, both halves, with the split pinned by quoted log lines, and the criterion's verdict per D2. Then close the plan: master plan phase 3 `Status` `Complete` and no `Merged` cell (a push-audit phase closes itself out in its own pull request), Definition of done items 4 and 5 answered in place, and `docs/plans/index.md`'s row `Complete` with a description that matches what the plan actually delivered. Run `pre-commit run --all-files`. Commit subject: `plans: record the slim preflight replay audit.` |
| 3g | (per finding) | opus, or sonnet for documentation-only | none | **After this pull request merges.** Fix the findings taken in 3d, one pull request per repository, planned in brief from the triage rather than here. Each records its finding's resolution in the master plan. |

## Risks and mitigations

- **The reading says nothing.** The most likely outcome (S4): no
  slim-hypervisor preflight refusal after the split. D2 settles it in
  advance -- record "unfalsified", close on the evidence that exists,
  and name what would falsify it later. The risk this mitigates is
  not a wrong answer but a plan left open indefinitely waiting for
  sfcbr to misbehave. *Checked by:* the management session in 3d,
  against D2's wording rather than its own judgement on the day.
- **The split is pinned wrong, and the two 11-03 failures are
  excused when they should not be.** They are the thing the
  criterion is meant to catch, so the excuse has to be evidenced, not
  asserted. *Mitigation:* 3c pins it from sfcbr's own log with quoted
  lines either side, and the record carries them. If no keep-then-loss
  boundary can be found in the bracket, the pre-split half is
  reported as a failure with its cause rather than excused.
- **`gitleaks` is unavailable and the secret scan is skipped.** The
  range adds no credential-shaped content -- a plan file, YAML tasks,
  a unit test -- but "no scan" and "clean scan" are not the same
  record. *Mitigation:* 3a tries pre-commit's cache and an install,
  and records the reason if both fail; 2d is told the scan's status
  so it reads the diff for secrets itself.
- **A wave 2 sub-agent audits the wrong range.** `origin/main...HEAD`
  is empty here, and an empty diff reads as a clean audit. *Checked
  by:* D7's totals rule -- every report states 484 and 9, and one
  that does not is discarded.
- **A finding lands in shakenfist's module and cannot be fixed
  here.** *Mitigation:* 3d's triage may choose "issue" for any
  finding; D4 says so explicitly, so a cross-repository finding is not
  quietly dropped for being out of reach.
- **The reading's tool costs the conductor's GitHub budget.** D8
  runs it `--no-github`, which the criterion does not need.

## Definition of done

1. `test "$(git cat-file -p b3e68c42e84d | grep -c '^parent ')" = 2`
   and `git rev-list --first-parent origin/main | grep -q
   b3e68c42e84d` both succeed, and the check is recorded with its
   output. (Checklist item 1 for this plan's one landing.)
   Answered: both checks were re-run on 2026-11-29 and both still
   pass (`b3e68c42e84d` has two parents and is on `origin/main`'s
   first-parent chain).
2. Wave 1's five commands each have a recorded verdict. `pre-commit`
   and the unit tests are clean. `tools/gitleaks-scan.sh` is clean
   with its positive control firing, or recorded as not run with the
   reason. `tools/ansible-syntax-check.sh` is clean over both slim
   playbooks.
3. Four wave 2 reports exist, each naming the range it read and
   reporting 484 insertions and 9 deletions.
4. Every finding has one of three recorded outcomes: fixed (with the
   pull request), filed (with the issue number), or declined with a
   reason written in this plan.
5. The shared block's five checklist items each carry a verdict or a
   sentence saying why they do not apply.
6. #4746's audit is cited in this plan by merge commit and by the
   sentence from its body (D1).
7. The reading is recorded with: the exact command, both halves of
   the window, the `in-job-preflight` outcome rows for each, every
   `t-xxxxx-N` refusal in the window by uuid, and the split pinned by
   two quoted sfcbr log lines. The criterion's verdict is one of met,
   unfalsified or failed, with the evidence D2 requires for that
   verdict.
   Answered by "Step 3c results: the reading" above; the verdict is
   `unfalsified`.
8. Three issues exist -- one on shakenfist/client-python, two on
   shakenfist/shakenfist -- and their numbers appear in the master
   plan's Future work entries. `gh issue view <n>` returns each.
9. Master plan: phases 1 and 2 `Complete` with their `Merged` cells
   filled; phase 3 `Complete` with no `Merged` cell; Definition of
   done items 1 to 5 each answered in place.
   Answered: phases 1 and 2 are `Complete` with `Merged` filled
   (already true); phase 3 is `Complete` with no `Merged` cell, set
   by this step; the master plan's Definition of done items 1 to 5
   are answered in place.
10. `docs/plans/index.md`'s row for this plan reads `Complete`.
    Answered: the row reads `Complete`, set by this step.
11. No fact about `await_placement` or the 300-second
    `await_timeout` is stated differently in
    `ansible/tasks/create-topology-node.yml`, `docs/ansible.md` and
    the master plan. Checked by reading all three, not by grep alone.
    Answered: verified on 2026-11-29 by reading all three sources.
    `ansible/tasks/create-topology-node.yml` on `main` (the
    include's header comment and `await_timeout: "{{ 600 if
    node.await | default(false) else 300 }}"`), `docs/ansible.md` on
    `main` (the bullet at about :172 and the "Waiting for capacity"
    paragraph at about :303, which states the 300 second
    `await_timeout` for a placement-only node) and this plan family
    agree: 300 seconds placement-only, 600 awaited, the same #207
    rationale. `docs/ansible.md` has moved about 119 lines on `main`
    since this branch's merge-base, so the check was made against
    `main`, which is the text that ships; this branch adds only a
    plan file.
12. `pre-commit run --all-files` passes in this worktree.
    Answered: run on 2026-11-29 after the record was written; all 11
    hooks passed.

## Step 3a results: wave 1

Run on 2026-11-06 in this worktree, with
`AUDIT_RANGE=b3e68c42e84d^1..b3e68c42e84d` exported and `git fetch
origin` first. The range reports 7 files changed, 484 insertions, 9
deletions, which is the figure every wave 2 report was required to
echo back.

| Command | Verdict |
|---------|---------|
| `pre-commit run --all-files` | Passed, all 11 hooks |
| `python3 -m unittest discover -s tests -t . --verbose` | Passed |
| `tools/gitleaks-scan.sh --gitleaks <cached>` | 680 commits scanned, no leaks; positive control reported both planted credentials |
| `tools/ansible-syntax-check.sh` over both slim playbooks | Passed |
| The 13 grep-level checks | No hits except "docs touched": `docs/ansible.md`, this plan's master file, `docs/plans/index.md` |

`gitleaks` is not on this host's `PATH`, which would have made the
secret scan a "not run" record. A binary exists in pre-commit's cache
at `~/.cache/pre-commit/repol1jajefa/golangenv-system/bin/gitleaks`
and the script takes `--gitleaks PATH`, so the scan ran for real.

No TODO or FIXME, no new suppression, no removed interface key, no new
`runs-on`, no `secrets: inherit`, no over-long Python line, and no
touched file over 800 lines.

### Checklist verdicts

The shared block's five items, for this plan's one landing in this
repository:

1. **Landing form.** Met. `git cat-file -p b3e68c42e84d` shows two
   parents, and `git rev-list --first-parent origin/main` contains it,
   so the diff against its first parent is the whole of what landed.
2. **Unattended work reports its own failure.** **Not met, and it is
   finding 3.** The only signal that a slim build has silently lost
   the capacity replay is a `debug` line beginning `WARNING:` inside a
   long, green `Build infrastructure` step. Nothing consumes it:
   `tools/ci_log_checks.sh`'s forbidden-string list reads cluster
   logs, not the build step, and no step greps the playbook output. A
   regression therefore presents as ordinary #3718 SSH-timeout flake.
   Taken as fix work, as a `::warning` annotation.
3. **No secret or private hostname entered a more public
   repository.** Met. The secret scan is clean with its control
   firing, and 2d traced every `log.append()` the new success-path
   `debug` can print: the net new content is an instance uuid and a
   state string, both of which these playbooks already print
   unconditionally in "Log instance details".
4. **Nothing removed or renamed has a consumer left.** Met, checked
   twice. Wave 1's greps found no removed key, and 2d confirmed
   independently that both playbook hunks change only comment lines,
   that `topology_nodes` and every node dict are byte-identical, and
   that the include's `add_host` surface sets exactly the keys it set
   before. Two new names enter the run's namespace,
   `sf_instance_has_await_placement` and `sf_instance_doc`; neither
   appears elsewhere in `ansible/`.
5. **A broken change fails closed where the repository publishes
   something.** Not applicable: the range publishes no image, release
   or package. It changes playbooks consumed at `@main`, which is why
   item 2 matters here instead.

## Step 3b and 3d results: wave 2 and triage

Four dimensions ran in parallel, each reading its brief from
`PUSH-AUDIT.md` and each reporting the range's 484 and 9 correctly, so
no report was discarded under `D7`. **No critical and no high finding,
and nothing blocking the work that already merged.** Thirteen findings
survived verification and one was dropped.

Every finding below was re-verified in the management session before
being recorded. Four were verified by running something rather than by
reading, and those runs are named.

| # | Finding | Found by | Verification |
|---|---------|----------|--------------|
| 1 | `test_every_topology_node_create_awaits_placement` checks that the detection *exists*, never what it *computes*. | 2a, 2b | **Confirmed by mutation.** Inverting the membership test to `'await_placement' not in ...` leaves all 7 tests green. 2b ran nine mutants: seven killed, including the three the master plan named; six survived, all semantic. |
| 2 | A probe that could not answer is reported as "the collection has no `await_placement` option". | 2a, 2d | **Confirmed by running it.** `ansible-doc -t module -j foo.bar.baz` exits 0 with `{}` on stdout and the diagnostic on stderr, so "collection missing", "collection failed to load" and "option genuinely absent" are one answer, and `failed_when: false` has already discarded the rc and stderr. |
| 3 | The degraded mode is invisible to anything but a human reading a green log. | 2c, 2d | Confirmed: nothing greps for the text, and `::warning` is already the repository's idiom in four `tools/` scripts. Checklist item 2 above. |
| 4 | `rc` 0 with stdout that starts with `{` but is not JSON aborts the play, in a probe whose purpose is to fail soft. | 2d | **Confirmed by reproducing the fatal**: `from_json` raises inside the `set_fact`, which has no `failed_when`. |
| 5 | `docs/ansible.md:222` says the wait replays the abort "within seconds" where `:175` says replays are at least a minute apart. | 2c | Confirmed by reading both. The abort is *seen* in seconds; the replay is not. |
| 6 | The success-path `debug` is skipped on failure, and its `placed\|placement` filter drops the refusal and replay lines, so a node that was replayed shows no sign of it. | 2a | Confirmed. `capacity_waited` is never printed either. |
| 7 | That filter is a content allow-list over prose another repository owns: a future `log.append()` containing "placed" or "placement" starts publishing here with no review on this side. | 2d | Confirmed. No such line exists today. |
| 8 | Docs and plan call it a "warning"; it is a `debug` whose message begins `WARNING:`, so it never reaches the play recap or a callback. | 2c | Confirmed by reading the task. |
| 9 | The master plan's Execution table had three columns where `plan-file-conventions` v2 uses `Phase \| Plan \| Status \| Merged`. | 2c | Confirmed against the shared block and four private-ci master plans. **Fixed in this phase's pull request**, by the operator's decision, because the table was already being edited here. |

### Declined, with reasons

- **The 300 second `await_timeout` has no stated margin** (2a). The
  number is deliberate and documented in three places; deriving it
  from the same variable as the 600 would couple two budgets that
  mean different things. placeable-claims phase 7 owns budget sizing.
- **The 300/600 split is untested** (2b). True, and the master plan's
  step 2b did not ask for it. It is a one-line ternary over a literal,
  and finding 1's fix is the test work worth doing.
- **The test's module match is a substring, so `sf_instances` would
  pass** (2b). A renamed module is not a plausible edit, and
  finding 1's fix renders the expression rather than grepping it.
- **Comment proportion in the include header and the test docstring**
  (2a). The comments are why-focused and carry issue references,
  which is what the shared block asks for. Candidate-level only.

### Dropped after verification

2a reported that the detection's fail-safety depends on ansible-core
2.19's lenient handling of undefined values, and that an older core
would raise inside the `set_fact` and fail the build rather than
degrade. It said explicitly that it could not test an older core. It
is **not true**: ansible-core 2.18.20 in a throwaway venv evaluates
the shipped expression to `False` for a wrong top-level key, a missing
`doc`, a missing `options`, `options: null` and `{}`. `default({},
true)` catches the chained undefined on the old core too. Recorded
because a finding that does not survive verification is a result.

### Triage outcome

Settled with the operator on 2026-11-06. Findings 1 to 8 are taken as
fix work, in **one follow-up pull request after this one merges**
(`D4`). Finding 3's fix is a `::warning` annotation from the
`Build infrastructure` step, **not** a hard failure: #4746 is landed
and released, but shakenfist branches cut before it still exist and
`D5` of the master plan exists precisely so those branches still
build. Finding 9 is fixed in this pull request. The four declined
items above are declined in writing, here, as the shared block
requires.

Findings 1 and 2 are the pair worth reading together: the detection
can be semantically wrong, and can misreport its own failure as
someone else's, with nothing testing either half. That is `D5`'s
guarantee resting on an expression no test evaluates.

## Step 3c results: the reading

### The commands

Run on 2026-11-29 from the private-ci checkout
(`/srv/kasm_profiles/mikal/vscode/src/shakenfist/private-ci`), both
exiting 0:

```
python3 tools/measure-placement-refusals.py --start '2026-10-31T09:16+00:00' --end '2026-11-07T09:16+00:00' --outcomes --no-github
```

and the same with `--list --quiet` added, for the per-refusal rows.
Its counts matched the first run; `--list-all` was not needed.
`--no-github` is `D8`'s; the GitHub section of the output reads "Not
read (--no-github)".

### Why the date is 2026-11-29

The gate opened at 2026-11-07 09:16Z and the reading was taken 22
days later. It is still the same reading: the window is fixed and
closed, and Loki still held it (see the retention proof below), so
the figures are what they would have been on the 7th.

### Retention proof

One-hour queries starting 00:00Z on each of 2026-10-31 through
2026-11-06 all returned sfcbr lines, each beginning at that day's
00:00Z (for example a `shakenfist.eventlog` line at
2026-10-31T00:00:00.003Z). In the window the tool itself saw 9374
`schedule inputs` attempts, 5358 instances and 1365 refused attempts.
So the zeros below are measurements, not an aged-out window.

### Cross-check

No warnings. The tool counted 644 runner-create refusals against
Prometheus
`sum(increase(conductor_runner_create_refused_total[604800s]))` =
640, a ratio of 0.99, inside the 10% band.

### The split, pinned from sfcbr's log

Between 2026-11-03T11:01Z and 2026-11-04T22:18Z there were 296
`set attribute` transitions with `attribute: state` and value
`error`: 81 carrying no `message` and 215 carrying one. The split is
clean: no message-carrying transition precedes the last bare one, and
no bare one follows the first with a message.

- Last with no `message`: instance
  `cab95cd1-4591-48eb-8c8a-9e506b75a6a4` at 2026-11-03T20:21:51.426Z.
- First with a `message`: instance
  `8de9057c-c36f-4b68-9165-15efbc4005b8` at 2026-11-03T20:31:32.885Z,
  message `scheduling failed`.

```
{"ts": "2026-11-03T20:21:51.426Z", ... "message": "set attribute", ..., "extra": {"value": "error", "update_time": 1793737311.4167435, "attribute": "state"}, "instance": "cab95cd1-4591-48eb-8c8a-9e506b75a6a4", "program": "sf-queues"}
```

```
{"ts": "2026-11-03T20:31:32.885Z", ... "message": "set attribute", ..., "extra": {"value": "error", "update_time": 1793737892.8819225, "message": "scheduling failed", "attribute": "state"}, "instance": "8de9057c-c36f-4b68-9165-15efbc4005b8", "program": "sf-queues"}
```

(The `...` elisions are in the source lines as captured.)

The #4778 deploy therefore falls in the 9m41s gap between those two.
2026-11-03 20:26Z is used as the half boundary; any point in the gap
gives the same counts, because no refusal falls inside it. Both of
`D2`'s known bounds hold: `6c0e05c6`'s error at
2026-11-03T11:01:12.929Z carried no message, so it was a loss, and
`932c08b9` is later than the first keep.

### The `in-job-preflight` rows

Whole window, 600s budget: 1 rescued (1 wait, median and max time to
rescue 1m15s), 2 unreplayed, no exhausted, 3 in all. Per half:

| Half | Rescued | Exhausted | Unreplayed |
|------|---------|-----------|------------|
| First, 2026-10-31T09:16Z to 2026-11-03 20:26Z (pre-#4778) | 1 | 0 | 2 |
| Second, 2026-11-03 20:26Z to 2026-11-07T09:16Z (post-#4778) | 0 | 0 | 0 |

All three fall in the first half; the second half's table holds no
`in-job-preflight` row at all. The three, itemised:

| Timestamp | Namespace | Name | Instance uuid | Outcome | Failing stage |
|-----------|-----------|------|---------------|---------|---------------|
| 2026-11-01T07:32:08.879Z | sfcbr-45hSwoTPWsL95IlE | control-2 | 09f037c7-bc21-472a-beca-9fd3cf4aea3d | rescued after 1m15s | sufficient_idle_memory |
| 2026-11-03T03:14:33.506Z | sfcbr-WjraHVrwD1aZJ7ZV | t-ZJ7ZV-4 | 6ff56cb0-cfaf-4a25-958a-dde5eb2e05b3 | unreplayed | sufficient_idle_disk (busy / load shedding) |
| 2026-11-03T11:01:12.472Z | sfcbr-yu7nVbijXBwxGm7n | t-xGm7n-4 | 6c0e05c6-4c6d-4ca2-97f3-4b80c4070226 | unreplayed | sufficient_idle_memory (fragmentation, imputed) |

`control-2` is a runner-shape instance at 6/12288/400. It is not a
slim `t-xxxxx-N` node, and it does not come through
`create-topology-node.yml`. The other two are 4/8192/160; the tool
describes them as "named t-xxxxx-4, other shape".

### Slim `t-xxxxx-N` refusals

310 in the window. First half: 2 `in-job-preflight` unreplayed, 63
`in-job` rescued, 45 `in-job` exhausted. Second half: 0
`in-job-preflight` of any outcome, 115 `in-job` rescued, 78 `in-job`
exhausted and 7 exhausted (censored). By node suffix: -1 19, -2 26,
-3 63, -4 84 plus the 2 preflight, -5 116. The 283 `t-xxxxx-primary`
refusals are not of the `t-xxxxx-N` form and are excluded.

### Other whole-window figures

Runner-create-preflight: 2 refusals, one of them
`932c08b9-0a3f-4c12-9213-e150a0e429f6` at 2026-11-04T22:17:36.055Z
(its name equals its namespace, so it is not a slim node). In-job
totals: 704 refusals, of which 409 rescued, 285 exhausted, 7
exhausted (censored) and 3 unreplayed; the 3 unreplayed include the
one "unknown budget" in-job row, which is not a preflight row.

### Criterion verdict

Taken by the management session on 2026-11-29, which is where `D2`
and the execution notes left it.

**The verdict is unfalsified, not met.** `D2` judges the criterion on
the post-split half alone, and that half holds no `in-job-preflight`
refusal on a slim hypervisor in any outcome: 0 rescued, 0 exhausted,
0 unreplayed. `D2` says a later half holding none at all is recorded
as unfalsified rather than met, so that is the verdict. The two
unreplayed slim preflight refusals both sit in the pre-split half
(2026-11-03T03:14:33.506Z and 2026-11-03T11:01:12.472Z, against a
split at 20:21:51 to 20:31:32Z), so per `D2` they do not count
against the criterion: the module's message matching had nothing to
match, because the server was erasing the error message across the
error transition (#4776, fixed by #4778).

The close rests on the evidence `D2` enumerates, with one correction:

1. The module's 13 unit tests, each mutation-checked (#4746's body).
2. The `ansible_module_ci/004.yml` scenario, which exercises the
   placement wait against a real cluster.
3. Step 2c's merge_group run 41188064901: the collection has
   `await_placement`, and every hypervisor logged "was placed" in all
   three slim jobs.
4. The `control-2` rescue, **corrected.** `D2` dates it 2026-11-04
   and calls it post-fix; both are wrong. The rescue is
   2026-11-01T07:32:08.879Z, in the *pre*-split half. Verified two
   ways on 2026-11-29: instance `09f037c7-bc21-472a-beca-9fd3cf4aea3d`
   appears in sfcbr's log only on 2026-11-01 (db record created
   07:32:02.926Z, hard deleted 08:36:04.106Z), and a
   `{job="shakenfist"} |= "control-2"` query over 2026-11-03T20:00Z to
   2026-11-07T09:16Z returns zero lines, so no later `control-2`
   rescue exists. The rescue still shows the replay path working on
   sfcbr for a create that awaits, but it is not post-fix evidence,
   so item 4 stands with a narrower claim than `D2` made for it.

Items 1 to 3 stand as written. `D2`'s own text is left as it was when
the decision was taken, as with the `apiclient.py:803` correction in
the execution notes; the correction is recorded here and there.

What would falsify the criterion later: private-ci runs this tool as
a matter of course, and a `preflight` `unreplayed` refusal on a
`t-xxxxx-N` name in a later sweep reopens the question.

## Execution notes

- **2026-11-06 (AEDT).** Steps 3a and 3b ran as planned. Step 3d ran
  before 3c, out of the table's order: the wave 2 findings do not
  depend on the reading, and the triage gate needs the operator, so
  it was put to him while he was at the keyboard rather than held
  overnight for a measurement that cannot change a finding. The
  criterion's verdict, which 3d also owns, is deferred to 3f with the
  reading it judges.
- **2026-11-06 (AEDT).** The record is therefore written in two
  commits rather than 3f's one: the waves and the triage now, the
  reading and the close-out after the window closes at 2026-11-07
  09:16Z. 3f's subject stays with the second.
- **2026-11-06 (AEDT).** Finding 9 is fixed in this phase's pull
  request rather than the follow-up, by the operator's decision at
  the 3d gate, because the master plan's Execution table was already
  being edited here.
- **2026-11-07 (AEDT).** Step 3e filed
  shakenfist/client-python#447, shakenfist/shakenfist#4814 and
  shakenfist/shakenfist#4815; no existing issue covered any of them.
  Filing them found the first Future work entry's line reference
  stale: client-python's blocking wait is at `apiclient.py:818` on
  `develop`, not `:803`, so that entry is corrected to `:818`. The
  master plan's Situation and its step 1a brief still say `:803`,
  which is where the line was when phase 1 read it; only the
  forward-looking entry is moved. `_check_instance()` is at
  `sf_instance.py:883`, called at `:1256`, and the two outcome
  exceptions at `test_ansible_sf_instance.py:516` and `:520`; all were
  read from `origin/develop` and quoted in their issues.
- **2026-11-07 (AEDT).** #4814's "why it has not been fixed" was
  corrected after filing. It said the capacity-wait path leaves
  errored records for its own cleanup, which is backwards:
  `_CapacityWait.refused()` waits for the refused record to be gone
  with `_await_record_gone()` and fails the task if the name is still
  held when the budget runs out (`sf_instance.py:775-787`).
- **2026-11-29.** Step 3c ran, 22 days after its 2026-11-07 09:16Z
  gate opened. Loki still held the window, so the reading is the one
  the plan asked for. The criterion's verdict, deferred from 3d, was
  taken with it.
- **2026-11-29.** `D2`'s fourth evidence item is corrected: the
  `control-2` rescue is 2026-11-01, in the pre-split half, not
  2026-11-04 and not post-fix. The instance appears in sfcbr's log
  only on 2026-11-01, and a `control-2` query over the post-split
  window returns no lines.
- **2026-11-29.** Two of the three Future work issues filed by 3e
  have since been fixed: shakenfist/shakenfist#4814 closed
  2026-11-08T02:39:06Z by PR #4836 (merge commit `111056cf7c7c`,
  "Replace an instance found in a dead state") and #4815 closed
  2026-11-09T00:54:56Z by PR #4845 (merge commit `a3fdcfa693d5`,
  "Stop ansible outcome stubs killing the worker").
  shakenfist/client-python#447 is still open. Definition of done
  item 8 is unaffected: all three issues still resolve.
- **Wave 1's gitleaks binary.** `tools/gitleaks-scan.sh` was run with
  `--gitleaks ~/.cache/pre-commit/repol1jajefa/golangenv-system/bin/gitleaks`,
  because `gitleaks` is not on this host's `PATH`. The scan is a real
  clean scan, not a "not run" record.

## Back brief

Before executing any step, back brief the operator on your
understanding of this phase and how the work you intend to do aligns
with it.

Two gates:

- **Before 3b.** Wave 1's result and the range, confirmed, before
  four sub-agents spend on wave 2.
- **At 3d.** The findings and the criterion's verdict, put to the
  operator with AskUserQuestion. Nothing is fixed, filed or declined
  before he has chosen.

Record here as the phase runs: wave 1's verdicts in one line each,
the four dimensions' finding counts, the reading and the criterion's
verdict, the three issue numbers, and this phase's own pull request.

### Record

**Wave 1**, 2026-11-06, one line each: `pre-commit run --all-files`
passed all 11 hooks; the unit tests passed; `tools/gitleaks-scan.sh`
scanned 680 commits with no leaks and a positive control that fired;
`tools/ansible-syntax-check.sh` passed over both slim playbooks; the
13 grep-level checks reported only "docs touched". The range is
`b3e68c42e84d^1..b3e68c42e84d`, 7 files, 484 insertions, 9 deletions.

**Wave 2**, four dimensions in parallel, every report echoing the
range's 484 and 9 so none was discarded under `D7`. No critical and
no high finding. Thirteen findings survived verification and one was
dropped: nine taken (1 to 8 as follow-up fix work under `D4`, 9 fixed
in this pull request) and four declined in writing. Counting a finding
under each dimension that reported it, since three were reported by
two: 2a six, 2b three, 2c four, 2d four.

**The reading**, 2026-11-29, over 2026-10-31 09:16Z to 2026-11-07
09:16Z, split at 2026-11-03 20:26Z from sfcbr's own log. The
post-split half holds no `in-job-preflight` refusal on a slim
hypervisor in any outcome; the pre-split half holds one rescued and
two unreplayed, all three recorded with their cause. **The criterion
is unfalsified, not met**, and `D2`'s fourth evidence item is
corrected to a 2026-11-01 pre-split rescue. See "Step 3c results" and
"Criterion verdict".

**The three issues**: shakenfist/client-python#447 (open),
shakenfist/shakenfist#4814 (fixed by #4836) and
shakenfist/shakenfist#4815 (fixed by #4845).

**This phase's pull request**: not yet opened.

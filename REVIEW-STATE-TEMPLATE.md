# Pull request NN review state

This file is local-only: never staged, never committed, never pushed.
It captures the state of a single external pull request review so that
returning to the worktree later does not require reconstructing the
context from scratch.

Copy it into the review's worktree as `REVIEW-STATE.md` at Step 0 of
`MERGE-TEMPLATE.md`, then keep it updated as you work. A state file
that does not get updated becomes misleading archaeology -- worse than
no file at all.

## How to resume

Picking the work back up after time away, in this order:

1. Read this file end to end.
2. `git fetch origin main` and `git fetch <contributor-remote>` to
   refresh the refs.
3. `git log origin/main..<contributor-remote>/<branch> --oneline`, to
   see whether the contributor pushed anything since the last action
   recorded below.
4. `gh pr view NN --comments` for anything new from the contributor or
   another reviewer. A bot review is a *review*, not an issue comment,
   so `gh api repos/shakenfist/actions/pulls/NN/reviews` as well.
5. `gh pr checks NN`. Under the `guards` posture a fork's pull request
   shows green having run nothing, so read which jobs were skipped
   rather than the overall verdict.
6. Check that `main` has not moved in a way that invalidates an
   earlier finding: `git log <last-action-sha>..origin/main -- <the
   files this review cares about>`.
7. Decide the next action from what you found:
   - **Contributor pushed fixes**: re-run Wave 2 over the new commits,
     and Wave 0 again if any control file changed.
   - **Contributor commented but did not push**: answer them.
   - **Silence, CI green**: operator's judgment on waiting against
     falling back to plan B below.
   - **CI failing**: decide whether to fix on the contributor's branch
     (which preserves their authorship) or wait for them.
8. Update this file with whatever you learned.

## Pull request

- Number and URL:
- Contributor, and their history with this project:
- Head: fork or a branch of this repository?
- What it claims to change:
- Which reusable workflows, composite actions or `tools/` scripts it
  touches, and therefore which consumers it would reach on merge:

## Teachy mode

- Level (none, light, full), and why:
- Agreed with the operator on:

## What was done

- Wave 0: which scanners ran, from which ref, and what each found.
  Name the commands. A row with no command recorded is a row that did
  not run.
- Wave 1: injection, supply chain, vulnerability.
- Wave 2: correctness, conventions, test coverage, documentation.
- Control files read by eye, and when:

## What is left

### The pull request's unique value still pending

### Findings, by class

| Finding | Class | Action | State |
|---------|-------|--------|-------|

## Branches in this worktree

## Other worktrees relevant to this work

## When CI returns

- Who approved it, and on what date, and what Wave 0 and Wave 1 said
  before that approval.
- What a green result does and does not prove for this branch.

## Plan B, if the contributor does not engage

## Do not forget

- The follow-up plan is committed before the merge, not after.
- The merge is the deployment: twenty-two repositories pin `@main`.
- This file is never staged.

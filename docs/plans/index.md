# Plans

Master plans for work in this repository. Each plan file holds its own
Execution table with per-phase status; the `Status` cell here is the
whole plan's. The vocabulary is the shared one from
shakenfist/development's `plan-status-vocabulary` block: `Proposed`,
`Not started`, `In progress`, `Blocked`, `Complete`, `Abandoned` or
`Superseded`.

| Date | Plan | Intent | Status |
|------|------|--------|--------|
| 2026-10-31 | [PLAN-slim-preflight-replay.md](PLAN-slim-preflight-replay.md) | Let `sf_instance` await placement so slim hypervisor nodes replay a preflight capacity abort instead of dying five minutes later at the SSH wait (#207) | Complete |
| 2026-12-22 | [PLAN-review-publishing.md](PLAN-review-publishing.md) | Deliver the automated review on a fork's pull request, where the run's token is read-only, by rendering it to an artifact and posting it from a `workflow_run` workflow that never sees the branch | In progress |

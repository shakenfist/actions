# A diagram that does not render

This file is **deliberately broken**. Do not fix it: the FAIL path of
`tools/mermaid-lint.sh` is the half that a suite with no docker cannot
reach, and this is what `tools/ci-check-mermaid-lint-fail.sh` lints by
name to prove that path still reports a parse failure and still trims
the puppeteer stack trace.

It is named in `tools/mermaid-lint-exclude`, so the tree walk skips it
and the lane's first step stays green; a named file is linted whatever
that file says, which is how the second step reaches it.

GitHub shows an error box below. That is the point.

```mermaid
flowchart TD
    A[Start] --> B{Is the diagram valid?
    B -->|no| C[Show an error box]
```

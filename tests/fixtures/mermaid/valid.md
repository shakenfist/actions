# A diagram that renders

This file exists so that `.github/workflows/mermaid-lint.yml` starts a
container. Without a diagram somewhere in this repository the lint
exits at "No markdown files contain mermaid diagrams; nothing to
lint." before `docker run` is reached, which is the state this
repository was in until it acquired this file -- the whole container
half of `tools/mermaid-lint.sh` went to the fleet unexercised.

So this is the `ok` path, and it is deliberately not a toy. Both of
the diagram types `tools/mermaid-lint.sh` names as the common ones
here are present, because mermaid's own `parse()` under plain node
throws `DOMPurify.addHook is not a function` for exactly these two --
the reason the lint renders in a container rather than checking
syntax in node. A renderer that regressed on either would be a
regression on nearly every diagram in the fleet.

A flowchart:

```mermaid
flowchart TD
    scan[Scan tracked markdown for mermaid fences]
    refuse[Refuse a fence mmdc cannot read]
    none[No diagrams: exit without a container]
    render[One container, mmdc per file]
    ok[ok]
    fail[FAIL, with the stack trace trimmed]

    scan -->|fence is not exactly three backticks| refuse
    scan -->|nothing selected| none
    scan -->|at least one diagram| render
    render -->|mmdc exits zero| ok
    render -->|mmdc exits non-zero| fail
```

A state diagram:

```mermaid
stateDiagram-v2
    [*] --> Listing
    Listing --> Scanning: tracked markdown found
    Listing --> Clean: nothing tracked
    Scanning --> Rendering: a diagram was selected
    Scanning --> Refused: a fence mmdc cannot read
    Rendering --> Clean: every file rendered
    Rendering --> Broken: a diagram did not parse
    Refused --> [*]
    Clean --> [*]
    Broken --> [*]
```

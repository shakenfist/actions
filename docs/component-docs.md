# Publishing component documentation

Several Shaken Fist components publish their `docs/` directory as a
section of the main documentation site. `tools/ci_sync_docs.sh`, which
`shakenfist`'s `sync-external-docs.yml` workflow runs, checks out each
of those repositories and runs `tools/sync_component_docs.py` over its
`docs/`. That copies the markdown into
`docs/components/<component>/` and fills the component's placeholder in
`mkdocs.yml` with a navigation section.

This page describes the files a component can put in its `docs/` to
control that section.

## Adding a component to the site

Publishing a component takes three files, in two repositories, and
nothing checks them against each other, so change all three together:

* the component list in `tools/ci_sync_docs.sh`, in this repository,
  which decides whose `docs/` is read at all. A component absent here
  is simply not published, with nothing to say so.
* a checkout step in `shakenfist`'s
  `.github/workflows/sync-external-docs.yml`, which puts that
  repository in the workspace. Listed but not checked out, the sync
  reads a directory that does not exist, and the component's pass
  leaves its placeholder unsubstituted.
* a `%%<component>%%` placeholder in `shakenfist`'s `mkdocs.yml.tmpl`,
  which is where the component's navigation section lands. Without it
  the pages are copied and committed but reachable only by their URL,
  since nothing links them into the navigation.

The order of the placeholders in the template is the order of the
sections in the site's navigation. The order of the list in
`ci_sync_docs.sh` has no effect, because each pass substitutes only its
own placeholder.

Because the changes land in two repositories they cannot land at once,
and the template is the half that breaks the site: a placeholder nothing
substitutes would otherwise be committed as a bare `%%component%%` line
in `mkdocs.yml`, which is not valid YAML. `ci_sync_docs.sh` therefore
checks for leftover placeholders and fails the run, having committed
nothing, rather than publishing that file. Adding the component to the
list here first, and the template second, keeps the window quiet in the
first place: a component the template does not name is synced into
`docs/components/` with no navigation section, which is a missing
section rather than a missing site.

## `component.yml`

An optional `component.yml` at the root of `docs/` names the
component's section. Without it, the component's name is title-cased.

```yaml
title: Kerbside
```

## `order.yml`

A directory without an `order.yml` lists every `.md` file in it,
sorted by the file's first `# ` heading, then a section for each
subdirectory that contains markdown.

A directory with an `order.yml` lists only the pages named there, in
that order. It only gets subsections for subdirectories that have an
`order.yml` of their own. Pages missing from the nav are still copied,
so links to them keep working. The exception is the docs root: a root
page that the root `order.yml` does not list is not published at all.
That makes commenting out a line the way to hold back an unfinished
page.

The usual form is a list of `file: title` entries:

```yaml
- index.md: Overview
- channels.md: Channels
# - draft.md: Not published yet
```

## Naming a subdirectory's section

A subdirectory's section is labelled with its directory name, with
hyphens and underscores turned into spaces and the result title-cased,
so `use-cases/` becomes "Use Cases" and `spice/` becomes "Spice". To
choose the label, write that directory's `order.yml` as a mapping, with
the label under `title` and the usual list under `pages`:

```yaml
title: SPICE protocol
pages:
  - index.md: Overview
  - channels.md: Channels
```

The list form keeps working, and a directory that does not set a
`title` keeps its existing label. A `title` in the root `order.yml` is
ignored, because `component.yml` names the root section.

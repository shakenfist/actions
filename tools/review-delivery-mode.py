#!/usr/bin/env python3
# Copyright 2026 Michael Still and contributors

"""Say whether this repository's staged review would actually be published.

Run by the review-delivery-mode action, which supplies CI_WORKFLOW (the
name of the workflow hosting the reviewer, from github.workflow) and
GH_TOKEN; the runner supplies GITHUB_REPOSITORY, GITHUB_OUTPUT and,
optionally, GITHUB_STEP_SUMMARY. Every read goes through `gh api`, and
nothing here writes to GitHub.

It writes `delivery=artifact` only when this repository carries a
publisher stub on its default branch, that workflow is active, and its
`workflow_run` trigger names CI_WORKFLOW. Otherwise `delivery=inline`,
which is what the reviewer already does.

The asymmetry is the point, and it is why this exists rather than the
caller simply asserting `artifact`. `pr-auto-review.yml` is called by
every repository in the fleet, and a staged review is published by a
file on the adopter's *own* default branch, which this repository cannot
see from its own tree. Asserting `artifact` for a repository with no
publisher does not fail: the review is rendered, paid for, staged as an
artifact nobody reads, and the job goes green. So the dangerous answer is
`artifact`, every uncertainty resolves to `inline`, and a failure to ask
GitHub at all is an `inline` with a warning rather than a failed job --
staying on today's behaviour is never worse than what it replaces.

Naming CI_WORKFLOW rather than only looking for the file is the other
half. `workflow_run.workflows` takes a literal name and no expression, so
a stub copied from the template still names 'Functional tests' while the
repository's CI workflow is called something else -- which is most of the
fleet, and in one case differs only in capitalisation. A publisher that
exists but watches the wrong workflow never fires, and that is
indistinguishable, from inside the reviewer's job, from one that works.
"""

import base64
import json
import os
import re
import subprocess
import sys


STUB_PATH = '.github/workflows/pr-review-publish.yml'

# A line that opens a new mapping key, which a flow sequence spilling
# over several lines must not be read across.
NEW_KEY = re.compile(r'^[A-Za-z_][A-Za-z0-9_-]*:')

# The states GitHub reports for a workflow it will not run. A stub that is
# present but disabled publishes nothing, and reads as working.
DISABLED_STATES = ('disabled_manually', 'disabled_inactivity')


class ProbeError(Exception):
    """GitHub could not be asked, so the answer is unknown rather than no."""


class NotFound(ProbeError):
    """GitHub answered 404, which is an answer: the thing is not there."""


def error_status(body):
    try:
        return json.loads(body).get('status')
    except (ValueError, AttributeError):
        return None


def gh_api(path):
    """GET a path through gh api and return the decoded JSON."""
    try:
        result = subprocess.run(['gh', 'api', '--method', 'GET', path], stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True, check=False)
    except OSError as e:
        raise ProbeError('could not run gh: %s' % e)
    if result.returncode != 0:
        # gh writes the status to stderr and the error body, which names
        # the status too, to stdout. Either tells a 404 from every other
        # failure.
        if '(HTTP 404)' in result.stderr or error_status(result.stdout) == '404':
            raise NotFound(path)
        raise ProbeError('gh api %s exited %d: %s' % (path, result.returncode,
                                                      result.stderr.strip() or 'no error text'))
    try:
        return json.loads(result.stdout)
    except ValueError:
        raise ProbeError('gh api %s did not return JSON' % path)


def default_branch(repo):
    body = gh_api('repos/%s' % repo)
    branch = body.get('default_branch') if isinstance(body, dict) else None
    if not isinstance(branch, str) or not branch:
        raise ProbeError('repos/%s names no default branch' % repo)
    return branch


def stub_source(repo, branch):
    """The publisher stub's text as the default branch has it."""
    body = gh_api('repos/%s/contents/%s?ref=%s' % (repo, STUB_PATH, branch))
    content = body.get('content') if isinstance(body, dict) else None
    if not isinstance(content, str):
        raise ProbeError('repos/%s/contents/%s returned no file content' % (repo, STUB_PATH))
    try:
        return base64.b64decode(content).decode('utf-8')
    except (ValueError, UnicodeDecodeError) as e:
        raise ProbeError('%s on %s could not be decoded: %s' % (STUB_PATH, branch, e))


def workflow_state(repo, branch):
    """What GitHub says about the stub, or None if it cannot be told.

    A workflow absent from the listing is not taken as disabled: the
    listing lags a file that has just landed, and refusing on that would
    make the first run after the stub merges the one that stages nothing.

    Nor is a listing that cannot be read at all. This needs `actions:
    read`, which the reviewer's job is not given -- a reusable workflow
    cannot ask for a scope its caller has not granted, and demanding one
    more would fail the call in every repository that calls this until
    its own workflow was edited. So the check is a bonus where the scope
    happens to be there, and never the reason for an answer.
    """
    try:
        body = gh_api('repos/%s/actions/workflows?per_page=100' % repo)
    except ProbeError:
        return None
    workflows = body.get('workflows') if isinstance(body, dict) else None
    for workflow in workflows if isinstance(workflows, list) else []:
        if isinstance(workflow, dict) and workflow.get('path') == STUB_PATH:
            return workflow.get('state')
    return None


def strip_comment(line):
    """The line without its YAML comment, which a quoted '#' is not."""
    quote = None
    for index, char in enumerate(line):
        if quote:
            if char == quote:
                quote = None
        elif char in '"\'':
            quote = char
        elif char == '#' and (index == 0 or line[index - 1] in ' \t'):
            return line[:index]
    return line


def unquote(item):
    item = item.strip()
    if len(item) >= 2 and item[0] == item[-1] and item[0] in '"\'':
        return item[1:-1]
    return item


def split_items(text):
    """Split a YAML flow sequence's body on its commas, ignoring quoted ones."""
    items = []
    current = ''
    quote = None
    for char in text:
        if quote:
            current += char
            if char == quote:
                quote = None
        elif char in '"\'':
            quote = char
            current += char
        elif char == ',':
            items.append(current)
            current = ''
        else:
            current += char
    items.append(current)
    return items


def watched_workflows(text):
    """The workflow names the stub's workflow_run trigger watches.

    This reads the one key rather than parsing the document, so that the
    probe needs nothing but the standard library on a runner. An
    unreadable trigger returns nothing, which is an `inline`: a guess
    here would be a guess in the dangerous direction.
    """
    lines = [strip_comment(line).rstrip() for line in text.splitlines()]
    for index, line in enumerate(lines):
        stripped = line.strip()
        if not stripped.startswith('workflows:'):
            continue
        remainder = stripped[len('workflows:'):].strip()
        if remainder.startswith('['):
            joined = remainder
            cursor = index
            while ']' not in joined and cursor + 1 < len(lines):
                cursor += 1
                following = lines[cursor].strip()
                # A sequence left unclosed stops at the next key rather
                # than swallowing it. `types: [completed]` is the line
                # after this one in the template, and absorbing it would
                # close the bracket on a name nobody wrote.
                if NEW_KEY.match(following):
                    return []
                joined += ' ' + following
            if ']' not in joined:
                return []
            inner = joined[joined.index('[') + 1:joined.index(']')]
            return [name for name in (unquote(item) for item in split_items(inner)) if name]
        if remainder:
            return [name for name in [unquote(remainder)] if name]
        indent = len(line) - len(line.lstrip())
        names = []
        for following in lines[index + 1:]:
            if not following.strip():
                continue
            if len(following) - len(following.lstrip()) <= indent or not following.strip().startswith('-'):
                break
            names.append(unquote(following.strip()[1:]))
        return [name for name in names if name]
    return []


def decide(repo, ci_workflow):
    """(delivery, reason, warn) for this repository and the workflow asking."""
    branch = default_branch(repo)
    try:
        source = stub_source(repo, branch)
    except NotFound:
        # The ordinary state of an adopter the rollout has not reached.
        # Not a warning: it is what every repository looked like before
        # the publisher existed, and the review still posts inline.
        return 'inline', '%s carries no %s on %s, so nothing would publish a staged review' % (
            repo, STUB_PATH, branch), False

    state = workflow_state(repo, branch)
    if state in DISABLED_STATES:
        return 'inline', 'the publisher in %s is %s, so it would not run' % (STUB_PATH, state), True

    watched = watched_workflows(source)
    if not watched:
        return 'inline', '%s on %s names no workflows in its workflow_run trigger that could be read' % (
            STUB_PATH, branch), True
    if ci_workflow not in watched:
        return 'inline', '%s on %s watches %s, not "%s", so it would never fire for this run' % (
            STUB_PATH, branch, ', '.join('"%s"' % name for name in watched), ci_workflow), True
    return 'artifact', '%s on %s watches "%s", so a staged review is published from there' % (
        STUB_PATH, branch, ci_workflow), False


def write_output(env, delivery):
    path = env.get('GITHUB_OUTPUT')
    if not path:
        return
    with open(path, 'a') as f:
        f.write('delivery=%s\n' % delivery)


def write_summary(env, delivery, reason):
    path = env.get('GITHUB_STEP_SUMMARY')
    if not path:
        return
    posted = 'the publisher posts it' if delivery == 'artifact' else 'the reviewer posts it itself'
    with open(path, 'a') as f:
        f.write('\n'.join(['### :robot: Review delivery: `%s`' % delivery, '', '%s, because %s.'
                           % (posted, reason)]) + '\n')


def main(env):
    repo = env.get('GITHUB_REPOSITORY', '')
    ci_workflow = env.get('CI_WORKFLOW', '')
    warn = False

    if not repo:
        delivery, reason = 'inline', 'GITHUB_REPOSITORY is unset, so the publisher could not be looked for'
        warn = True
    elif not ci_workflow:
        # github.workflow is empty for no reason this has seen. A
        # workflow with no name: reports its path instead, which no
        # workflow_run trigger can name either, and falls out below as a
        # mismatch rather than here.
        delivery, reason = 'inline', 'the name of the calling workflow is unknown, so no publisher can be matched to it'
        warn = True
    else:
        try:
            delivery, reason, warn = decide(repo, ci_workflow)
        except ProbeError as e:
            delivery, reason = 'inline', 'GitHub could not be asked whether a publisher is live: %s' % e
            warn = True

    print('Review delivery: %s, because %s.' % (delivery, reason))
    if warn:
        print('::warning::The review will be posted by the reviewer itself: %s' % reason)
    write_output(env, delivery)
    write_summary(env, delivery, reason)
    return 0


if __name__ == '__main__':
    sys.exit(main(os.environ))

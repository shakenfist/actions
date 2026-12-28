#!/usr/bin/env python3
# Copyright 2026 Michael Still and contributors

"""Say whether this repository's staged review would actually be published.

Run by the review-delivery-mode action, which supplies CI_WORKFLOW (the
name of the workflow hosting the reviewer, from github.workflow),
GH_TOKEN and GITHUB_REPOSITORY; the runner supplies GITHUB_OUTPUT and,
optionally, GITHUB_STEP_SUMMARY. Every read goes through `gh api`, and
nothing here writes to GitHub.

It writes `delivery=artifact` only when this repository carries a
publisher stub on its default branch, that workflow is active, and its
`workflow_run` trigger would fire for CI_WORKFLOW's completion.
Otherwise `delivery=inline`, which is what the reviewer already does.

Every uncertainty resolves to `inline` and nothing here fails the job,
because for a same-repository head the answer that costs something is an
`artifact` given wrongly: the review is rendered, paid for, staged where
nothing reads it, and the job goes green. That asymmetry does not hold
on a fork head, where the run's token is read-only whatever the caller
grants and an `inline` is the review discarded instead -- so a caller
must OR this answer with its own fork test rather than replace it. Why
CI_WORKFLOW has to be matched by name as well as the file being found,
and why the disabled check is a bonus rather than a requirement, is in
docs/actions.md under "review-delivery-mode".
"""

import base64
import collections
import json
import os
import re
import subprocess
import sys
import urllib.parse


STUB_PATH = '.github/workflows/pr-review-publish.yml'

REPO_RE = re.compile(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+')

# A line that opens a new mapping key, which a flow sequence spilling
# over several lines must not be read across.
NEW_KEY = re.compile(r'^[A-Za-z_][A-Za-z0-9_-]*:')

# A stalled gh must not hold the job open until GitHub's own limit. A
# composite action's steps cannot carry timeout-minutes, so the bounded
# wait that turns an unreachable GitHub into an `inline` has to be here
# rather than in the caller's step.
GH_TIMEOUT = 30

# The trigger keys that stop a publisher firing for a run it otherwise
# watches. docs/consuming.md calls the absence of a branch filter load
# bearing: a fork's head branch is named whatever the contributor chose,
# so any filter on branch names skips exactly the pull requests the
# publisher exists for.
BRANCH_FILTERS = ('branches', 'branches-ignore')

# The activity type a publisher has to watch, because it runs when the
# reviewer's run finishes. GitHub's default, with no `types:` at all,
# includes it.
FIRING_TYPE = 'completed'


Trigger = collections.namedtuple('Trigger', 'workflows types filters')


class ProbeError(Exception):
    """GitHub could not be asked, so the answer is unknown rather than no."""


class NotFound(ProbeError):
    """GitHub answered 404, which is an answer: the thing is not there."""


def annotate(message):
    """A workflow command's message, escaped the way the runner unescapes it."""
    return message.replace('%', '%25').replace('\r', '%0D').replace('\n', '%0A')


def error_status(body):
    try:
        return json.loads(body).get('status')
    except (ValueError, AttributeError):
        return None


# gh_api, error_status and the 404 detection are a copy of
# require-ci-success.py's. Scripts here are executed in place under
# hyphenated names and cannot import each other, so a fix to either
# belongs in both.
def gh_api(path):
    """GET a path through gh api and return the decoded JSON."""
    try:
        result = subprocess.run(['gh', 'api', '--method', 'GET', path], stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True, check=False, timeout=GH_TIMEOUT)
    except OSError as e:
        raise ProbeError('could not run gh: %s' % e)
    except subprocess.TimeoutExpired:
        raise ProbeError('gh api %s did not answer within %d seconds' % (path, GH_TIMEOUT))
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
    ref = urllib.parse.quote(branch, safe='')
    body = gh_api('repos/%s/contents/%s?ref=%s' % (repo, STUB_PATH, ref))
    encoding = body.get('encoding') if isinstance(body, dict) else None
    content = body.get('content') if isinstance(body, dict) else None
    if encoding != 'base64':
        # A file too large to inline comes back with `encoding: none` and
        # an empty `content`, which would otherwise decode to nothing and
        # read as a file carrying no trigger at all.
        raise ProbeError('%s on %s came back %r-encoded rather than base64, so it could not be read'
                         % (STUB_PATH, branch, encoding))
    if not isinstance(content, str):
        raise ProbeError('repos/%s/contents/%s returned no file content' % (repo, STUB_PATH))
    try:
        return base64.b64decode(content).decode('utf-8')
    except (ValueError, UnicodeDecodeError) as e:
        raise ProbeError('%s on %s could not be decoded: %s' % (STUB_PATH, branch, e))


def workflow_state(repo):
    """What GitHub says about the stub, or None if it cannot be told.

    The listing is repository-wide rather than ref-scoped, and is asked
    for one page of 100, which is the cap: a repository carrying more
    workflows than that reads as "cannot be told".

    A workflow absent from the listing is not taken as disabled: the
    listing lags a file that has just landed, and refusing on that would
    make the first run after the stub merges the one that stages nothing.
    Nor is a listing that cannot be read at all -- that needs `actions:
    read`, which the reviewer's job is not given, so this check is a
    bonus where the scope happens to be there and never the reason for an
    answer. docs/actions.md says why asking for the scope is not an
    option.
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


def opens_scalar(text, index):
    """Whether the quote at this index begins a scalar rather than sitting in one.

    An apostrophe inside an unquoted scalar would otherwise open a quote
    that never closes, so everything after it on the line -- a comment, a
    comma between two names -- would read as content.
    """
    return index == 0 or text[index - 1] in ' \t:[{,'


def strip_comment(line):
    """The line without its YAML comment, which a quoted '#' is not."""
    quote = None
    index = 0
    while index < len(line):
        char = line[index]
        if quote:
            if quote == "'" and char == "'" and line[index + 1:index + 2] == "'":
                index += 2
                continue
            if quote == '"' and char == '\\':
                index += 2
                continue
            if char == quote:
                quote = None
        elif char in '"\'' and opens_scalar(line, index):
            quote = char
        elif char == '#' and (index == 0 or line[index - 1] in ' \t'):
            return line[:index]
        index += 1
    return line


def unquote(item):
    item = item.strip()
    if len(item) >= 2 and item[0] == item[-1] and item[0] in '"\'':
        inner = item[1:-1]
        return inner.replace("''", "'") if item[0] == "'" else inner
    return item


def split_items(text):
    """Split a YAML flow sequence's body on its commas, ignoring quoted ones."""
    items = []
    current = ''
    quote = None
    for index, char in enumerate(text):
        if quote:
            current += char
            if char == quote:
                quote = None
        elif char in '"\'' and opens_scalar(text, index):
            quote = char
            current += char
        elif char == ',':
            items.append(current)
            current = ''
        else:
            current += char
    items.append(current)
    return items


def indent_of(line):
    return len(line) - len(line.lstrip())


def flow_items(lines, index, remainder):
    """The names in a `[...]` sequence, which may spill over several lines."""
    joined = remainder
    cursor = index
    while ']' not in joined and cursor + 1 < len(lines):
        cursor += 1
        following = lines[cursor].strip()
        # A sequence left unclosed stops at the next key rather than
        # swallowing it. `types: [completed]` is the line after this one
        # in the template, and absorbing it would close the bracket on a
        # name nobody wrote.
        if NEW_KEY.match(following):
            return []
        joined += ' ' + following
    if ']' not in joined:
        return []
    inner = joined[joined.index('[') + 1:joined.index(']')]
    return [unquote(item) for item in split_items(inner)]


def block_items(lines, index, indent):
    """The names in a `- ` sequence under a key at this indent.

    YAML lets the dash sit at the key's own column, so both columns have
    to be read. The sequence ends at the first line that is less indented
    than the key or is not an item, which is `types:` in the template.
    """
    names = []
    for following in lines[index + 1:]:
        if not following.strip():
            continue
        if indent_of(following) < indent or not following.strip().startswith('-'):
            break
        names.append(unquote(following.strip()[1:]))
    return names


def sequence_at(lines, cursor, key):
    """The names a key on this line holds, in either YAML sequence style.

    Both styles are read because `workflows:` is the one line in the stub
    each adopter hand-edits. An empty list means the key is there and its
    names could not be read, which every caller treats as an `inline`:
    a guess here would be a guess in the dangerous direction.
    """
    remainder = lines[cursor].strip()[len(key) + 1:].strip()
    if remainder.startswith('['):
        names = flow_items(lines, cursor, remainder)
    elif remainder:
        names = [unquote(remainder)]
    else:
        names = block_items(lines, cursor, indent_of(lines[cursor]))
    return [name for name in names if name]


def read_trigger(text):
    """What the stub's `workflow_run` trigger watches, or None if it has none.

    None means the file is not a publisher stub at all -- this
    repository's own copy of the path is the reusable workflow the stubs
    call, and is `on: workflow_call`.

    This reads the trigger's own keys rather than parsing the document,
    so that the probe needs nothing but the standard library on a runner.
    They are read from under the trigger rather than from anywhere in the
    file, so that a `workflows:` belonging to something else -- a
    workflow_dispatch input, a `with:` block -- is not read as the
    trigger's. A trigger written as an inline mapping on the
    `workflow_run:` line itself reads as a trigger watching nothing,
    which is an `inline`.
    """
    lines = [strip_comment(line).rstrip() for line in text.splitlines()]
    for index, line in enumerate(lines):
        if not line.strip().startswith('workflow_run:'):
            continue
        workflows, types, filters = [], None, []
        for cursor in range(index + 1, len(lines)):
            key = lines[cursor].strip()
            if not key:
                continue
            if indent_of(lines[cursor]) <= indent_of(line):
                break
            name = key.split(':', 1)[0] if ':' in key else ''
            if name == 'workflows' and not workflows:
                workflows = sequence_at(lines, cursor, name)
            elif name == 'types' and types is None:
                types = sequence_at(lines, cursor, name)
            elif name in BRANCH_FILTERS and name not in filters:
                filters.append(name)
        return Trigger(workflows, types, filters)
    return None


def quoted(names):
    return ', '.join('`%s`' % name for name in names)


def would_not_fire(trigger, branch):
    """Why this trigger would not fire for a completed run, or None.

    Every key here is one that leaves a stub naming the right workflow
    still never firing, which from inside the reviewer's job is
    indistinguishable from a publisher that works.
    """
    if trigger.filters:
        return ('%s on %s filters its workflow_run trigger by %s, which skips the fork branches a '
                'publisher exists for' % (STUB_PATH, branch, quoted(trigger.filters)))
    if trigger.types is not None and FIRING_TYPE not in trigger.types:
        return '%s on %s fires on %s rather than on `%s`, so it would not run when this workflow finishes' % (
            STUB_PATH, branch, quoted(trigger.types) or 'no activity type that could be read', FIRING_TYPE)
    if not trigger.workflows:
        return '%s on %s names no workflows in its workflow_run trigger that could be read' % (STUB_PATH, branch)
    return None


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

    # The trigger is read before the workflow listing so that a file at
    # the path which is not a stub costs neither the read nor a reason
    # naming a publisher. That is this repository's own case.
    trigger = read_trigger(source)
    if trigger is None:
        # As silent as a missing file: whatever sits at that path is not
        # a publisher stub, so nothing there was ever going to publish.
        return 'inline', '%s on %s carries no workflow_run trigger, so it is not a publisher stub' % (
            STUB_PATH, branch), False

    state = workflow_state(repo)
    if isinstance(state, str) and state and state != 'active':
        # Anything but active -- disabled_manually, disabled_inactivity,
        # disabled_fork -- is a workflow GitHub will not run. None is
        # "cannot be told", which is not a no.
        return 'inline', 'the publisher in %s is %s, so it would not run' % (STUB_PATH, state), True

    stopped = would_not_fire(trigger, branch)
    if stopped:
        return 'inline', stopped, True
    if ci_workflow not in trigger.workflows:
        return 'inline', '%s on %s watches %s, not `%s`, so it would never fire for this run' % (
            STUB_PATH, branch, quoted(trigger.workflows), ci_workflow), True
    return 'artifact', '%s on %s watches `%s`, so a staged review is published from there' % (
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

    if not REPO_RE.fullmatch(repo):
        delivery, reason = 'inline', 'GITHUB_REPOSITORY is %r, which is not owner/name, so no publisher ' \
            'could be looked for' % repo
        warn = True
    elif not env.get('GH_TOKEN'):
        # Without it gh falls back to whatever login the runner's home
        # directory holds, which on a shared runner is not this job's.
        delivery, reason = 'inline', 'GH_TOKEN is not set, so there is no token to look for a publisher with'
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
        print('::warning::%s' % annotate('The review will be posted by the reviewer itself: %s' % reason))
    write_output(env, delivery)
    write_summary(env, delivery, reason)
    return 0


if __name__ == '__main__':
    sys.exit(main(os.environ))

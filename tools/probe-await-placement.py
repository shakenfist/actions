#!/usr/bin/env python3
# Copyright 2026 Michael Still and contributors

"""Ask the installed shakenfist collection whether sf_instance has await_placement.

The slim topologies await every node at least to placement, because an unawaited create
returns before the scheduler's verdict and capacity_wait cannot see a preflight capacity
abort (shakenfist/actions#207). The option arrived in shakenfist/shakenfist#4746, and a
collection built from a branch cut before it rejects the option even when it is false, so
a build has to ask before passing it.

There are three answers here, not two:

  yes      the installed module documents await_placement, so pass it;
  no       the module is there and documents no such option, so omit it;
  unknown  the question could not be answered, so omit it.

Telling "no" from "unknown" is the point. "ansible-doc -t module -j some.missing.module"
exits 0 and prints "{}", so a zero exit and an opening brace do not mean the answer is
about this module: a missing collection, a collection that failed to load and an option
that is genuinely absent otherwise arrive as one answer, and a build would report a
broken collection as a deliberate "no". Both yes and no are claims about the module;
unknown is a claim about the probe.

Parsing happens here rather than in a Jinja expression because a set_fact has no
failed_when, so from_json raising on output that begins with "{" and is not JSON aborted
the play -- in a probe whose whole purpose is to fail soft.

Usage: probe-await-placement.py [--annotate] [--module NAME]

With no options it prints one of those three words on stdout, for a playbook to read,
and the reason on stderr. With --annotate it instead prints a GitHub Actions warning
annotation on stdout when the answer is not yes, and nothing when it is, so a CI step
can make a degraded build visible without anyone reading a green log. The exit status is
0 for every answer, including unknown: refusing to answer is not an error, and a build
without the option still builds, just without the replay.
"""

import argparse
import json
import subprocess
import sys


MODULE = 'shakenfist.shakenfist.sf_instance'
OPTION = 'await_placement'
TITLE = 'Preflight capacity aborts will not be replayed'
# A separate title so the two degraded answers are distinguishable at a glance
# in a run's annotation list, where "will not be replayed" on a build whose
# collection failed to install would be read as a branch predating #4746.
TITLE_UNKNOWN = 'Cannot tell whether preflight capacity aborts will be replayed'

# What a reader of the annotation needs to know: it is not fatal, and what it costs.
CONSEQUENCE = (
    'A preflight capacity abort on a node that is not awaited to boot will not be '
    'replayed, so a build refused for capacity fails at the SSH banner wait instead '
    '(shakenfist/actions#207). The build still runs; it just has no replay.')

YES = 'yes'
NO = 'no'
UNKNOWN = 'unknown'


def annotate(message):
    """Escape text the way the runner unescapes a workflow command's message.

    Without it, a diagnostic containing a newline could start a line of its own and inject a command.
    """
    return message.replace('%', '%25').replace('\r', '%0D').replace('\n', '%0A')


def tail(text, limit=200):
    """Return the last of text, collapsed to one line, for a diagnostic."""
    collapsed = ' '.join((text or '').split())
    if len(collapsed) <= limit:
        return collapsed
    return '...' + collapsed[-limit:]


def verdict(rc, stdout, stderr, module=MODULE):
    """Decide what ansible-doc's output says about the option.

    Returns (answer, reason). Kept separate from running ansible-doc so that the
    semantics -- which this repository's builds depend on and cannot exercise before
    merge -- are testable against each shape of output without a collection installed.
    """
    if rc != 0:
        return UNKNOWN, 'ansible-doc exited %s: %s' % (rc, tail(stderr) or 'no diagnostic')

    try:
        document = json.loads(stdout)
    except ValueError as e:
        return UNKNOWN, 'ansible-doc printed output that is not JSON (%s): %s' % (e, tail(stdout))

    if not isinstance(document, dict):
        return UNKNOWN, 'ansible-doc printed %s, not an object' % type(document).__name__

    if module not in document:
        # This is what a missing or unloadable collection looks like: exit 0, "{}" on
        # stdout and the real diagnostic on stderr, which is discarded by then.
        return UNKNOWN, ('ansible-doc said nothing about %s, which is what it prints when the collection is '
                         'missing or fails to load: %s' % (module, tail(stderr) or 'no diagnostic'))

    # Each hop is checked rather than defaulted with "or {}": that idiom
    # survives None and {} but raises AttributeError on a non-empty non-dict,
    # which is a traceback out of a probe whose contract is to answer.
    entry = document[module]
    if not isinstance(entry, dict):
        return UNKNOWN, ('the documentation for %s is %s, not an object'
                         % (module, type(entry).__name__))

    doc = entry.get('doc')
    options = doc.get('options') if isinstance(doc, dict) else None
    if not isinstance(options, dict):
        return UNKNOWN, 'the documentation for %s has no options mapping' % module

    if OPTION in options:
        return YES, '%s documents %s' % (module, OPTION)
    return NO, '%s documents no %s option' % (module, OPTION)


def probe(module=MODULE, run=None):
    """Run ansible-doc and return (answer, reason)."""
    run = run or subprocess.run
    try:
        # errors='replace' so that output which is not valid UTF-8 becomes an
        # answer of "unknown" rather than a UnicodeDecodeError from the decode
        # inside subprocess.run, which no caller here could catch usefully.
        done = run(['ansible-doc', '-t', 'module', '-j', module],
                   capture_output=True, text=True, check=False, errors='replace')
    except OSError as e:
        return UNKNOWN, 'could not run ansible-doc: %s' % e
    return verdict(done.returncode, done.stdout, done.stderr, module=module)


def main(argv=None):
    parser = argparse.ArgumentParser(description='Ask whether sf_instance has %s.' % OPTION)
    parser.add_argument('--annotate', action='store_true',
                        help='print a GitHub Actions warning annotation when the answer is not yes, '
                             'instead of printing the answer')
    parser.add_argument('--module', default=MODULE, help='the module to ask about (default: %s)' % MODULE)
    args = parser.parse_args(argv)

    # The CI step runs this bare in a "shell: bash" step, which GitHub runs
    # with -e, so a traceback here would fail the whole smoke build -- the
    # opposite of this script's contract, and on a merge that is the fleet
    # rather than one branch. The guards in verdict() are the real fix; this
    # is so that no later edit can turn a probe fault into a failed deploy.
    try:
        answer, reason = probe(module=args.module)
    except Exception as e:
        answer, reason = UNKNOWN, 'the probe failed: %s: %s' % (type(e).__name__, e)

    if not args.annotate:
        print(answer)
        print(reason, file=sys.stderr)
        return 0

    if answer == NO:
        title = TITLE
        detail = 'The installed collection does not document %s: %s' % (OPTION, reason)
    elif answer == UNKNOWN:
        title = TITLE_UNKNOWN
        # Not "the collection does not document it": that is the conflation
        # push audit finding 2 was filed about, and this is the report a human
        # actually reads.
        detail = ('The probe could not tell whether the installed collection documents %s, so it '
                  'is omitted: %s' % (OPTION, reason))
    else:
        return 0

    print('::warning title=%s::%s' % (title, annotate('%s %s' % (detail, CONSEQUENCE))))
    return 0


if __name__ == '__main__':
    sys.exit(main())

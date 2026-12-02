#!/usr/bin/env python3

"""Tests for renovate.json's custom manager.

A regex manager that matches nothing looks exactly like one that
works: no pull request arrives either way, and the absence of one is
the normal state for a dependency that has not moved. That is the
whole hazard this file exists for. tools/mermaid-lint.sh holds the
fleet's only copy of the mermaid-cli image pin, the manager added for
#282 is what moves it, and nothing else in CI would notice the regex
going stale -- the renovate-config-validator checks the shape of the
config, not whether a pattern matches anything.

What this cannot do is run Renovate. The patterns are JavaScript
regular expressions evaluated by Renovate's own engine, and these
tests read them with Python's `re` after translating `(?<name>` to
`(?P<name>`, which is a second opinion rather than the same opinion.
So the two halves are:

  * These tests, which run on every pull request, and which fail the
    day the pin's layout in the shell script and the pattern in the
    config stop agreeing -- whichever of the two moved.

  * A check against the real engine, by hand, when the pattern itself
    changes. At the version this fleet runs:

        docker run --rm -v "$PWD":/work -w /work \\
            -e RENOVATE_CONFIG_FILE=/work/renovate.json \\
            -e LOG_LEVEL=debug \\
            ghcr.io/renovatebot/renovate:44.227.4 \\
            --platform=local --dry-run=extract

    which prints the extracted depName, currentValue and
    currentDigest. Note that the fleet preset in `extends` cannot be
    resolved by the local platform, so that run needs a config holding
    the customManagers entry alone, plus
    `"enabledManagers": ["custom.regex"]`.

Run with: python3 -m unittest tests.test_renovate_config
"""

import json
import os
import re
import subprocess
import tempfile
import unittest

from tests.helpers import REPO_ROOT


PINNED_SCRIPT = 'tools/mermaid-lint.sh'


def javascript_to_python(pattern):
    """Renovate's named groups, as Python's re spells them.

    Only the group syntax differs for the patterns here; a pattern
    using any other JavaScript-only construct would fail to compile
    below, which is the right answer, because this file could not then
    claim to be checking it.

    A lookbehind is the one "(?<" that is not a named group, and it is
    not JavaScript-only either -- "(?<=" and "(?<!" mean the same thing
    in Python -- so rewriting it would turn a valid pattern into
    "(?P<=" and fail the test for a fault that is not there. Left
    alone, which is why the substitution is conditional rather than a
    str.replace.
    """
    return re.sub(r'\(\?<(?![=!])', '(?P<', pattern)


class CustomManagerTest(unittest.TestCase):
    def setUp(self):
        with open(os.path.join(REPO_ROOT, 'renovate.json')) as f:
            self.config = json.load(f)
        self.managers = self.config.get('customManagers', [])
        self.assertTrue(
            self.managers,
            'renovate.json has no customManagers, so the mermaid-cli '
            'image pin moves only when somebody notices (#282)')
        with open(os.path.join(REPO_ROOT, PINNED_SCRIPT)) as f:
            self.script = f.read()

    def manager_for(self, pattern):
        for manager in self.managers:
            if pattern in manager.get('managerFilePatterns', []):
                return manager
        self.fail('no custom manager covers %s' % pattern)

    def test_every_manager_file_pattern_names_a_file_that_exists(self):
        """A pattern naming no file is the silent-failure shape again."""
        for manager in self.managers:
            patterns = manager.get('managerFilePatterns')
            self.assertTrue(
                patterns,
                'a custom manager has no managerFilePatterns: %s'
                % manager.get('description', '<undescribed>'))
            for pattern in patterns:
                with self.subTest(pattern=pattern):
                    # Every pattern this repository uses is a literal
                    # path. A glob would need resolving instead, and
                    # this assertion is what says so rather than
                    # silently passing one.
                    self.assertNotRegex(
                        pattern, r'[*?\[\]]',
                        '%s is a glob; this test only resolves literal '
                        'paths, so teach it the glob or name the file'
                        % pattern)
                    self.assertTrue(
                        os.path.isfile(os.path.join(REPO_ROOT, pattern)),
                        '%s is matched by a custom manager but does not '
                        'exist' % pattern)

    def test_the_custom_manager_still_matches_the_pin(self):
        """The regex, against the file it is pointed at.

        Not a fixture: the real script, so the day somebody reformats
        the two pin lines -- joins them, swaps their order, moves the
        digest into the tag -- this fails rather than the pin quietly
        stopping being watched.
        """
        manager = self.manager_for(PINNED_SCRIPT)
        self.assertEqual(manager.get('customType'), 'regex')
        self.assertEqual(manager.get('datasourceTemplate'), 'docker')

        matches = []
        for pattern in manager['matchStrings']:
            compiled = re.compile(javascript_to_python(pattern))
            matches.extend(compiled.finditer(self.script))

        self.assertEqual(
            len(matches), 1,
            "renovate.json's matchStrings match %d times in %s, not once; "
            'a manager matching nothing is indistinguishable from one '
            'that works' % (len(matches), PINNED_SCRIPT))
        groups = matches[0].groupdict()

        # Parsed out of the script independently, so the assertion is
        # the regex against the file rather than the regex against
        # itself.
        tag = re.search(r'^IMAGE_TAG="([^"]+)"$', self.script, re.M)
        self.assertIsNotNone(tag, '%s no longer sets IMAGE_TAG' % PINNED_SCRIPT)
        name, _, version = tag.group(1).rpartition(':')
        digest = re.search(r'^IMAGE="\$\{IMAGE_TAG\}@(sha256:[0-9a-f]{64})"$',
                           self.script, re.M)
        self.assertIsNotNone(
            digest, '%s no longer pins a digest beside the tag' % PINNED_SCRIPT)

        self.assertEqual(groups.get('depName'), name)
        self.assertEqual(groups.get('currentValue'), version)
        self.assertEqual(groups.get('currentDigest'), digest.group(1))

    def test_all_three_readers_of_the_pin_agree(self):
        """Three things read the same two lines; they must agree.

        tools/mermaid-lint.sh writes the pin, renovate.json's regex
        moves it, and tools/ci-check-mermaid-pin.sh asks the registry
        whether the tag and the digest still name the same image. The
        third is the one nothing else would catch going stale: it runs
        only in the lane, so a `sed` of its own that stopped finding
        the lines would report a parse failure in CI rather than
        silently passing -- but it would report it on somebody else's
        pull request. This fails here instead.

        --print is the docker-free half of that script, which is why
        it exists.
        """
        printed = subprocess.run(
            [os.path.join(REPO_ROOT, 'tools/ci-check-mermaid-pin.sh'),
             '--print'],
            cwd=REPO_ROOT, capture_output=True, text=True)
        self.assertEqual(printed.returncode, 0, printed.stderr)
        tag, digest = printed.stdout.split()

        manager = self.manager_for(PINNED_SCRIPT)
        matches = []
        for pattern in manager['matchStrings']:
            compiled = re.compile(javascript_to_python(pattern))
            matches.extend(compiled.finditer(self.script))
        self.assertEqual(len(matches), 1)
        groups = matches[0].groupdict()

        self.assertEqual(
            '%s:%s' % (groups['depName'], groups['currentValue']), tag,
            "renovate.json's regex and ci-check-mermaid-pin.sh read a "
            'different tag out of %s' % PINNED_SCRIPT)
        self.assertEqual(
            groups['currentDigest'], digest,
            "renovate.json's regex and ci-check-mermaid-pin.sh read a "
            'different digest out of %s' % PINNED_SCRIPT)

    def test_the_regex_will_not_match_the_tag_without_the_digest(self):
        """A bump has to move both lines or neither.

        The digest is only meaningful as the one that tag resolved to.
        A pattern that could match the tag line on its own would let
        Renovate propose a tag update while the digest went on pinning
        the old image -- the pin reading as current and resolving to
        something else, which is worse than the stale pin this manager
        was added to fix.
        """
        manager = self.manager_for(PINNED_SCRIPT)
        tag_only = re.sub(r'^IMAGE="\$\{IMAGE_TAG\}@sha256:[0-9a-f]{64}"$',
                          'IMAGE="${IMAGE_TAG}"', self.script, flags=re.M)
        self.assertNotEqual(tag_only, self.script,
                            'the digest line was not found, so this test '
                            'proves nothing')
        for pattern in manager['matchStrings']:
            with self.subTest(pattern=pattern):
                compiled = re.compile(javascript_to_python(pattern))
                self.assertIsNone(
                    compiled.search(tag_only),
                    'the pattern matches a script whose digest has been '
                    'removed, so a tag-only update could be proposed')


class PatternTranslationTest(unittest.TestCase):
    """The one rewrite javascript_to_python does, and its boundary.

    Renovate's patterns are JavaScript, and its named groups are
    spelled "(?<name>" where Python spells them "(?P<name>". A
    str.replace of "(?<" also rewrites a lookbehind, which is not a
    JavaScript-only construct -- "(?<=" and "(?<!" mean the same thing
    in both -- so a pattern that grew one would be turned into an
    uncompilable "(?P<=" and fail the tests above for a fault that is
    not in renovate.json.

    Latent today, because the pattern has no lookbehind. Pinned
    anyway: the next person to add one would be sent to look at their
    regex rather than at this helper.
    """

    def test_a_named_group_is_rewritten(self):
        self.assertEqual(javascript_to_python(r'(?<depName>[^:]+)'),
                         r'(?P<depName>[^:]+)')

    def test_a_lookbehind_is_left_alone(self):
        for pattern in (r'(?<=IMAGE_TAG=")x', r'(?<!#)IMAGE_TAG'):
            with self.subTest(pattern=pattern):
                translated = javascript_to_python(pattern)
                self.assertEqual(translated, pattern)
                # Compiles, which is the property the rewrite would
                # have cost: "(?P<=" is a syntax error, reported as a
                # bad group name a reader would go looking for.
                re.compile(translated)


class PinRegistryHalfTest(unittest.TestCase):
    """The half of ci-check-mermaid-pin.sh that talks to a registry.

    Everything above tests the script's parse, which is what --print
    exists for. What the pull and the RepoDigests comparison do with
    the answer ran only in the lane, where its two interesting cases
    are an upstream event nobody can arrange: a tag the publisher has
    moved, and an image docker knows by two digests at once.

    A stub docker makes both arrangeable. It is the same device
    tests/test_mermaid_lint.py uses on the renderer, and for the same
    reason -- the suite has no docker daemon, and the branch that
    matters here is the one that decides whether a correct pin fails
    the lane.
    """

    SCRIPT = os.path.join(REPO_ROOT, 'tools/ci-check-mermaid-pin.sh')

    def pinned(self):
        """The tag and digest the script itself reads, through --print."""
        printed = subprocess.run([self.SCRIPT, '--print'], cwd=REPO_ROOT,
                                 capture_output=True, text=True)
        self.assertEqual(printed.returncode, 0, printed.stderr)
        tag, digest = printed.stdout.split()
        return tag, digest

    def run_against(self, repo_digests):
        """Run the script with a stub docker reporting these digests.

        The stub answers `pull` with success and `image inspect` with
        the lines given, which is the whole of what the script asks a
        daemon for. Printed as a template in the shell rather than
        built in Python so that the one-digest and two-digest cases
        differ only in the data.
        """
        with tempfile.TemporaryDirectory() as stub_dir:
            stub = os.path.join(stub_dir, 'docker')
            with open(stub, 'w') as f:
                f.write('#!/bin/sh\n'
                        'case "$1" in\n'
                        '  pull) exit 0 ;;\n'
                        '  image) cat <<\'EOF\'\n'
                        + ''.join('%s\n' % d for d in repo_digests)
                        + 'EOF\n'
                        '        ;;\n'
                        '  *) echo "stub docker: unexpected $*" >&2; exit 2 ;;\n'
                        'esac\n')
            os.chmod(stub, 0o755)
            env = dict(os.environ)
            env['PATH'] = stub_dir + os.pathsep + env['PATH']
            return subprocess.run([self.SCRIPT], cwd=REPO_ROOT, env=env,
                                  capture_output=True, text=True)

    def test_a_second_digest_for_the_same_image_is_not_a_mismatch(self):
        """Two RepoDigests is a cache artefact, not a moved tag.

        Docker records a RepoDigest per reference an image was pulled
        by, so on a shared self-hosted runner one image can carry both
        the index digest this pin uses and a platform-manifest digest
        some earlier job pulled the same content by. Refusing more
        than one line fails the lane for a reason that has nothing to
        do with the pin -- a false red on the check whose job is to be
        believed. The pinned digest has only to be among them.
        """
        tag, digest = self.pinned()
        name = tag.rpartition(':')[0]
        other = 'sha256:' + 'ab' * 32
        self.assertNotEqual(other, digest, 'the decoy digest is the real one')
        result = self.run_against(['%s@%s' % (name, digest),
                                   '%s@%s' % (name, other)])
        self.assertEqual(
            result.returncode, 0,
            'the pin check failed on an image docker knows by two digests, '
            'one of which is the pinned one\n%s\n%s'
            % (result.stdout, result.stderr))
        # Still visible, because the one case membership waves through
        # is a tag re-pushed with content identical for this platform.
        self.assertIn(other, result.stderr + result.stdout,
                      'the extra digest is not reported anywhere, so an '
                      'ambiguous pull leaves no trace')

    def test_a_moved_tag_is_still_refused(self):
        """The check that membership must not have cost us.

        A tag resolving to something the script does not pin is the
        failure this exists for, and the message has to name both
        digests: a reader whose pull request did not touch the pin
        needs to be told the publisher moved the tag, not sent to
        their own diff.
        """
        tag, digest = self.pinned()
        name = tag.rpartition(':')[0]
        moved = 'sha256:' + 'cd' * 32
        result = self.run_against(['%s@%s' % (name, moved)])
        self.assertEqual(result.returncode, 1,
                         'a tag resolving to an unpinned digest passed\n%s\n%s'
                         % (result.stdout, result.stderr))
        self.assertIn(moved, result.stderr)
        self.assertIn(digest, result.stderr)

    def test_an_image_reporting_no_digest_is_an_error(self):
        """An empty answer is not a passing one.

        Comparing against nothing is the shape of a check that passes
        having looked at nothing, which is the failure mode the whole
        of this lane is about.
        """
        result = self.run_against([])
        self.assertEqual(result.returncode, 1,
                         'an image reporting no repository digest passed\n'
                         '%s\n%s' % (result.stdout, result.stderr))
        self.assertIn('reported no', result.stderr)


if __name__ == '__main__':
    unittest.main()

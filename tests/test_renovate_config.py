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
import unittest

from tests.helpers import REPO_ROOT


PINNED_SCRIPT = 'tools/mermaid-lint.sh'


def javascript_to_python(pattern):
    """Renovate's named groups, as Python's re spells them.

    Only the group syntax differs for the patterns here; a pattern
    using any other JavaScript-only construct would fail to compile
    below, which is the right answer, because this file could not then
    claim to be checking it.
    """
    return pattern.replace('(?<', '(?P<')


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


if __name__ == '__main__':
    unittest.main()

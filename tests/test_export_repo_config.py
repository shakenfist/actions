#!/usr/bin/env python3

"""Tests for the ruleset filter in export-repo-config.yml.

The export records each ruleset under .github/exported-config/ so that a
change to one shows up as a diff, and a pull request is opened when it
does. bypass_actors -- who may push past a branch ruleset -- is the
field that was silently exempt from all of that.

GitHub omits bypass_actors entirely from a ruleset's representation for
a reader without the repository's admin permission, and GITHUB_TOKEN is
such a reader. The filter mapped it with ``[.bypass_actors[]? | ...]``,
and jq's ``?`` turns a missing key into ``[]``, so every exported
ruleset in the fleet recorded no bypass actors however many it had. The
value then never changed, so the drift check never fired: ryll's
"Develop branch" ruleset was last updated 2026-10-31 and its export has
not moved since 2026-08-21, through a successful run every day.

These tests run the step's own jq program -- extracted from the
workflow, so a filter that stops asking has("bypass_actors") fails here
-- against both shapes of response. gh's bundled jq is not importable,
so they shell out to the jq binary and skip when it is absent.
"""

import json
import os
import re
import shutil
import subprocess
import unittest

import yaml

from tests.helpers import REPO_ROOT


WORKFLOW = os.path.join(REPO_ROOT, '.github', 'workflows', 'export-repo-config.yml')

# A ruleset as an admin reader sees it, with two bypass actors: the shape
# ryll's "Develop branch" ruleset (18708684) really has.
WITH_BYPASS_ACTORS = {
    'id': 18708684,
    'name': 'Develop branch',
    'enforcement': 'active',
    'target': 'branch',
    'conditions': {'ref_name': {'include': ['~DEFAULT_BRANCH'], 'exclude': []}},
    'rules': [{'type': 'deletion'},
              {'type': 'required_status_checks',
               'parameters': {'strict_required_status_checks_policy': False}}],
    'bypass_actors': [{'actor_id': 5538020, 'actor_type': 'Integration', 'bypass_mode': 'always',
                       'ignored': 'dropped by the filter'},
                      {'actor_id': 11722172, 'actor_type': 'Team', 'bypass_mode': 'always'}],
}

# The same ruleset as a reader without admin sees it: no bypass_actors
# key at all. Verified against public repositories the test author does
# not administer, where has("bypass_actors") is false on
# GET /repos/{owner}/{repo}/rulesets/{id}.
WITHOUT_BYPASS_ACTORS = {k: v for k, v in WITH_BYPASS_ACTORS.items() if k != 'bypass_actors'}

# A ruleset that genuinely allows nobody past it.
EMPTY_BYPASS_ACTORS = dict(WITH_BYPASS_ACTORS, bypass_actors=[])

# The key present and null, which is the shape the *list* endpoint
# returns even to an admin reader. The export reads each ruleset
# individually, so it should not meet this -- but the filter's third
# branch exists for it, and `[null[] | ...]` would be a jq error rather
# than an empty list, so the branch is load-bearing.
NULL_BYPASS_ACTORS = dict(WITH_BYPASS_ACTORS, bypass_actors=None)


class ExportRulesetFilterTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(WORKFLOW) as f:
            workflow = yaml.safe_load(f)
        steps = workflow['jobs']['export-config']['steps']
        export = [s for s in steps if s.get('name') == 'Export repository settings'][0]
        cls.step = export['run']

        # The ruleset body filter is the single-quoted jq program on the
        # gh api call that writes ruleset-<name>.json.
        matches = re.findall(r"rulesets/\$\{ruleset_id\} --jq '(.*?)' > \"\.github/exported-config/ruleset-",
                             cls.step, re.DOTALL)
        assert len(matches) == 1, matches
        cls.filter = matches[0]

        # The metadata call is what the warning reads, and it has to ask
        # the same question the filter does.
        cls.metadata_filter = re.findall(r"--jq '(\[\.name.*?)'", cls.step, re.DOTALL)
        assert len(cls.metadata_filter) == 1, cls.metadata_filter

    def setUp(self):
        if not shutil.which('jq'):
            # A skip would hide this whole file in CI, which is where it
            # matters, so under CI the absence of jq is a failure. On a
            # developer host without jq it stays a skip.
            if os.environ.get('CI'):
                self.fail('jq is not installed, so the export filter was not checked')
            self.skipTest('jq is not installed')

    def jq(self, program, document):
        result = subprocess.run(['jq', program], input=json.dumps(document),
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, check=True)
        return json.loads(result.stdout)

    def test_an_absent_bypass_actors_key_exports_as_null_not_empty(self):
        exported = self.jq(self.filter, WITHOUT_BYPASS_ACTORS)
        self.assertIsNone(exported['bypass_actors'],
                          'a ruleset whose bypass actors this token may not read must export as null; '
                          '[] would claim nobody may bypass it')

    def test_a_ruleset_with_no_bypass_actors_still_exports_as_empty(self):
        self.assertEqual(self.jq(self.filter, EMPTY_BYPASS_ACTORS)['bypass_actors'], [])

    def test_bypass_actors_are_exported_when_they_can_be_read(self):
        exported = self.jq(self.filter, WITH_BYPASS_ACTORS)
        self.assertEqual(exported['bypass_actors'], [
            {'actor_id': 5538020, 'actor_type': 'Integration', 'bypass_mode': 'always'},
            {'actor_id': 11722172, 'actor_type': 'Team', 'bypass_mode': 'always'},
        ])

    def test_a_null_bypass_actors_exports_as_null_rather_than_erroring(self):
        exported = self.jq(self.filter, NULL_BYPASS_ACTORS)
        self.assertIsNone(exported['bypass_actors'])

    def test_the_two_readable_shapes_do_not_export_the_same_bytes(self):
        # The point of the change: an export made without the permission
        # to read bypass actors must differ from one made with it over a
        # ruleset that has none. Otherwise the drift check cannot tell
        # them apart, which is how this went unnoticed.
        self.assertNotEqual(self.jq(self.filter, WITHOUT_BYPASS_ACTORS),
                            self.jq(self.filter, EMPTY_BYPASS_ACTORS))

    def test_the_rest_of_the_ruleset_is_exported_as_before(self):
        exported = self.jq(self.filter, WITH_BYPASS_ACTORS)
        self.assertEqual(sorted(exported),
                         ['bypass_actors', 'conditions', 'enforcement', 'name', 'rules', 'target'])
        self.assertEqual(exported['name'], 'Develop branch')
        self.assertEqual(exported['enforcement'], 'active')
        self.assertEqual(exported['target'], 'branch')
        self.assertEqual(exported['conditions'], WITH_BYPASS_ACTORS['conditions'])
        self.assertEqual(exported['rules'], [
            {'type': 'deletion', 'parameters': None},
            {'type': 'required_status_checks',
             'parameters': {'strict_required_status_checks_policy': False}},
        ])

    def test_the_metadata_call_reports_whether_bypass_actors_were_readable(self):
        program = self.metadata_filter[0]
        for document, expected in ((WITH_BYPASS_ACTORS, 'true'),
                                   (EMPTY_BYPASS_ACTORS, 'true'),
                                   (NULL_BYPASS_ACTORS, 'true'),
                                   (WITHOUT_BYPASS_ACTORS, 'false')):
            with self.subTest(expected=expected):
                result = subprocess.run(['jq', '-r', program], input=json.dumps(document),
                                        stdout=subprocess.PIPE, text=True, check=True)
                name, readable = result.stdout.rstrip('\n').split('\t')
                self.assertEqual(name, 'Develop branch')
                self.assertEqual(readable, expected)

    def test_the_step_warns_when_bypass_actors_could_not_be_read(self):
        self.assertIn('if [ "${bypass_readable}" != "true" ]; then', self.step)
        warning = [line for line in self.step.splitlines() if '::warning::' in line]
        self.assertEqual(len(warning), 1, warning)
        self.assertIn('bypass_actors null', warning[0])


if __name__ == '__main__':
    unittest.main()

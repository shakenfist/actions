#!/usr/bin/env python3

"""Tests for smoke-cluster.yml's bound runner.

The job is bound to a runner of its own rather than asking for a pool:
it names bound-<image>, bound-<size> and a bind- token unique to the
call, and nothing else. actionlint validates a literal label against
.github/actionlint.yaml and ignores one built by an expression, so the
bind- element -- the whole mechanism -- is invisible to the lint job,
and a typo in it is first observed as a job that queues forever in
every consumer rather than as an error here.

The fleet's
https://github.com/shakenfist/development/blob/main/docs/audits/workflow-standards.md
vm-runner-size check does read the bound form, and already requires one
bound-<image>, one literal bound-<size>, exactly one bind- element
carrying github.run_id and github.run_attempt, and nothing beyond
self-hosted alongside them. The duplication here is deliberate and
narrow: that audit runs daily in another repository and files an issue,
while a merge to main here deploys to ten others within the hour, so
those invariants are worth failing in this repository's own CI as well.

One invariant no gate anywhere covers is the per-call discriminator.
The audit requires the run and the attempt, which make the token unique
per *run*; it cannot know that this workflow is reusable and that a
caller may invoke it several times inside one run. Dropping
inputs.concurrency_key from the token would leave it matching every
pattern, pass every gate, and silently pool the four lanes of
shakenfist's functional-lanes.yml that build slim-primary back together
-- which is what the binding exists to stop.

The bound form, the collision rule and the reap of an unclaimed bound
runner are shakenfist/private-ci docs/capacity-claims.md, "Binding a
job to its runner".
"""

import os
import re
import unittest

import yaml

from tests.helpers import REPO_ROOT


WORKFLOW_DIR = os.path.join(REPO_ROOT, '.github', 'workflows')


class BoundRunnerTest(unittest.TestCase):
    # A bound job names these and nothing else. Keep in step with the
    # bound form in shakenfist/private-ci docs/capacity-claims.md,
    # "Binding a job to its runner".
    GITHUB_DEFAULT_LABELS = frozenset({'self-hosted', 'linux', 'x64'})
    PLAIN_SIZES = frozenset({'xs', 's', 's-cloud', 's-cluster', 'm', 'l', 'xl'})

    def setUp(self):
        with open(os.path.join(WORKFLOW_DIR, 'smoke-cluster.yml')) as f:
            self.labels = yaml.safe_load(f)['jobs']['smoke_cluster']['runs-on']
        self.assertIsInstance(
            self.labels, list,
            'smoke_cluster must name its runner as a list of labels; an '
            'expression or a runner group would slip past every check here')
        self.bind = [x for x in self.labels if x.startswith('bind-')]
        self.bound = [x for x in self.labels if x.startswith('bound-')]

    def token(self):
        """The one bind- element, asserted rather than indexed.

        A runs-on reverted to the pooled form has none, and an
        IndexError here would bury the reason under a traceback in
        every test that reads the token.
        """
        self.assertEqual(
            1, len(self.bind),
            'smoke_cluster names %d bind- elements, so it is not bound to '
            'its own runner; a binding needs exactly one' % len(self.bind))
        return self.bind[0]

    def test_the_bound_labels_are_registered_with_actionlint(self):
        # Every literal label must be in actionlint.yaml or the lint job
        # fails; the bind- element is an expression, which actionlint
        # skips, so it is excluded here for the same reason.
        with open(os.path.join(REPO_ROOT, '.github', 'actionlint.yaml')) as f:
            known = set(yaml.safe_load(f)['self-hosted-runner']['labels'])
        for label in self.labels:
            if '${{' in label:
                continue
            with self.subTest(label=label):
                self.assertTrue(
                    label in known or label in self.GITHUB_DEFAULT_LABELS,
                    '%s is a literal runner label that is not registered in '
                    '.github/actionlint.yaml' % label)

    def test_the_bound_job_names_nothing_a_pooled_job_could_match(self):
        # GitHub gives a job to any runner whose labels are a superset
        # of the job's, so a bound runner that also advertised `vm`,
        # `debian-13` or `s` could be taken by one of the fleet's many
        # [self-hosted, debian-13, s] jobs -- and this job would then
        # wait for a second runner while an unrelated job used its.
        self.token()
        self.assertEqual(
            2, len(self.bound),
            'a binding needs exactly one bound-<image> and one bound-<size>, '
            'not %d bound- labels' % len(self.bound))
        for label in self.bound:
            with self.subTest(label=label):
                self.assertNotIn(
                    '${{', label,
                    '%s must name its image or size literally, or no lint '
                    'and no audit can read which one it asked for' % label)
        extra = [
            x for x in self.labels
            if x not in self.bind and x not in self.bound
            and x not in self.GITHUB_DEFAULT_LABELS]
        self.assertEqual(
            [], extra,
            '%s sits beside the bound form; a bound job names no plain '
            'image, no plain size and no "vm" label' % extra)
        self.assertNotIn('vm', self.labels)
        self.assertEqual(
            set(), self.PLAIN_SIZES & set(self.labels),
            'a bound job names bound-<size>, never a plain size token')

    def test_the_bind_token_is_unique_per_run_attempt_and_call(self):
        # run_id and run_attempt are the fleet audit's requirement. The
        # third is this workflow's own: it is reusable, so run_id is its
        # CALLER's, and shakenfist's functional-lanes.yml builds
        # slim-primary in four lanes of one run. Without a per-call
        # term those four share a token and pool again. concurrency_key
        # already exists for exactly that disambiguation, so the token
        # keys on it rather than on a second copy of the same idea.
        token = self.token()
        for term in ('github.run_id', 'github.run_attempt',
                     'inputs.concurrency_key'):
            with self.subTest(term=term):
                self.assertIn(
                    term, token,
                    'the bind- token does not reference %s, so it is not '
                    'unique per run, attempt and call site' % term)

    def test_the_literal_part_of_the_token_is_conductor_legal(self):
        # The conductor matches a token against
        # ^bind-[0-9]+-[0-9]+-[a-z0-9-]+$ before it starts anything, and
        # a token that fails gets no runner at all -- the job waits for
        # GitHub's 24 hour queue cancellation rather than failing a
        # step. The expressions cannot be evaluated here, but the parts
        # written by hand can: an upper-case letter or an underscore in
        # the slug would be unschedulable with no error anywhere.
        slug = re.sub(r'\$\{\{[^}]*\}\}', '', self.token())
        self.assertRegex(
            slug, r'^bind-[a-z0-9-]*$',
            "the literal part of the bind- token must be lower case "
            "letters, digits and dashes to match the conductor's "
            '^bind-[0-9]+-[0-9]+-[a-z0-9-]+$')


if __name__ == '__main__':
    unittest.main()

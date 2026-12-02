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
    # The conductor strips "bound-" and matches what is left exactly
    # against its image table and its size table, so a binding needs
    # one of each. Keep in step with CI_IMAGES and CI_SIZES in
    # shakenfist/private-ci conductor/provisioner.py: an image the
    # conductor has and this set does not fails here rather than in
    # the fleet, which is the right way round.
    PLAIN_IMAGES = frozenset({'debian-13', 'debian-13-docker',
                              'rocky-9', 'rocky-10'})

    # The conductor's own pattern, from BIND_TOKEN_RE in
    # shakenfist/private-ci conductor/binding.py. It is matched before
    # anything is started, and a token that fails it gets no runner at
    # all. Written once here and asserted below to be the same string
    # the workflow and docs/consuming.md quote, because every copy of
    # it in this repository is hand maintained.
    CONDUCTOR_TOKEN_RE = r'^bind-[0-9]+-[0-9]+-[a-z0-9-]+$'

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

    def test_one_bound_label_is_the_image_and_the_other_is_the_size(self):
        # Counting two bound- labels does not say which is which, and
        # the conductor needs one of each: it strips the prefix and
        # matches the remainder against its image table and its size
        # table. A runs-on naming bound-s and bound-m, or two images,
        # is a malformed binding and so gets no runner and no error --
        # the same silent queue wait as a bad token.
        self.token()
        names = {x[len('bound-'):] for x in self.bound}
        self.assertEqual(
            1, len(names & self.PLAIN_SIZES),
            'the bound form needs exactly one bound-<size>, and %s '
            'names %d' % (sorted(self.bound), len(names & self.PLAIN_SIZES)))
        self.assertEqual(
            1, len(names & self.PLAIN_IMAGES),
            'the bound form needs exactly one bound-<image>, and %s '
            'names %d' % (sorted(self.bound), len(names & self.PLAIN_IMAGES)))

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

    def test_the_token_matches_the_conductor_pattern_once_substituted(self):
        # The conductor matches a token against CONDUCTOR_TOKEN_RE
        # before it starts anything, and a token that fails gets no
        # runner at all -- the job waits for GitHub's 24 hour queue
        # cancellation rather than failing a step.
        #
        # Checking the hand-written characters alone is not enough,
        # because the pattern constrains position too: the run and the
        # attempt must be the first two elements, and a token written
        # bind-smoke-cluster-<run>-<attempt>-<key> has a legal charset
        # and all three terms and is still unschedulable. So substitute
        # each expression with something of its own shape and match the
        # whole thing, which subsumes the charset check: an upper-case
        # letter or an underscore in the literal part fails here too.
        filled = re.sub(
            r'\$\{\{[^}]*\}\}', self._substitute, self.token())
        self.assertRegex(
            filled, self.CONDUCTOR_TOKEN_RE,
            'the bind- token becomes %r at run time, which the '
            "conductor does not accept, so no runner is started and "
            'nothing reports it' % filled)

    @staticmethod
    def _substitute(match):
        """One expression, as something of the shape it evaluates to."""
        text = match.group(0)
        if 'github.run_id' in text:
            return '12345'
        if 'github.run_attempt' in text:
            return '1'
        # The discriminator. A caller-supplied slug; the charset rule
        # on it is the input's documentation and docs/consuming.md, and
        # is not this assertion's business.
        return 'example'

    def test_the_discriminator_keeps_a_fallback(self):
        # The per-call term is an || expression precisely so that a
        # caller passing no concurrency_key still gets a token of its
        # own. Dropping the fallback leaves the expression empty for
        # such a caller, the token ends in a dash, and the conductor's
        # pattern -- which requires at least one character after it --
        # rejects it. That failure is invisible to every other
        # assertion here: the terms are all still present and the
        # literal charset is still legal.
        token = self.token()
        self.assertRegex(
            token, r'\$\{\{[^}]*\|\|[^}]*\}\}',
            'the bind- token has no || fallback in its discriminator, '
            'so a caller passing no concurrency_key substitutes an '
            'empty string and the token is unschedulable')
        for term in ('inputs.concurrency_key', 'inputs.topology'):
            with self.subTest(term=term):
                self.assertIn(term, token)

    def test_the_conductor_pattern_is_quoted_identically_everywhere(self):
        # The pattern is the conductor's, and this repository holds
        # three hand-typed copies of it: this test, the
        # concurrency_key input's own documentation, and
        # docs/consuming.md, which is what a consumer reads before
        # choosing a key. A copy that drifts tells someone the wrong
        # rule, and the rule's whole point is that breaking it reports
        # nothing anywhere.
        quoted = self.CONDUCTOR_TOKEN_RE
        for path in (os.path.join(WORKFLOW_DIR, 'smoke-cluster.yml'),
                     os.path.join(REPO_ROOT, 'docs', 'consuming.md')):
            with self.subTest(path=os.path.basename(path)):
                with open(path) as f:
                    body = f.read()
                self.assertIn(
                    quoted, body,
                    '%s does not quote the conductor pattern %s; the '
                    'copies of it in this repository have drifted, and '
                    'the one a reader believes is the one that matters'
                    % (os.path.basename(path), quoted))


if __name__ == '__main__':
    unittest.main()

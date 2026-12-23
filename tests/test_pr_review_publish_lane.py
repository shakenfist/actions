#!/usr/bin/env python3

"""Tests for the lane that publishes a staged review.

tests/test_publish_pr_review.py covers what the script does with a
bundle. What is pinned here is everything around it: that the action
downloads the artifact the reviewer actually uploads, that a run which
staged nothing finishes green without hiding a download that failed,
and that the reusable workflow carries the four scopes and checks
nothing out.

The missing-artifact case is the one worth a functional test rather
than a text search. A run that staged no bundle is the common case, and
actions/download-artifact fails the step for a name it cannot find, so
the action asks the Actions API first and skips the download. The probe
is run here against a stub gh, because a jq expression that answered
"true" for an empty artifact list would turn every quiet run red and
reading the YAML would not show it.
"""

import json
import os
import re
import stat
import subprocess
import tempfile
import textwrap
import unittest

import yaml

from tests.helpers import REPO_ROOT


ACTION = os.path.join(REPO_ROOT, 'publish-pr-review', 'action.yml')
REVIEWER_ACTION = os.path.join(REPO_ROOT, 'review-pr-with-claude', 'action.yml')
WORKFLOW = os.path.join(REPO_ROOT, '.github', 'workflows', 'pr-review-publish.yml')

# The action a caller names, and the scopes the job it runs in must hold.
ACTION_REF = 'shakenfist/actions/publish-pr-review@main'
SCOPES = {
    'actions': 'read',
    'contents': 'read',
    'pull-requests': 'write',
    'issues': 'write',
}

RUN_ID = '4242'
REPOSITORY = 'shakenfist/example'

# Logs the call, then answers it by running the --jq filter the caller
# passed against a file of artifacts the test wrote. Running the real jq
# rather than imitating it is the point: the filter is what decides
# whether a quiet run goes red.
FAKE_GH = textwrap.dedent('''\
    #!/bin/bash
    echo "gh $*" >> "${FAKE_GH_LOG}"

    if [ -n "${FAKE_GH_FAIL:-}" ]; then
        echo 'gh: Not Found (HTTP 404)' >&2
        exit 1
    fi

    filter=''
    prev=''
    for arg in "$@"; do
        if [ "${prev}" = '--jq' ]; then
            filter="${arg}"
        fi
        prev="${arg}"
    done
    # name= is an exact, server-side filter, so the stub applies it
    # before the caller's --jq ever sees the list. A stub that ignored
    # it would let a probe which scans one page of artifacts pass a test
    # the real API fails.
    name=''
    for arg in "$@"; do
        case "${arg}" in
            *'?name='*|*'&name='*)
                name="${arg#*name=}"
                name="${name%%&*}"
                ;;
        esac
    done

    if [ -n "${name}" ]; then
        jq --arg name "${name}" \
            '{artifacts: [.artifacts[] | select(.name == $name)]}' \
            "${FAKE_GH_ARTIFACTS}" | jq -r "${filter}"
    else
        jq -r "${filter}" "${FAKE_GH_ARTIFACTS}"
    fi
    ''')


def artifact(name, expired=False):
    return {'name': name, 'expired': expired}


class LaneFile(unittest.TestCase):
    """Shared reading of the two files the lane is made of."""

    def setUp(self):
        with open(ACTION) as f:
            self.action = yaml.safe_load(f)
        with open(REVIEWER_ACTION) as f:
            self.reviewer = yaml.safe_load(f)
        with open(WORKFLOW) as f:
            self.workflow = yaml.safe_load(f)
        self.steps = {step['name']: step for step in self.action['runs']['steps']}
        self.job = self.workflow['jobs']['publish']

    def step_with(self, fragment):
        """The one action step whose uses: names fragment."""
        matches = [step for step in self.action['runs']['steps']
                   if fragment in (step.get('uses') or '')]
        self.assertEqual(len(matches), 1, 'expected exactly one %s step' % fragment)
        return matches[0]


class ActionTest(LaneFile):
    def test_the_downloaded_artifact_is_the_one_the_reviewer_uploads(self):
        # The producing and publishing halves are in different files and
        # the name is a literal in both, so nothing but this notices when
        # one of them is renamed.
        uploads = [step for step in self.reviewer['runs']['steps']
                   if 'upload-artifact' in (step.get('uses') or '')]
        self.assertEqual(len(uploads), 1)
        self.assertEqual(self.step_with('download-artifact')['with']['name'],
                         uploads[0]['with']['name'])

    def test_the_download_reads_the_producing_run_with_the_given_token(self):
        download = self.step_with('download-artifact')
        self.assertEqual(download['with']['run-id'], '${{ inputs.run-id }}')
        self.assertEqual(download['with']['github-token'], '${{ inputs.github-token }}')

    def test_a_download_failure_is_not_absorbed(self):
        # continue-on-error: true would be the short way to tolerate an
        # absent artifact, and it would also report a download that could
        # not be made as "nothing to publish". The gate is the probe's
        # answer instead, so only "no artifact" skips the download.
        download = self.step_with('download-artifact')
        self.assertNotIn('continue-on-error', download)
        self.assertIn("steps.staged.outputs.found == 'true'", download['if'])

    def test_the_publish_step_always_runs(self):
        # The script is what writes the job summary saying which path the
        # run took, including the quiet ones. A gated step would leave a
        # green run that said nothing, which is the bug the publisher
        # exists to stop repeating.
        publish = self.steps['Publish the staged review']
        self.assertNotIn('if', publish)

    def test_the_script_is_reached_through_the_action_path(self):
        publish = self.steps['Publish the staged review']
        self.assertIn('"${GITHUB_ACTION_PATH}/../tools/publish-pr-review.sh"', publish['run'])
        script = os.path.join(REPO_ROOT, 'tools', 'publish-pr-review.sh')
        self.assertTrue(os.access(script, os.X_OK))

    def test_the_script_is_given_what_it_reads(self):
        publish = self.steps['Publish the staged review']
        self.assertEqual(publish['env']['GITHUB_REPOSITORY'], '${{ github.repository }}')
        self.assertEqual(publish['env']['GH_TOKEN'], '${{ inputs.github-token }}')
        self.assertEqual(publish['env']['EVENT_HEAD_SHA'], '${{ inputs.event-head-sha }}')

    def test_the_bundle_directory_is_where_the_download_puts_it(self):
        # The script is handed a directory, and the download writes one.
        # A disagreement between them reads as "nothing was staged" on
        # every run, green and silent.
        publish = self.steps['Publish the staged review']
        self.assertEqual(publish['env']['BUNDLE_DIR'],
                         self.step_with('download-artifact')['with']['path'])
        self.assertIn('${{ runner.temp }}/', publish['env']['BUNDLE_DIR'])
        self.assertIn('"${BUNDLE_DIR}"', publish['run'])

    def test_no_step_carries_a_timeout(self):
        # Composite-action steps cannot, and the caller's step is where
        # the timeout goes (AGENTS.md).
        for step in self.action['runs']['steps']:
            with self.subTest(step=step.get('name')):
                self.assertNotIn('timeout-minutes', step)


class ProbeTest(LaneFile):
    """The probe that decides whether there is anything to download."""

    CONTEXT = {
        'github.repository': REPOSITORY,
        'inputs.run-id': RUN_ID,
        'inputs.github-token': 'x',
    }

    def run_probe(self, artifacts, fail=False):
        step = self.steps['Look for a staged review bundle']

        def substitute(match):
            name = match.group(1).strip()
            if name not in self.CONTEXT:
                raise AssertionError('the step uses ${{ %s }}, which the test does not provide' % name)
            return self.CONTEXT[name]

        with tempfile.TemporaryDirectory() as workdir:
            bindir = os.path.join(workdir, 'bin')
            os.mkdir(bindir)
            gh = os.path.join(bindir, 'gh')
            with open(gh, 'w') as f:
                f.write(FAKE_GH)
            os.chmod(gh, os.stat(gh).st_mode | stat.S_IXUSR)

            artifacts_path = os.path.join(workdir, 'artifacts.json')
            with open(artifacts_path, 'w') as f:
                json.dump({'artifacts': artifacts}, f)

            env = {name: re.sub(r'\$\{\{([^}]*)\}\}', substitute, str(value))
                   for name, value in step['env'].items()}
            env.update({
                'PATH': bindir + os.pathsep + os.environ['PATH'],
                'GITHUB_OUTPUT': os.path.join(workdir, 'output'),
                'FAKE_GH_LOG': os.path.join(workdir, 'log'),
                'FAKE_GH_ARTIFACTS': artifacts_path,
            })
            if fail:
                env['FAKE_GH_FAIL'] = '1'
            # The runner creates this file before the step, so a step
            # that fails before writing to it leaves it empty rather
            # than absent.
            open(env['GITHUB_OUTPUT'], 'w').close()

            script = os.path.join(workdir, 'step.sh')
            with open(script, 'w') as f:
                f.write(step['run'])
            # The flags the runner gives a `shell: bash` step, which are
            # what make a failed gh fail the step.
            run = subprocess.run(['bash', '--noprofile', '--norc', '-e', '-o', 'pipefail', script],
                                 env=env, capture_output=True, text=True)
            with open(env['GITHUB_OUTPUT']) as f:
                outputs = f.read()
            with open(env['FAKE_GH_LOG']) as f:
                log = f.read()
            return run, outputs, log

    def test_a_staged_bundle_is_found(self):
        run, outputs, log = self.run_probe([artifact('pr-review-bundle')])
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(outputs, 'found=true\n')
        self.assertIn('actions/runs/%s/artifacts' % RUN_ID, log)
        self.assertIn(REPOSITORY, log)

    def test_a_run_that_staged_nothing_is_not_found(self):
        # The common case: most runs stage no bundle, and the artifact is
        # then absent rather than empty.
        run, outputs, _ = self.run_probe([])
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(outputs, 'found=false\n')

    def test_another_artifact_is_not_the_bundle(self):
        run, outputs, _ = self.run_probe([artifact('build-logs'), artifact('coverage')])
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(outputs, 'found=false\n')

    def test_a_bundle_is_found_however_many_artifacts_the_run_uploaded(self):
        # The failure this guards against is a quiet one: a CI workflow
        # that uploads a log bundle per leg pushes the review past the
        # first page of artifacts, and a probe that reads one page then
        # reports 'nothing was staged' for a review already paid for.
        crowd = [artifact('bundle-leg-%02d' % n) for n in range(150)]
        run, outputs, _ = self.run_probe(crowd + [artifact('pr-review-bundle')])

        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(outputs, 'found=true\n')

    def test_the_probe_asks_the_server_to_filter_and_to_paginate(self):
        # Both halves of the guarantee above: the name is matched where
        # the list lives, and no page of it is left unread.
        run, _, log = self.run_probe([artifact('pr-review-bundle')])

        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn('name=pr-review-bundle', log)
        self.assertIn('--paginate', log)

    def test_an_expired_bundle_is_not_found(self):
        # Downloading one is a failure, not a quiet run, and the bundle
        # outlives its run by a fortnight and no longer.
        run, outputs, _ = self.run_probe([artifact('pr-review-bundle', expired=True)])
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(outputs, 'found=false\n')

    def test_a_probe_that_cannot_be_made_fails_the_step(self):
        # An unanswered query is not "nothing was staged". Treating it as
        # one would discard the review the lane exists to post.
        run, outputs, _ = self.run_probe([artifact('pr-review-bundle')], fail=True)
        self.assertNotEqual(run.returncode, 0)
        self.assertEqual(outputs, '')

    def test_the_answer_is_what_the_download_is_gated_on(self):
        _, outputs, _ = self.run_probe([artifact('pr-review-bundle')])
        name, value = outputs.strip().split('=')
        self.assertIn('steps.staged.outputs.%s == %r' % (name, value),
                      self.step_with('download-artifact')['if'])


class WorkflowTest(LaneFile):
    def test_the_permissions_are_exactly_the_scopes_the_lane_needs(self):
        # Naming any scope sets every unnamed one to none, so actions:
        # read is load bearing: without it the download cannot read the
        # producing run's artifacts.
        self.assertEqual(self.workflow['permissions'], SCOPES)

    def test_nothing_is_checked_out(self):
        # A checkout in a workflow called from another repository fetches
        # the caller, so the script has to travel with the action.
        for step in self.job['steps']:
            with self.subTest(step=step.get('name')):
                self.assertFalse((step.get('uses') or '').startswith('actions/checkout'))

    def test_the_job_runs_the_action_at_main(self):
        # Relative references resolve against the caller inside a
        # reusable workflow, so the pin is correct and deliberate
        # (AGENTS.md).
        self.assertEqual([step['uses'] for step in self.job['steps']], [ACTION_REF])

    def test_the_job_passes_every_input_the_action_requires(self):
        passed = self.job['steps'][0]['with']
        required = {name for name, spec in self.action['inputs'].items()
                    if spec.get('required')}
        self.assertTrue(required.issubset(passed), 'an input the action requires is not passed')
        for name in passed:
            with self.subTest(input=name):
                self.assertIn(name, self.action['inputs'])

    def test_the_workflow_inputs_reach_the_action(self):
        # YAML reads a bare `on:` as the boolean true, which is how the
        # trigger block is addressed here.
        passed = ''.join(str(value) for value in self.job['steps'][0]['with'].values())
        for name in self.workflow[True]['workflow_call']['inputs']:
            with self.subTest(input=name):
                self.assertIn('inputs.%s' % name, passed)

    def test_the_job_is_a_static_runner_with_a_timeout(self):
        self.assertEqual(self.job['runs-on'], ['self-hosted', 'static'])
        self.assertEqual(self.job['timeout-minutes'], 10)

    def test_one_publish_per_producing_run_and_none_is_cancelled(self):
        # Cancelling part way through could leave a review posted and
        # nothing saying it was.
        concurrency = self.workflow['concurrency']
        self.assertIn('${{ inputs.run_id }}', concurrency['group'])
        self.assertFalse(concurrency['cancel-in-progress'])


class BotAccountsTest(LaneFile):
    """Every half filters the bot's own posts, and each API spells it its own way.

    gh pr view reads GraphQL, whose author.login is bare; the reviews
    endpoint is REST, whose user.login carries a [bot] suffix. A filter
    that uses the wrong spelling matches nothing, and a dedup check
    matching nothing fails open -- a second review, or a second copy of
    an explanation, with nothing red to show for it.
    """

    @staticmethod
    def source(*parts):
        with open(os.path.join(REPO_ROOT, *parts)) as f:
            return f.read()

    def setUp(self):
        super().setUp()
        self.producer = self.source('review-pr-with-claude',
                                    'review-pr-with-claude.sh')
        self.publisher = self.source('tools', 'publish-pr-review.sh')

    def test_both_halves_name_both_accounts(self):
        for name, text in (('producer', self.producer),
                           ('publisher', self.publisher)):
            with self.subTest(half=name):
                self.assertIn('github-actions', text)
                self.assertIn('shakenfist-bot', text)

    def test_the_rest_spelling_is_used_where_rest_is_read(self):
        # The publisher's duplicate-review check reads the reviews
        # endpoint, and the producer's own already-reviewed gate reads
        # the same one.
        self.assertIn('github-actions[bot]', self.publisher)
        self.assertIn('github-actions[bot]', self.producer)

    def test_the_bare_spelling_is_used_where_graphql_is_read(self):
        # Both read comments through gh pr view, which answers with the
        # login the [bot] suffix is absent from.
        for name, text in (('producer', self.producer),
                           ('publisher', self.publisher)):
            with self.subTest(half=name):
                self.assertIn('.author.login == "github-actions"', text)


if __name__ == '__main__':
    unittest.main()

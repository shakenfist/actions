#!/usr/bin/env python3

"""Tests for the CI outage reporters.

Two lanes file a tracking issue when they break: canary.yml, because a
broken actions@main is the whole fleet's problem rather than the
merger's, and proxmox-substrate.yml's weekly run, which has no author to
email. Neither said anything when the lane recovered, so #247 stayed
open for three weeks while seven canaries passed.

The standing report is not the whole harm. An open report carrying the
label is also the dedupe key -- "one issue per outage, not one per
run" -- so the next genuine outage would have been filed as a comment
on a stale issue whose title already looked handled. Both halves have
to exist for either to work.

A fake gh on PATH records every call and plays the repository's issue
list, so these run the real scripts.

What the fake does not exercise: it ignores --json, --jq and --limit and
prints the numbers it was given, so the shape of the real query is
mocked rather than tested. A change from '.[].number' to '.[0].number'
would not fail here. That is the boundary this fake is for; the query is
covered by it being the same one the previous reporter used.
"""

import os
import stat
import subprocess
import tempfile
import unittest

import yaml

from tests.helpers import REPO_ROOT


TOOLS = os.path.join(REPO_ROOT, 'tools')
WORKFLOW_DIR = os.path.join(REPO_ROOT, '.github', 'workflows')

# Records each invocation, and answers "issue list" with the numbers in
# OPEN_ISSUES (one per line, empty for none). LIST_RC makes the list
# fail the way gh does when the label does not exist.
FAKE_GH = """#!/bin/bash
# One line per invocation: an issue body carries newlines, and a raw
# "$*" would split a single call across several recorded lines.
printf '%s\\n' "${*//$'\\n'/ }" >> "${CALLS}"
if [ "$1 $2" = "issue list" ]; then
    if [ "${LIST_RC:-0}" != "0" ]; then
        echo 'could not add label: not found' >&2
        exit "${LIST_RC}"
    fi
    printf '%s' "${OPEN_ISSUES}"
fi
exit 0
"""


class OutageReporterMixin:
    """The behaviour both lanes' reporters must share.

    A mixin rather than a TestCase, so these do not also run once
    against no lane at all.
    """

    SCRIPT = None
    LABEL = None
    TITLE = None

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        fake = os.path.join(self.tmp.name, 'gh')
        with open(fake, 'w') as f:
            f.write(FAKE_GH)
        os.chmod(fake, os.stat(fake).st_mode | stat.S_IEXEC)
        self.calls_file = os.path.join(self.tmp.name, 'calls')
        open(self.calls_file, 'w').close()

    def report(self, mode, open_issues=(), list_rc=0):
        env = dict(os.environ,
                   PATH=self.tmp.name + os.pathsep + os.environ['PATH'],
                   CALLS=self.calls_file,
                   OPEN_ISSUES=''.join('%s\n' % n for n in open_issues),
                   LIST_RC=str(list_rc),
                   GH_TOKEN='x',
                   GITHUB_REPOSITORY='shakenfist/actions',
                   RUN_URL='https://example.invalid/runs/1',
                   SHA='c2584fdd4e8321ca96c69c5bc3567ecf787ce097')
        result = subprocess.run([os.path.join(TOOLS, self.SCRIPT), mode],
                                env=env, capture_output=True, text=True, timeout=60)
        with open(self.calls_file) as f:
            calls = f.read().splitlines()
        return result, calls

    def subcommands(self, calls):
        return [' '.join(call.split()[:2]) for call in calls]

    # -- the failure half, which must keep behaving as it did ----------

    def test_a_first_failure_files_an_issue_with_the_lane_s_label(self):
        result, calls = self.report('failed')
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn('label create', self.subcommands(calls))
        created = [c for c in calls if c.startswith('issue create')]
        self.assertEqual(1, len(created), calls)
        self.assertIn('--title %s' % self.TITLE, created[0])
        self.assertIn('--label %s' % self.LABEL, created[0])
        self.assertNotIn('issue close', self.subcommands(calls))

    def test_a_second_failure_comments_rather_than_filing_again(self):
        result, calls = self.report('failed', open_issues=[247])
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertNotIn('issue create', self.subcommands(calls))
        commented = [c for c in calls if c.startswith('issue comment')]
        self.assertEqual(1, len(commented), calls)
        self.assertTrue(commented[0].startswith('issue comment 247'), commented[0])

    def test_the_label_is_created_with_its_description_before_the_issue(self):
        # gh issue create fails outright if the label does not exist, so
        # the report would be lost at exactly the moment it is wanted.
        _, calls = self.report('failed')
        created = [c for c in calls if c.startswith('label create')]
        self.assertEqual(1, len(created), calls)
        self.assertTrue(created[0].startswith('label create %s ' % self.LABEL), created[0])
        self.assertIn('--force', created[0])
        self.assertRegex(created[0], r'--description \S')
        self.assertLess(calls.index(created[0]),
                        [i for i, c in enumerate(calls) if c.startswith('issue ')][0],
                        'the label must exist before any issue call')

    def test_a_repeat_failure_comments_the_failure_report_not_a_stub(self):
        _, calls = self.report('failed', open_issues=[247])
        commented = [c for c in calls if c.startswith('issue comment')][0]
        self.assertIn('https://example.invalid/runs/1', commented)
        self.assertIn('c2584fdd4e8321ca96c69c5bc3567ecf787ce097', commented)

    def test_a_failure_with_several_open_reports_uses_the_first(self):
        # open_reports is read with sed rather than head: head exits
        # after one line, and under pipefail a gh still writing would
        # make the pipeline 141 and errexit abort the report.
        result, calls = self.report('failed', open_issues=[247, 311])
        self.assertEqual(0, result.returncode, result.stderr)
        commented = [c for c in calls if c.startswith('issue comment')]
        self.assertEqual(1, len(commented), calls)
        self.assertTrue(commented[0].startswith('issue comment 247'), commented[0])

    def test_a_broken_gh_does_not_pass_as_a_filed_report(self):
        result, _ = self.report('failed', list_rc=1)
        self.assertNotEqual(0, result.returncode,
                            'a gh failure was swallowed: %s' % result.stdout)

    def test_the_failure_body_names_the_run_and_the_commit(self):
        _, calls = self.report('failed')
        created = [c for c in calls if c.startswith('issue create')][0]
        self.assertIn('https://example.invalid/runs/1', created)
        self.assertIn('c2584fdd4e8321ca96c69c5bc3567ecf787ce097', created)

    # -- the retraction half, which is what #247 was missing -----------

    def test_a_recovery_comments_on_and_closes_the_open_report(self):
        result, calls = self.report('recovered', open_issues=[247])
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn('issue comment 247', ' | '.join(calls))
        closed = [c for c in calls if c.startswith('issue close')]
        self.assertEqual(['issue close 247 --repo shakenfist/actions'], closed)
        self.assertNotIn('issue create', self.subcommands(calls))

    def test_the_reason_is_on_the_issue_before_it_is_closed(self):
        # Closing first would leave a reader with no explanation if the
        # comment then failed, and a closed issue is the thing somebody
        # has to decide whether to reopen.
        _, calls = self.report('recovered', open_issues=[247])
        self.assertLess(calls.index([c for c in calls if c.startswith('issue comment')][0]),
                        calls.index([c for c in calls if c.startswith('issue close')][0]))

    def test_a_recovery_closes_every_open_report_not_just_the_first(self):
        _, calls = self.report('recovered', open_issues=[247, 311])
        closed = [c.split()[2] for c in calls if c.startswith('issue close')]
        self.assertEqual(['247', '311'], closed)

    def test_a_recovery_with_nothing_open_closes_nothing(self):
        result, calls = self.report('recovered')
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertNotIn('issue close', self.subcommands(calls))
        self.assertNotIn('issue comment', self.subcommands(calls))
        self.assertIn('No open %s issue to retract.' % self.LABEL, result.stdout)

    def test_a_broken_gh_is_not_mistaken_for_nothing_to_retract(self):
        # A label that does not exist yet is not an error: gh issue list
        # exits 0 with no output, which the test above covers. So a
        # non-zero status means the question could not be asked -- a bad
        # token, a rate limit -- and must fail the step. Treating it as
        # "no open reports" would leave a stale report standing with the
        # run green, which is the failure this script exists to stop.
        result, calls = self.report('recovered', list_rc=1)
        self.assertNotEqual(0, result.returncode,
                            'a gh failure was swallowed: %s' % result.stdout)
        self.assertNotIn('issue close', self.subcommands(calls))

    def test_the_retraction_says_why_a_stale_report_matters(self):
        _, calls = self.report('recovered', open_issues=[247])
        comment = [c for c in calls if c.startswith('issue comment')][0]
        self.assertIn('https://example.invalid/runs/1', comment)
        self.assertIn('dedupe key', comment)
        self.assertIn('reopen', comment)

    # -- the modes are the only two ------------------------------------

    def test_an_unknown_mode_is_refused_without_touching_any_issue(self):
        result, calls = self.report('maybe')
        self.assertEqual(2, result.returncode)
        self.assertEqual([], calls)
        self.assertIn('expected failed or recovered', result.stderr)


class CanaryOutageTest(OutageReporterMixin, unittest.TestCase):
    SCRIPT = 'report-canary-outage.sh'
    LABEL = 'canary'
    TITLE = 'Post-merge canary failing on main'

    def test_the_body_still_warns_that_the_fleet_resolves_main(self):
        _, calls = self.report('failed')
        created = [c for c in calls if c.startswith('issue create')][0]
        self.assertIn('actions@main is what every downstream project resolves', created)


class ProxmoxSubstrateOutageTest(OutageReporterMixin, unittest.TestCase):
    SCRIPT = 'report-proxmox-substrate-outage.sh'
    LABEL = 'proxmox-substrate'
    TITLE = 'Weekly proxmox-substrate.yml failing'

    def test_the_body_still_names_the_unpinned_shakenfist_clone(self):
        _, calls = self.report('failed')
        created = [c for c in calls if c.startswith('issue create')][0]
        self.assertIn('clones', created)
        self.assertIn('shakenfist checkout:', created)


class OutageWiringTest(unittest.TestCase):
    """Both lanes must call both directions, from their own checkout."""

    LANES = (('canary.yml', 'report-canary-outage.sh', 'smoke'),
             ('proxmox-substrate.yml', 'report-proxmox-substrate-outage.sh', 'substrate'))

    def jobs(self, workflow):
        with open(os.path.join(WORKFLOW_DIR, workflow)) as f:
            return yaml.safe_load(f)['jobs']

    def steps_running(self, job, script, mode):
        return [s for s in (job.get('steps') or [])
                if (s.get('run') or '').strip() == 'tools/%s %s' % (script, mode)]

    def test_each_lane_reports_a_failure_and_retracts_it_on_recovery(self):
        for workflow, script, lane in self.LANES:
            jobs = self.jobs(workflow)
            for mode, condition in (('failed', 'failure()'), ('recovered', 'success()')):
                with self.subTest(workflow=workflow, mode=mode):
                    matching = [(name, job) for name, job in jobs.items()
                                if self.steps_running(job, script, mode)]
                    self.assertEqual(1, len(matching),
                                     '%s has %d jobs running %s %s'
                                     % (workflow, len(matching), script, mode))
                    name, job = matching[0]
                    self.assertIn(condition, job['if'],
                                  '%s job %s must be gated on %s' % (workflow, name, condition))
                    self.assertEqual([lane], job['needs'])
                    self.assertEqual('write', (job.get('permissions') or {}).get('issues'))

    def test_each_reporter_step_supplies_the_variables_the_script_needs(self):
        # The scripts hard-fail on a missing variable with ${VAR:?}, so a
        # dropped env key would pass every other test here and fail only
        # on a real outage, which is the worst possible moment.
        for workflow, script, _ in self.LANES:
            for job in self.jobs(workflow).values():
                for mode in ('failed', 'recovered'):
                    for step in self.steps_running(job, script, mode):
                        with self.subTest(workflow=workflow, mode=mode):
                            self.assertEqual(sorted(step['env']), ['GH_TOKEN', 'RUN_URL', 'SHA'])

    def test_the_canary_reports_only_about_the_ref_it_tests(self):
        # canary.yml takes workflow_dispatch with no branch restriction,
        # so a branch run going green would retract a report about main
        # that is still true, and a red one would file a report titled
        # "failing on main" about a branch.
        jobs = self.jobs('canary.yml')
        for mode in ('failed', 'recovered'):
            with self.subTest(mode=mode):
                job = [j for j in jobs.values()
                       if self.steps_running(j, 'report-canary-outage.sh', mode)][0]
                self.assertIn("github.ref == 'refs/heads/main'", job['if'])

    def test_the_proxmox_lane_retracts_only_from_the_schedule_that_files(self):
        # A dispatch or pull request run may be testing a branch, so its
        # going green says nothing about the weekly lane.
        jobs = self.jobs('proxmox-substrate.yml')
        for mode in ('failed', 'recovered'):
            with self.subTest(mode=mode):
                job = [j for j in jobs.values()
                       if self.steps_running(j, 'report-proxmox-substrate-outage.sh', mode)][0]
                self.assertIn("github.event_name == 'schedule'", job['if'])


if __name__ == '__main__':
    unittest.main()

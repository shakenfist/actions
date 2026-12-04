#!/usr/bin/env python3

"""Tests for tools/ci_log_checks.sh's once-stable node_state carve-out.

The node resource health tests (issue 5089) drive a node into the 'error'
state on purpose, so "API query for node told node not ready" with
node_state "error" must not fail the run. The property the carve-out rests
on is the negative one, and it is the one worth pinning: any OTHER
node_state, an entry with no node_state at all, and every other once-stable
pattern must still fail. A carve-out that quietly widened to those would
turn a gate that exists to catch exactly this class of problem into a
no-op, and nothing in CI would say so.

The fixture lines are the real rendering, not an invention:
shakenfist_utilities.logs.JsonFormatter is installed on each daemon's
SysLogHandler, so what reaches /var/log/syslog is the same JSON object that
reaches Loki, with eventlog.add_event_multi's `extra` dict as a nested
object. See the field-contract note in tools/ci_log_checks_loki.sh.
"""

import os
import re
import shutil
import subprocess
import tempfile
import unittest

from tests.helpers import REPO_ROOT


SCRIPT = os.path.join(REPO_ROOT, 'tools', 'ci_log_checks.sh')
LOKI_SCRIPT = os.path.join(REPO_ROOT, 'tools', 'ci_log_checks_loki.sh')

# "Once stable" is defined by the script as from line 1,000 of the syslog
# onwards (`tail -n +1000`), so a fixture has to be padded past that before
# the interesting lines land in the window under test.
STABLE_FROM_LINE = 1000

# A line that trips nothing in any of the script's pattern lists.
FILLER = ('{"logger_name": "sf/api", "ts": "2026-12-04T00:00:00.000Z", '
          '"level": "INFO", "message": "Starting", "module": "main"}')


def not_ready_line(extra=None, level='INFO'):
    """One "told node not ready" event echo, as the daemons render it.

    The level is a parameter because this repository does not pin it --
    see test_error_level_line_is_still_exempt.
    """
    fields = ['"logger_name": "sf/external_api"',
              '"ts": "2026-12-04T00:00:00.000Z"',
              '"level": "%s"' % level,
              '"thread_name": "MainThread"',
              '"pid": 1234',
              '"module": "instance"',
              '"function": "post"',
              '"message": "API query for node told node not ready"',
              '"exception_class": null',
              '"stack_trace": null',
              '"event_type": "audit"']
    if extra is not None:
        fields.append('"extra": {%s}' % extra)
    fields.append('"program": "sf-api"')
    return '{%s}' % ', '.join(fields)


ERROR_STATE = '"node_state": "error", "degraded_daemons": ["sf-queues"]'
# The same extras without json.dumps' ': ' separator. The exclusion pattern
# allows for either spacing, and this is the fixture for the branch the
# daemons do not currently render -- a separators= argument, another
# formatter, or a re-serialising relay would all produce it.
ERROR_STATE_COMPACT = '"node_state":"error", "degraded_daemons": ["sf-queues"]'
MISSING_STATE = '"node_state": "missing", "degraded_daemons": ["sf-queues"]'
NO_STATE = '"degraded_daemons": ["sf-queues"]'


class LogChecksOnceStableTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)

    def run_script(self, stable_lines, unstable_lines=None, prev_lines=None):
        """Run the checks over a fixture syslog, returning the process.

        stable_lines land at or after line 1,000 so the once-stable checks
        see them; unstable_lines land before it. prev_lines, when given,
        become a syslog.1 fixture, which is what a node whose syslog has
        rotated looks like; when not, the rotated path is pointed at a file
        that does not exist, which is a node that has not rotated yet.
        test_rotated_syslog_is_searched_and_named covers the first.
        """
        unstable_lines = list(unstable_lines or [])
        padding = STABLE_FROM_LINE - 1 - len(unstable_lines)
        self.assertGreater(padding, 0, 'too many unstable lines for the fixture')
        body = unstable_lines + [FILLER] * padding + list(stable_lines)

        self.syslog = os.path.join(self.tmp, 'syslog')
        with open(self.syslog, 'w') as f:
            f.write('\n'.join(body) + '\n')

        self.syslog_prev = os.path.join(self.tmp, 'syslog.1')
        if prev_lines is not None:
            with open(self.syslog_prev, 'w') as f:
                f.write('\n'.join(prev_lines) + '\n')

        environment = dict(os.environ,
                           CI_LOG_CHECKS_SYSLOG=self.syslog,
                           CI_LOG_CHECKS_SYSLOG_PREV=self.syslog_prev)
        result = subprocess.run(['bash', SCRIPT, 'develop', 'smoke'],
                                capture_output=True, text=True, env=environment)

        # Prove the seam took effect before anything else is asserted. The
        # env overrides exist only for these tests, so nothing else would
        # notice them being renamed or dropped -- and a script that had
        # silently fallen back to the runner's real /var/log/syslog would
        # make every assertion below mean something different. The script
        # names each target it opens, so the check is cheap and specific.
        self.assertIn('LENGTH: %s is ' % self.syslog, result.stdout,
                      'the CI_LOG_CHECKS_SYSLOG override did not take '
                      'effect:\n%s' % result.stdout)
        if prev_lines is None:
            self.assertIn('MISSING: %s does not exist.' % self.syslog_prev,
                          result.stdout,
                          'the CI_LOG_CHECKS_SYSLOG_PREV override did not '
                          'take effect:\n%s' % result.stdout)
        else:
            self.assertIn('LENGTH: %s is ' % self.syslog_prev, result.stdout,
                          'the CI_LOG_CHECKS_SYSLOG_PREV override did not '
                          'take effect:\n%s' % result.stdout)
        return result

    def assert_clean(self, result):
        self.assertEqual(0, result.returncode,
                         'expected a pass, got:\n%s' % result.stdout)
        self.assertNotIn('FAILURE', result.stdout)

    def assert_once_stable_failure(self, result, times=1):
        self.assertEqual(1, result.returncode,
                         'expected a failure, got:\n%s' % result.stdout)
        self.assertIn('FAILURE: Forbidden once stable string found %d times.' % times,
                      result.stdout)

    def test_error_state_is_exempt(self):
        """The state the node resource health tests create does not fail."""
        self.assert_clean(self.run_script([not_ready_line(ERROR_STATE)]))

    def test_error_state_is_exempt_many_times(self):
        """Repeats are exempt too; the tests drive several placements."""
        self.assert_clean(self.run_script([not_ready_line(ERROR_STATE)] * 5))

    def test_error_state_is_exempt_without_the_separator_space(self):
        """Both renderings are exempt, which is what the ' ?' is for.

        Every other fixture here carries json.dumps' default ': ', so
        without this one a tightening of the pattern to require the space
        would pass the whole suite and fail only against a compact
        renderer, in a canary.
        """
        self.assert_clean(self.run_script([not_ready_line(ERROR_STATE_COMPACT)]))

    def test_other_state_still_fails(self):
        """A node that was merely 'missing' is still a finding."""
        self.assert_once_stable_failure(
            self.run_script([not_ready_line(MISSING_STATE)]))

    def test_absent_node_state_still_fails(self):
        """An extras block with no node_state key is not exempted."""
        self.assert_once_stable_failure(
            self.run_script([not_ready_line(NO_STATE)]))

    def test_no_extras_at_all_still_fails(self):
        """Fail closed: a line with no extras block is still counted.

        This is the case a renamed or dropped field degrades to, and it is
        why the carve-out is written as an exclusion of one exact value
        rather than a match on the message.
        """
        self.assert_once_stable_failure(self.run_script([not_ready_line()]))

    def test_mixed_states_counts_only_the_unexempted(self):
        """The exemption drops its own lines, not the whole pattern."""
        self.assert_once_stable_failure(
            self.run_script([not_ready_line(ERROR_STATE),
                             not_ready_line(MISSING_STATE),
                             not_ready_line(ERROR_STATE)]),
            times=1)

    def test_carve_out_does_not_leak_to_other_patterns(self):
        """node_state "error" does not exempt a different once-stable string.

        The filter is applied only when the pattern being checked is the
        not-ready message. A line carrying both must still fail, or the
        carve-out would be a general "error nodes log whatever they like"
        exemption.
        """
        line = ('{"logger_name": "sf/cluster", "level": "INFO", '
                '"message": "Cluster not yet stable", '
                '"extra": {%s}}' % ERROR_STATE)
        self.assert_once_stable_failure(self.run_script([line]))

    def test_error_state_before_stability_is_still_ignored(self):
        """Pre-stability lines were never checked, and still are not."""
        self.assert_clean(
            self.run_script([], unstable_lines=[not_ready_line(MISSING_STATE)]))

    def test_error_level_line_is_still_exempt(self):
        """No other once-stable pattern may re-flag the exempted line.

        The one that could is "ERROR sf", and the level of this event is
        not pinned from this repository -- eventlog.add_event_multi
        chooses it, in shakenfist. So rather than assert the level, render
        the exempted line at ERROR and assert the run is still clean: the
        property that matters is that the carve-out cannot be defeated by
        a sibling pattern, whatever level the emitting side picks.

        "ERROR sf" is a flat-text pattern and a JSON line never puts the
        level next to the logger name, so this holds today. If it is ever
        restructured to match parsed fields the way the Loki script's
        level_msg_query does, this test is what fails.
        """
        self.assert_clean(
            self.run_script([not_ready_line(ERROR_STATE, level='ERROR')]))

    def test_rotated_syslog_is_searched_and_named(self):
        """The syslog.1 path is read, and failures say which file matched.

        Every other test here points the rotated path at a file that does not
        exist, so without this one the only covered branch of the four
        rotated-file readers is the missing one.
        """
        result = self.run_script(
            [], prev_lines=[FILLER, 'Dumping thread traces', FILLER])
        self.assertEqual(1, result.returncode,
                         'expected a failure, got:\n%s' % result.stdout)
        self.assertIn('FAILURE: Forbidden string found in %s 1 times.'
                      % self.syslog_prev, result.stdout)

    def test_rotated_syslog_counts_reach_the_summary(self):
        """Both halves of the etcd and SIGTERM summaries are reported.

        The summary lines interpolate a per-file count each, and a
        mis-spelled variable there prints as empty rather than failing,
        so only an assertion on the rendered text catches it.
        """
        result = self.run_script(
            ['Building new etcd connection'],
            prev_lines=['Building new etcd connection'] * 2
            + ['Sent SIGTERM to 1234'])
        self.assert_clean(result)
        self.assertIn('etcd connections: 1 from syslog, 2 from syslog.1',
                      result.stdout)
        self.assertIn('This CI run created 3 etcd connections.', result.stdout)
        self.assertIn('sigterms: 0 from syslog, 1 from syslog.1', result.stdout)


class NotReadyCarveOutAgreementTest(unittest.TestCase):
    """The two scripts' copies of the carve-out must stay in step.

    The carve-out is two literals -- the message and the exempted state --
    and both are spelled twice.

    tools/ci_log_checks.sh greps syslog and tools/ci_log_checks_loki.sh
    queries Loki, and each carries its own NOT_READY_MSG literal because
    run_remote copies the scripts to a node one at a time, so there is
    nowhere to source a shared definition from. Only a comment holds them
    in step, and a divergence is silent in both directions: the syslog
    side would stop exempting the expected line (red CI on the case the
    carve-out exists for) while the Loki side carried on exempting a
    message the forbidden list no longer named.
    """

    PATTERN = re.compile(r'^NOT_READY_MSG="(.*)"$', re.MULTILINE)

    # The exempted state, as each side spells it: the quoted value inside
    # the syslog exclusion pattern, and the second argument to
    # msg_query_except_state at the Loki call site. The second is matched
    # through the ${NOT_READY_MSG} argument so neither the function
    # definition nor its header comment can satisfy it.
    SYSLOG_STATE = re.compile(r"""grep -v -E '"node_state": \?"([^"]+)"'""")
    LOKI_STATE = re.compile(
        r'msg_query_except_state "\$\{NOT_READY_MSG\}" "([^"]+)"')

    def extract(self, pattern, path, what):
        with open(path) as f:
            found = pattern.findall(f.read())
        self.assertEqual(1, len(found),
                         'expected exactly one %s in %s, got %s'
                         % (what, path, found))
        return found[0]

    def literal(self, path):
        return self.extract(self.PATTERN, path, 'NOT_READY_MSG')

    def test_the_two_scripts_agree_on_the_message(self):
        self.assertEqual(self.literal(SCRIPT), self.literal(LOKI_SCRIPT))

    def test_the_two_scripts_agree_on_the_exempted_state(self):
        """The state value is the other half, and it diverges just as quietly.

        One side exempting a state the other still counts means the two
        gates disagree about what CI tolerates, with nothing saying so --
        the same failure the message test exists to prevent.
        """
        self.assertEqual(
            self.extract(self.SYSLOG_STATE, SCRIPT, 'node_state exclusion'),
            self.extract(self.LOKI_STATE, LOKI_SCRIPT,
                         'msg_query_except_state call'))


if __name__ == '__main__':
    unittest.main()

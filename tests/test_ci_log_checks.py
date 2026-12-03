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
import shutil
import subprocess
import tempfile
import unittest

from tests.helpers import REPO_ROOT


SCRIPT = os.path.join(REPO_ROOT, 'tools', 'ci_log_checks.sh')

# "Once stable" is defined by the script as from line 1,000 of the syslog
# onwards (`tail -n +1000`), so a fixture has to be padded past that before
# the interesting lines land in the window under test.
STABLE_FROM_LINE = 1000

# A line that trips nothing in any of the script's pattern lists.
FILLER = ('{"logger_name": "sf/api", "ts": "2026-12-04T00:00:00.000Z", '
          '"level": "INFO", "message": "Starting", "module": "main"}')


def not_ready_line(extra=None):
    """One "told node not ready" event echo, as the daemons render it."""
    fields = ['"logger_name": "sf/external_api"',
              '"ts": "2026-12-04T00:00:00.000Z"',
              '"level": "INFO"',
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
MISSING_STATE = '"node_state": "missing", "degraded_daemons": ["sf-queues"]'
NO_STATE = '"degraded_daemons": ["sf-queues"]'


class LogChecksOnceStableTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)

    def run_script(self, stable_lines, unstable_lines=None):
        """Run the checks over a fixture syslog, returning the process.

        stable_lines land at or after line 1,000 so the once-stable checks
        see them; unstable_lines land before it.
        """
        unstable_lines = list(unstable_lines or [])
        padding = STABLE_FROM_LINE - 1 - len(unstable_lines)
        self.assertGreater(padding, 0, 'too many unstable lines for the fixture')
        body = unstable_lines + [FILLER] * padding + list(stable_lines)

        syslog = os.path.join(self.tmp, 'syslog')
        with open(syslog, 'w') as f:
            f.write('\n'.join(body) + '\n')

        environment = dict(os.environ,
                           SYSLOG=syslog,
                           # Deliberately absent: the script reports it
                           # missing and carries on, which is what a
                           # freshly rotated CI node looks like.
                           SYSLOG_PREV=os.path.join(self.tmp, 'syslog.1'))
        return subprocess.run(['bash', SCRIPT, 'develop', 'smoke'],
                              capture_output=True, text=True, env=environment)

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

    def test_message_is_not_error_level(self):
        """The exempted line must not be caught by "ERROR sf" instead.

        eventlog.add_event_multi logs the echo at INFO unless the caller
        asks otherwise, and this call site does not, so the level column
        cannot re-flag the line through the "ERROR sf" once-stable pattern
        and defeat the carve-out. If the emitting side ever promoted this
        event to error, this test is what notices.
        """
        result = self.run_script([not_ready_line(ERROR_STATE)])
        self.assert_clean(result)
        self.assertIn('"level": "INFO"', not_ready_line(ERROR_STATE))


if __name__ == '__main__':
    unittest.main()

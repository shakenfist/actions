#!/usr/bin/env python3

"""Tests for the LogQL tools/ci_log_checks_loki.sh builds.

This script only ever runs on a cluster primary against a live Loki, so
the thing that can be checked here is the query text it sends -- which is
also the thing most able to go wrong silently. Both halves of the
issue-5089 carve-out rest on a field name: Loki's `json` stage flattens
eventlog's nested `extra` object, so the label is `extra_node_state` and
not `node_state`. A filter on the latter matches nothing, the entry is
never exempted, and CI stays red on exactly the case the carve-out exists
for -- a failure that looks like a Shaken Fist bug rather than a wrong
guess in a shell script. Pinning the name here is what makes a rename or a
"tidy-up" fail a test instead of a canary.

The field name was established against the emitting side rather than
guessed: shakenfist_utilities.logs.JsonFormatter renders
eventlog.add_event_multi's extras as `"extra": {"node_state": ...}`, and
pushing that line into Loki 3.4.2 -- the release tools/ci-install-loki.sh
pins -- confirms `| json | extra_node_state != "error"` drops it while
`| json | node_state != "error"` drops nothing. That last step needs a
live Loki and so is not reproduced here; the script's header note records
it.

curl is stubbed rather than a Loki stood up: it records the LogQL and the
start timestamp of every query_range call, and answers each with an empty
result set unless the test asked for a steady-state marker or an earliest
log entry. That is enough to read back every query the script would issue
for a clean run, which window each one ran over, and which of the three
time-anchor branches it took.

The start timestamp is recorded because it is as load-bearing as the query
text and fails just as quietly: "not ready" is entirely expected during
cluster startup, so a once-stable check accidentally issued from the window
start rather than the steady-state anchor would turn the gate red on
ordinary startup churn, with a query text that still looked right.
"""

import os
import re
import shutil
import subprocess
import tempfile
import unittest

from tests.helpers import REPO_ROOT


SCRIPT = os.path.join(REPO_ROOT, 'tools', 'ci_log_checks_loki.sh')

NOT_READY_MSG = 'API query for node told node not ready'

# The steady-state marker's timestamp, as the stub reports it. Any value
# inside the query window would do; this one is a plausible mid-run ns
# timestamp, and what matters is that it is nowhere near the window start
# so the two anchors cannot be confused.
MARKER_TS_NS = 1796342400000000000

# What the fallback branch sees instead: the earliest SF log entry, from
# which the anchor is (earliest + STABLE_GRACE_SECONDS). Deliberately a
# different value from the marker, so a test cannot pass by reading the
# wrong one. STABLE_GRACE_SECONDS mirrors the script's own default.
EARLIEST_TS_NS = 1796342000000000000
STABLE_GRACE_SECONDS = 60

CURL = """#!/bin/bash
# Stub curl for ci_log_checks_loki.sh: answer the readiness probe, record
# each query_range call's LogQL and start timestamp to STUB_QUERY_LOG, and
# answer with no matches -- so no check can fail and a clean run's whole
# query list is readable.
#
# Two queries are answered with an entry instead, when the test asks for
# one: STUB_MARKER_NS is the timestamp the steady-state marker query
# reports, and STUB_EARLIEST_NS is what the bare {job="shakenfist"}
# fallback query reports. Leaving both unset is the no-logs-at-all branch.
for arg in "$@"; do
    case "${arg}" in
        */ready) exit 0 ;;
    esac
done

query=""
start=""
for arg in "$@"; do
    case "${arg}" in
        query=*) query="${arg#query=}" ;;
        start=*) start="${arg#start=}" ;;
    esac
done
printf '%s\\t%s\\n' "${query}" "${start}" >> "${STUB_QUERY_LOG}"

entry_ns=""
case "${query}" in
    *'daemon="cluster"'*'Running cluster maintenance'*)
        entry_ns="${STUB_MARKER_NS:-}" ;;
    '{job="shakenfist"}')
        entry_ns="${STUB_EARLIEST_NS:-}" ;;
esac

if [ -n "${entry_ns}" ]; then
    printf '%s' '{"status":"success","data":{"resultType":"streams","result":'
    printf '%s' '[{"stream":{"daemon":"cluster","host":"node1"},'
    printf '"values":[["%s","{}"]]}]}}' "${entry_ns}"
else
    printf '%s' '{"status":"success","data":{"resultType":"streams","result":[]}}'
fi
"""

MARKER_QUERY_FRAGMENT = 'Running cluster maintenance'
SIGTERM_FRAGMENT = 'Sent SIGTERM to '
ALWAYS_FORBIDDEN_FRAGMENT = 'Dumping thread traces'
ONCE_STABLE_FRAGMENT = 'Cluster not yet stable'


class LokiQueryHarness(unittest.TestCase):
    """Runs the script once under the stub and reads back the calls made."""

    # Which time-anchor branch the subclass wants. Both None is the
    # no-logs-at-all branch.
    MARKER_NS = None
    EARLIEST_NS = None

    def setUp(self):
        if shutil.which('jq') is None:
            # A skip would hide this whole file, and CI is where it
            # matters: this suite is the only thing that pins the LogQL
            # and the time anchors before a canary run, so a runner image
            # that lost jq would leave the gate unchecked and green. Under
            # CI that is a failure; on a developer host it stays a skip.
            # Same reasoning, and same shape, as
            # tests/test_export_repo_config.py.
            if os.environ.get('CI'):
                self.fail('jq is not installed, so the Loki queries were not checked')
            self.skipTest('ci_log_checks_loki.sh needs jq')

        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)

        stub = os.path.join(self.tmp, 'curl')
        with open(stub, 'w') as f:
            f.write(CURL)
        os.chmod(stub, 0o755)

        self.query_log = os.path.join(self.tmp, 'queries')
        open(self.query_log, 'w').close()

        environment = dict(os.environ,
                           PATH='%s:%s' % (self.tmp, os.environ['PATH']),
                           STUB_QUERY_LOG=self.query_log)
        if self.MARKER_NS is not None:
            environment['STUB_MARKER_NS'] = str(self.MARKER_NS)
        if self.EARLIEST_NS is not None:
            environment['STUB_EARLIEST_NS'] = str(self.EARLIEST_NS)

        self.result = subprocess.run(['bash', SCRIPT, 'develop', 'smoke'],
                                     capture_output=True, text=True,
                                     env=environment)
        self.calls = []
        with open(self.query_log) as f:
            for line in f.read().splitlines():
                if not line:
                    continue
                query, _, start = line.partition('\t')
                self.calls.append((query, start))
        self.queries = [query for query, _ in self.calls]

    def start_for(self, fragment):
        """The start timestamp of the one query containing fragment."""
        starts = [start for query, start in self.calls if fragment in query]
        self.assertEqual(1, len(starts),
                         'expected one query containing %r, got %d'
                         % (fragment, len(starts)))
        return starts[0]

    def window_start(self):
        """START_NS, read off a query that is not once-stable gated."""
        return self.start_for(SIGTERM_FRAGMENT)

    def not_ready_queries(self):
        return [q for q in self.queries if NOT_READY_MSG in q]

    def assert_once_stable_anchor(self, expected):
        """Every once-stable check ran from the anchor, and no other did."""
        self.assertEqual(expected, self.start_for(NOT_READY_MSG))
        self.assertEqual(expected, self.start_for(ONCE_STABLE_FRAGMENT))
        self.assertEqual(self.window_start(),
                         self.start_for(ALWAYS_FORBIDDEN_FRAGMENT))
        # The anchor cannot be derived from a query issued after it is
        # chosen, so the marker query itself runs over the full window.
        self.assertEqual(self.window_start(),
                         self.start_for(MARKER_QUERY_FRAGMENT))
        for query, start in self.calls:
            self.assertIn(start, (self.window_start(), expected),
                          'unexpected start %s for: %s' % (start, query))


class LokiLogChecksQueryTest(LokiQueryHarness):
    MARKER_NS = MARKER_TS_NS

    def test_clean_run_passes(self):
        """With no matches anywhere, the gate passes and queried Loki."""
        self.assertEqual(0, self.result.returncode,
                         'expected a pass, got:\n%s\n%s'
                         % (self.result.stdout, self.result.stderr))
        self.assertTrue(self.queries, 'no Loki queries were issued')

    def test_not_ready_is_checked_exactly_once(self):
        """One check, so the exemption cannot be bypassed by a sibling.

        The unfiltered entry was removed from FORBIDDEN_ONCE_STABLE_MSG and
        replaced by the filtered check. If both were present the gate would
        still fail on the exempted line and the carve-out would be inert.
        """
        self.assertEqual(1, len(self.not_ready_queries()),
                         'expected one not-ready check, got: %s'
                         % self.not_ready_queries())

    def test_not_ready_check_filters_on_extra_node_state(self):
        """The label is `extra_node_state`, flattened from `extra`.

        A bare `node_state` filter exempts nothing, because Loki's json
        stage never produces that label for an event echo.
        """
        query = self.not_ready_queries()[0]
        self.assertIn('| extra_node_state != "error"', query)
        self.assertNotRegex(query, r'(?<!extra_)\bnode_state\s*[!=]=')

    def test_not_ready_check_excludes_rather_than_matches(self):
        """`!=` is the fail-closed direction and must stay that way.

        An entry whose node_state field is absent compares as the empty
        string, so `!= "error"` keeps it and it is still counted. Flipping
        this to `=` would exempt every entry that is NOT an errored node --
        the precise opposite of the intent -- and would do so silently.
        """
        query = self.not_ready_queries()[0]
        self.assertNotRegex(query, r'extra_node_state\s*=\s*"')
        self.assertNotRegex(query, r'extra_node_state\s*=~')

    def test_not_ready_check_still_parses_and_matches_the_message(self):
        """The filter is added to the structured message query, not instead."""
        query = self.not_ready_queries()[0]
        self.assertIn('| json |', query)
        self.assertIn('message =~', query)
        # Ordered: json parse, then message match, then the state filter.
        self.assertLess(query.index('| json |'), query.index('message =~'))
        self.assertLess(query.index('message =~'),
                        query.index('extra_node_state'))

    def test_other_once_stable_checks_are_unfiltered(self):
        """Only the one message is exempted, not the whole once-stable set.

        A node_state filter leaking onto another pattern would widen this
        from "one expected audit line" to "errored nodes may log anything".
        """
        for query in self.queries:
            if NOT_READY_MSG in query:
                continue
            self.assertNotIn('extra_node_state', query,
                             'state filter leaked into: %s' % query)

    def test_nothing_raw_greps_the_not_ready_line(self):
        """Still parsed rather than `|=`-grepped, per the script's contract.

        JSON-escaped quotes make a raw line match brittle, which is why
        every check here goes through `| json`.
        """
        query = self.not_ready_queries()[0]
        self.assertNotIn('|= ', query)

    def test_not_ready_check_runs_from_the_steady_state_anchor(self):
        """The window matters as much as the query text.

        "not ready" is normal while a cluster is coming up, so this check
        has to start at the steady-state anchor and not at the start of
        the query window. Passing START_NS instead would leave every
        query-text assertion in this file passing while the gate went red
        on ordinary startup churn.
        """
        self.assertNotEqual(str(MARKER_TS_NS), self.window_start(),
                            'the two anchors must differ for this to mean '
                            'anything')
        self.assert_once_stable_anchor(str(MARKER_TS_NS))

    def test_marker_timestamp_is_reported(self):
        """The chosen anchor is printed, so a canary log can be read."""
        self.assertIn('Using steady-state marker', self.result.stdout)
        self.assertIn('%d ns as the once-stable anchor' % MARKER_TS_NS,
                      self.result.stdout)


class LokiAnchorFallbackTest(LokiQueryHarness):
    """Marker missing, logs present: anchor is earliest + grace."""

    EARLIEST_NS = EARLIEST_TS_NS

    def test_anchor_falls_back_to_earliest_plus_grace(self):
        expected = EARLIEST_TS_NS + STABLE_GRACE_SECONDS * 1000000000
        self.assertEqual(0, self.result.returncode,
                         'expected a pass, got:\n%s\n%s'
                         % (self.result.stdout, self.result.stderr))
        self.assertIn('steady-state marker not found', self.result.stdout)
        self.assert_once_stable_anchor(str(expected))


class LokiAnchorNoLogsTest(LokiQueryHarness):
    """Nothing in Loki at all: the once-stable checks span the window.

    This is the branch every other test in this file used to run under,
    and it is the one where the two anchors are indistinguishable -- which
    is why the marker cases above exist.
    """

    def test_anchor_is_the_window_start(self):
        self.assertEqual(0, self.result.returncode,
                         'expected a pass, got:\n%s\n%s'
                         % (self.result.stdout, self.result.stderr))
        self.assertIn('no SF logs found at all', self.result.stdout)
        self.assert_once_stable_anchor(self.window_start())


class NotReadySiblingPatternTest(unittest.TestCase):
    """No sibling once-stable check may re-flag the exempted entry.

    On the syslog side that is structural: "ERROR sf" is a flat-text
    pattern and a JSON line never puts the level next to the logger name.
    Here it is not. level_msg_query restructures the same pattern into
    parsed fields -- level == "ERROR" and message containing "sf" -- so
    the only thing keeping it off the exempted entry is that the message
    text happens to contain no "sf" substring. That is a contingent
    property of a string chosen in another repository, so pin it: a
    rewording that named an sf-* daemon would, for an event emitted at
    ERROR, hand the Loki gate back the line the carve-out just dropped.
    """

    PATTERN = re.compile(r'^NOT_READY_MSG="(.*)"$', re.MULTILINE)

    def test_the_exempted_message_cannot_match_the_error_level_check(self):
        # Read the literal out of the script rather than asserting against
        # this module's copy of it: the property belongs to the message the
        # gate actually exempts, and a test that checked its own constant
        # could not fail.
        with open(SCRIPT) as f:
            found = self.PATTERN.findall(f.read())
        self.assertEqual(1, len(found),
                         'expected one NOT_READY_MSG in the script, got %s'
                         % found)
        self.assertNotIn('sf', found[0].lower())


if __name__ == '__main__':
    unittest.main()

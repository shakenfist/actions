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

curl is stubbed rather than a Loki stood up: it records the LogQL of every
query_range call and answers each with an empty result set, which is
enough to read back every query the script would issue for a clean run.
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

CURL = """#!/bin/bash
# Stub curl for ci_log_checks_loki.sh: answer the readiness probe, record
# each query_range LogQL to STUB_QUERY_LOG, and return no matches.
for arg in "$@"; do
    case "${arg}" in
        */ready) exit 0 ;;
    esac
done
for arg in "$@"; do
    case "${arg}" in
        query=*) printf '%s\\n' "${arg#query=}" >> "${STUB_QUERY_LOG}" ;;
    esac
done
printf '%s' '{"status":"success","data":{"resultType":"streams","result":[]}}'
"""


class LokiLogChecksQueryTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if shutil.which('jq') is None:
            raise unittest.SkipTest('ci_log_checks_loki.sh needs jq')

    def setUp(self):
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
        self.result = subprocess.run(['bash', SCRIPT, 'develop', 'smoke'],
                                     capture_output=True, text=True,
                                     env=environment)
        with open(self.query_log) as f:
            self.queries = [line for line in f.read().splitlines() if line]

    def test_clean_run_passes(self):
        """With no matches anywhere, the gate passes and queried Loki."""
        self.assertEqual(0, self.result.returncode,
                         'expected a pass, got:\n%s\n%s'
                         % (self.result.stdout, self.result.stderr))
        self.assertTrue(self.queries, 'no Loki queries were issued')

    def not_ready_queries(self):
        return [q for q in self.queries if NOT_READY_MSG in q]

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


if __name__ == '__main__':
    unittest.main()

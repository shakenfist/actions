#!/usr/bin/env python3

"""The mermaid lane, and the two checkers that run beside the lint.

tests/test_mermaid_lint.py is about tools/mermaid-lint.sh: what it
selects, what it refuses, and what it reports. This module is about
the lane that runs it in this repository --
.github/workflows/mermaid-lint.yml -- and about
tools/ci-check-mermaid-lint-fail.sh, which is a different script with
a different job: proving that the checker still reports a diagram that
does not parse, and still reports it usefully
(shakenfist/actions#281).

They are separated because the subjects are separate, and because
tests/test_mermaid_lint.py reached the source-size ratchet's threshold
with these in it. The lane's own shape -- which step runs when, and
which step's failure is allowed to suppress another's report -- is not
a property of the checker at all, and reads better where nothing else
is stubbing docker for a different reason.

Run with: python3 -m unittest tests.test_mermaid_lane
"""

import os
import subprocess
import tempfile
import unittest

import yaml

from tests.helpers import REPO_ROOT


class FailPathCheckerTest(unittest.TestCase):
    """tools/ci-check-mermaid-lint-fail.sh, run where it can be.

    Most of what this checker asserts needs the real renderer, which
    the suite has no docker for. What it can be held to here is the
    half that is about the checker itself: the order its own guard runs
    in, the fencing of the echo, and its refusal of a non-zero status
    that is not a diagram failing to parse.
    """

    def test_the_fail_path_checker_guards_before_it_echoes(self):
        """Echoing is the act an injected workflow command is read by.

        The checker prints the container's output to the runner's log,
        and that output holds repository content: mmdc quotes the
        offending diagram source. A line reading "::error::" or
        "::stop-commands::" there would be acted on by the runner
        rather than shown, which is what the "      | " prefix
        mermaid-lint.sh writes makes unreachable -- and what this
        checker verifies. A verification that runs after the echo
        reports an injection the runner has already acted on, so the
        order is the property, plus the ::stop-commands:: fence that
        makes the echo safe even on the run where the check has just
        failed.
        """
        with open(os.path.join(REPO_ROOT,
                               'tools/ci-check-mermaid-lint-fail.sh')) as f:
            script = f.read()
        guard = script.index("grep -qE '^[[:space:]]*::'")
        echo = script.index('awk 1 "${output}"')
        self.assertLess(
            guard, echo,
            'the workflow-command check runs after the output is echoed, so '
            'it can only report an injection the runner has already acted on')
        fence = script.index('::stop-commands::${fence}')
        self.assertLess(fence, echo, 'the echo is not fenced')
        self.assertLess(echo, script.index('::${fence}::'),
                        'the fence is closed before the output is echoed')

    def test_the_fail_path_checker_closes_its_fence_on_a_bare_last_line(self):
        """A fence left open suppresses workflow commands job-wide.

        The captured output need not end in a newline: mmdc's last line
        may not, and GNU sed preserves a missing one, so what
        mermaid-lint.sh writes can end mid-line. Echoed with `cat`, the
        resume token is then concatenated onto that line, the runner
        never matches it, and ::stop-commands:: stays in force for the
        rest of the job -- the fencing property this script asserts in
        its own comment silently not holding, with nothing to say so.

        The stub prints exactly what the checker demands, minus the
        final newline, so every other assertion passes and the only
        thing under test is whether the resume token got a line of its
        own.
        """
        checker = os.path.join(REPO_ROOT, 'tools/ci-check-mermaid-lint-fail.sh')
        with tempfile.TemporaryDirectory() as stub_dir:
            stub = os.path.join(stub_dir, 'docker')
            with open(stub, 'w') as f:
                # No trailing newline on the caret line, which is the
                # whole point. exit 1 is what the checker demands of the
                # renderer, so the run is otherwise a passing one.
                f.write('#!/bin/sh\n'
                        "printf '%s\\n%s\\n%s' "
                        "'FAIL  tests/fixtures/mermaid/broken.md' "
                        "'      | Parse error on line 2:' "
                        "'      | ------^'\n"
                        'exit 1\n')
            os.chmod(stub, 0o755)
            env = dict(os.environ)
            env['PATH'] = stub_dir + os.pathsep + env['PATH']
            result = subprocess.run([checker], cwd=REPO_ROOT, env=env,
                                    capture_output=True, text=True)
        self.assertEqual(result.returncode, 0,
                         'the checker refused output it should have accepted, '
                         'so this case no longer isolates the fence\n%s\n%s'
                         % (result.stdout, result.stderr))
        self.assertRegex(
            result.stdout, r'(?m)^::mermaid-lint-\d+-\d+::$',
            'the ::stop-commands:: resume token does not start a line of its '
            'own, so output ending without a newline leaves the fence open '
            'and workflow commands suppressed for the rest of the job')

    def test_the_fail_path_checker_rejects_a_docker_failure(self):
        """A 125 is not a diagram that would not parse.

        tools/ci-check-mermaid-lint-fail.sh asserts exit 1 exactly,
        not merely non-zero, because docker exits 125 when it cannot
        pull or start the image -- the day the pinned digest goes away
        from ghcr.io is the day a checker that accepted any non-zero
        would report the renderer working. The stub docker makes that
        testable without a daemon: the script's status becomes the
        stub's, and the checker has to refuse it.
        """
        checker = os.path.join(REPO_ROOT, 'tools/ci-check-mermaid-lint-fail.sh')
        with tempfile.TemporaryDirectory() as stub_dir:
            stub = os.path.join(stub_dir, 'docker')
            with open(stub, 'w') as f:
                f.write('#!/bin/sh\nexit 125\n')
            os.chmod(stub, 0o755)
            env = dict(os.environ)
            env['PATH'] = stub_dir + os.pathsep + env['PATH']
            result = subprocess.run([checker], cwd=REPO_ROOT, env=env,
                                    capture_output=True, text=True)
        self.assertEqual(result.returncode, 1,
                         'the checker accepted a docker failure\n%s\n%s'
                         % (result.stdout, result.stderr))
        self.assertIn('expected exit 1 from the renderer, got 125',
                      result.stderr)
        # The whole message, not just its first clause. The explanation
        # of why a 125 is not a parse failure is the part a reader needs,
        # and it is passed as a second argument -- which a fail() using
        # "$1" silently drops, leaving the lane's most important message
        # truncated with nothing to notice it.
        self.assertIn('a 125 is docker failing to start the image, not a '
                      'diagram failing to parse', result.stderr)



class LaneStepOrderTest(unittest.TestCase):
    """What the lane reports when one of its steps is upstream's fault.

    mermaid-lint.yml runs three things in one job: the pin check, the
    render, and the FAIL-path checker. The pin check fails when the
    publisher moves the tag off the pinned digest, which is an event
    nobody here caused and which says nothing about the pull request
    being reviewed. Run first, its failure stopped the other two from
    running at all, so a pull request that genuinely broke a diagram
    got no report until somebody had fixed an unrelated pin.

    This pins the ordering and the independence rather than the
    rationale, because the rationale is a comment and the lane is what
    runs.
    """

    LANE = os.path.join(REPO_ROOT, '.github', 'workflows', 'mermaid-lint.yml')

    def steps(self):
        with open(self.LANE) as f:
            jobs = yaml.safe_load(f)['jobs']
        self.assertEqual(len(jobs), 1, 'mermaid-lint.yml grew a second job, '
                                       'so this no longer reads the lane')
        return list(jobs.values())[0]['steps']

    def index_of(self, steps, needle):
        found = [i for i, s in enumerate(steps) if needle in str(s.get('run'))]
        self.assertEqual(len(found), 1,
                         'expected exactly one step running %s' % needle)
        return found[0]

    def test_the_pin_check_cannot_suppress_the_diagram_report(self):
        pin = self.index_of(self.steps(), 'ci-check-mermaid-pin.sh')
        fail_path = self.index_of(self.steps(),
                                  'ci-check-mermaid-lint-fail.sh')
        steps = self.steps()
        lint = [i for i, s in enumerate(steps)
                if str(s.get('uses', '')).endswith('/mermaid-lint')]
        self.assertEqual(len(lint), 1, 'expected exactly one step calling '
                                       'the action out of this checkout')
        self.assertGreater(
            pin, lint[0],
            'the pin check runs before the render, so a tag the publisher '
            'moved stops a broken diagram being reported at all')
        self.assertGreater(
            pin, fail_path,
            'the pin check runs before the FAIL-path checker, so a tag the '
            'publisher moved stops the FAIL path being checked at all')

    def test_the_pin_check_runs_even_when_a_diagram_failed(self):
        """And the independence runs both ways.

        Last but conditionless, a refused diagram would suppress the
        pin verdict instead -- the same defect with the steps swapped.
        The two answer unrelated questions, and a reader wants both on
        the run where both are wrong.
        """
        steps = self.steps()
        pin = steps[self.index_of(steps, 'ci-check-mermaid-pin.sh')]
        self.assertEqual(
            str(pin.get('if')), 'always()',
            'the pin check is skipped when an earlier step failed, so a '
            'refused diagram hides a moved tag')


if __name__ == '__main__':
    unittest.main()

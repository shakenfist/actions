#!/usr/bin/env python3

"""Tests that workflows only name things which exist.

A workflow that dispatches a missing file, or invokes a script no longer
in the tree, fails at the moment somebody is relying on it and not
before. That is not hypothetical here: the shared template these bot
workflows came from used to dispatch a literal `functional-tests.yml`,
which this repository does not have; it now reads the dispatch target
from the RETEST_WORKFLOW repository variable, whose value lives in
the repository's settings; REPOSITORY_VARIABLES below mirrors it so
the check can still resolve the target. The whole reason
these workflows were deployed at all is that a missing
`pr-re-review.yml` let two pull requests merge with their review fixes
unreviewed. Nothing else in CI looks at these files beyond their YAML
syntax.
"""

import fnmatch
import json
import os
import re
import subprocess
import sys
import tempfile
import tomllib
import unittest

import yaml

from tests.helpers import REPO_ROOT


WORKFLOW_DIR = os.path.join(REPO_ROOT, '.github', 'workflows')

# Repository variables a dispatch target may be read from, with the
# value set in this repository's settings (see docs/ci.md). A test
# cannot read GitHub's settings, so this mirrors them: change both
# together.
REPOSITORY_VARIABLES = {
    'RETEST_WORKFLOW': 'ci.yml',
}


def workflows():
    for name in sorted(os.listdir(WORKFLOW_DIR)):
        if name.endswith('.yml') or name.endswith('.yaml'):
            path = os.path.join(WORKFLOW_DIR, name)
            with open(path) as f:
                yield name, f.read()


def job_needs(job):
    """The jobs a job depends on, as a list whichever form `needs:` takes.

    `needs: build` is as valid as `needs: [build]`, and `in` against the
    string form is a substring test, under which a job needing
    `trigger-re-review` would also count as needing `re-review`.
    """
    needs = job.get('needs') or []
    return [needs] if isinstance(needs, str) else needs


class DispatchTargetTest(unittest.TestCase):
    def test_every_dispatched_workflow_exists(self):
        # `gh workflow run X` on a name GitHub does not know fails at
        # run time with "could not find any workflows named X", which
        # the caller reports as a dispatch failure rather than a bug.
        #
        # pr-retest.yml dispatches "${RETEST_WORKFLOW}", set in the job
        # env from `vars.RETEST_WORKFLOW || '<default>'`. The variable
        # is resolved through REPOSITORY_VARIABLES rather than skipped,
        # so an unknown variable or a target this repository lacks
        # still fails here.
        found = False
        for name, text in workflows():
            for target in re.findall(r'gh workflow run\s+(\S+)', text):
                found = True
                with self.subTest(workflow=name, target=target):
                    resolved = self._resolve(name, text, target)
                    path = os.path.join(WORKFLOW_DIR, resolved)
                    self.assertTrue(
                        os.path.exists(path),
                        '%s dispatches %s (%s), which does not exist in '
                        '.github/workflows/' % (name, target, resolved))
                    with open(path) as f:
                        triggers = yaml.safe_load(f).get(True, {})
                    self.assertIn(
                        'workflow_dispatch', triggers,
                        '%s dispatches %s, which has no workflow_dispatch '
                        'trigger' % (name, resolved))
        self.assertTrue(found, 'no gh workflow run calls found to check')

    def _resolve(self, name, text, target):
        target = target.strip('"\'')
        m = re.fullmatch(r'\$\{?(\w+)\}?', target)
        if not m:
            self.assertNotIn('$', target, '%s dispatches %s, which this test cannot resolve' % (name, target))
            return target
        env = m.group(1)
        source = re.search(r'^\s*%s:\s*\$\{\{\s*vars\.(\w+)\b' % env, text, re.MULTILINE)
        self.assertIsNotNone(
            source, '%s dispatches ${%s}, which is not set from a repository variable' % (name, env))
        variable = source.group(1)
        self.assertIn(
            variable, REPOSITORY_VARIABLES,
            '%s dispatches from repository variable %s, which REPOSITORY_VARIABLES does not '
            'record' % (name, variable))
        return REPOSITORY_VARIABLES[variable]


class LocalReusableWorkflowTest(unittest.TestCase):
    def test_every_relative_uses_target_exists(self):
        # Relative `uses:` is how ci.yml reviews its own reviewer and
        # how canary.yml calls the smoke lane. A typo here is a workflow
        # that never starts.
        found = False
        for name, text in workflows():
            for target in re.findall(r'uses:\s+(\./\S+)', text):
                found = True
                with self.subTest(workflow=name, target=target):
                    self.assertTrue(
                        os.path.exists(os.path.join(REPO_ROOT, target)),
                        '%s uses %s, which does not exist' % (name, target))
        self.assertTrue(found, 'no relative uses: targets found to check')


class TriggerPhraseTest(unittest.TestCase):
    """The phrase a workflow matches must be the one it then acts on.

    Each bot workflow names its phrase twice: once in the job's
    `contains()` condition and once as pr-bot-trigger's `trigger-phrase`
    input. A mismatch is a silent no-op -- the workflow starts, the
    action reports triggered=false, the downstream job is skipped on an
    empty authorized output, and nothing is posted or reacted to, so the
    requester sees no response and no error.
    """

    def bot_workflows(self):
        found = {}
        for name, text in workflows():
            phrase = re.search(
                r"trigger-phrase:\s*'([^']+)'", text)
            if phrase:
                found[name] = (phrase.group(1), text)
        self.assertTrue(found, 'no workflows use pr-bot-trigger')
        return found

    def test_the_matched_phrase_is_the_phrase_passed_to_the_action(self):
        for name, (phrase, text) in self.bot_workflows().items():
            with self.subTest(workflow=name):
                self.assertIn(
                    "contains(github.event.comment.body, "
                    "'@shakenfist-bot %s')" % phrase, text,
                    '%s passes trigger-phrase %r to pr-bot-trigger but '
                    'does not gate on that same phrase, so it fires and '
                    'then does nothing' % (name, phrase))

    def test_no_phrase_is_a_prefix_of_another(self):
        # contains() is a substring match, so a phrase that is a prefix
        # of another would fire every lane it prefixes from a single
        # comment, each of them booking a runner.
        phrases = [p for p, _ in self.bot_workflows().values()]
        for phrase in phrases:
            for other in phrases:
                if phrase is other:
                    continue
                with self.subTest(phrase=phrase, other=other):
                    self.assertNotIn(phrase, other)

    def test_the_documented_phrases_match_the_workflows(self):
        # AGENTS.md points readers at the docs/ci.md table as the list of
        # phrases not to write in a comment. A phrase missing from it is
        # a trap that reads as safe.
        with open(os.path.join(REPO_ROOT, 'docs', 'ci.md')) as f:
            docs = f.read()
        for phrase in [p for p, _ in self.bot_workflows().values()]:
            with self.subTest(phrase=phrase):
                self.assertIn(
                    '@shakenfist-bot %s' % phrase, docs,
                    '@shakenfist-bot %s fires a workflow but is not in '
                    'docs/ci.md, which AGENTS.md cites as the list of '
                    'phrases to avoid writing in a comment' % phrase)


class ForkGuardTest(unittest.TestCase):
    """Bot commands must not act on a fork pull request's head branch.

    pr-bot-trigger's pr-ref output is .head.ref, the branch name in the
    *head* repository. Callers hand it to actions/checkout and to
    `git push origin HEAD:refs/heads/<ref>` against this repository. A
    fork pull request opened from the fork's default branch makes that
    name `main`, so the checkout succeeds against this repository's main
    and the push lands bot commits on the branch the whole fleet pins.

    The guard lives in the action so it cannot be dropped by a caller,
    and so the fix reaches every repository consuming it at @main.
    """

    ACTION = os.path.join(REPO_ROOT, 'pr-bot-trigger', 'action.yml')

    def setUp(self):
        with open(self.ACTION) as f:
            self.text = f.read()
        self.parsed = yaml.safe_load(self.text)

    def steps_by_id(self):
        return {s.get('id'): s for s in self.parsed['runs']['steps']}

    def test_the_action_compares_the_head_repository(self):
        self.assertIn('.head.repo.full_name', self.text)

    def test_authorized_requires_both_permission_and_same_repo(self):
        # Callers gate on `confirmed`, which folds `authorized` in, or on
        # `authorized` itself, so the fork check has to be folded into it
        # -- otherwise every caller needs its own edit and the guard is
        # lost the moment one is forgotten.
        value = self.parsed['outputs']['authorized']['value']
        gate_id = re.search(r'steps\.(\w+)\.outputs\.authorized', value)
        self.assertIsNotNone(gate_id, 'authorized output is not a step output')
        gate = self.steps_by_id()[gate_id.group(1)]
        self.assertIn('PERMITTED', gate['run'])
        self.assertIn('SAME_REPO', gate['run'])

    def test_the_gate_only_authorizes_permitted_and_same_repo(self):
        """Run the shipped gate script over the whole truth table."""
        gate = self.steps_by_id()['gate']
        expected = {
            ('true', 'true'): 'true',
            ('true', 'false'): 'false',
            ('false', 'true'): 'false',
            ('false', 'false'): 'false',
            # An empty value is what a skipped step yields.
            ('', ''): 'false',
            ('true', ''): 'false',
        }
        for (permitted, same_repo), want in expected.items():
            with self.subTest(permitted=permitted, same_repo=same_repo):
                with tempfile.TemporaryDirectory() as tmp:
                    output = os.path.join(tmp, 'gh-output')
                    open(output, 'w').close()
                    env = dict(os.environ,
                               PERMITTED=permitted, SAME_REPO=same_repo,
                               GITHUB_OUTPUT=output)
                    result = subprocess.run(
                        ['bash', '-c', gate['run']], env=env, check=False,
                        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                        text=True)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    with open(output) as f:
                        written = f.read()
                self.assertIn(
                    'authorized=%s' % want, written,
                    'PERMITTED=%r SAME_REPO=%r should authorize %s'
                    % (permitted, same_repo, want))

    def test_a_fork_gets_its_own_message_not_a_permissions_one(self):
        # Telling a maintainer they lack write access when the real
        # reason is that the pull request is from a fork sends them to
        # the wrong place entirely.
        names = [s.get('name', '') for s in self.parsed['runs']['steps']]
        self.assertIn('Post fork-not-supported message', names)


class ConfirmedOutputTest(unittest.TestCase):
    """pr-bot-trigger vouches for its own outputs.

    Bot workflows used to re-read triggered, authorized and same-repo
    and fail when one was neither 'true' nor 'false', each in its own
    copy (shakenfist/actions#126). The action now does that check itself
    in its confirm step and exports the verdict as `confirmed`. The check
    is only worth having if it reads what callers receive, so the step's
    inputs must be the exact expressions the outputs block exports.
    """

    ACTION = os.path.join(REPO_ROOT, 'pr-bot-trigger', 'action.yml')

    # The confirm step's environment variable for each output it vouches
    # for.
    CHECKED = {
        'triggered': 'TRIGGERED',
        'authorized': 'AUTHORIZED',
        'same-repo': 'SAME_REPO',
        'pr-ref': 'PR_REF',
    }

    def setUp(self):
        with open(self.ACTION) as f:
            self.parsed = yaml.safe_load(f)
        self.confirm = {s.get('id'): s for s in self.parsed['runs']['steps']}['confirm']

    def test_confirm_reads_what_the_outputs_export(self):
        outputs = self.parsed['outputs']
        for output, variable in self.CHECKED.items():
            with self.subTest(output=output):
                self.assertEqual(
                    self.confirm['env'][variable].strip(), outputs[output]['value'].strip(),
                    'the confirm step reads %s from something other than what the %r output '
                    'exports, so it can pass while callers receive nothing' % (variable, output))

    def test_confirmed_is_the_confirm_steps_verdict(self):
        self.assertEqual(
            self.parsed['outputs']['confirmed']['value'].strip(),
            '${{ steps.confirm.outputs.confirmed }}')

    def run_confirm(self, triggered, authorized, same_repo, pr_ref):
        with tempfile.TemporaryDirectory() as tmp:
            output = os.path.join(tmp, 'gh-output')
            open(output, 'w').close()
            env = dict(os.environ, TRIGGERED=triggered, AUTHORIZED=authorized,
                       SAME_REPO=same_repo, PR_REF=pr_ref, GITHUB_OUTPUT=output)
            result = subprocess.run(
                ['bash', '-c', self.confirm['run']], env=env, check=False,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            with open(output) as f:
                return result.returncode, f.read()

    def test_the_verdict_over_the_truth_table(self):
        """Run the shipped confirm script; None means the step must fail."""
        expected = {
            # Not triggered: nothing else was computed, and that is fine.
            ('false', '', '', ''): 'false',
            # Refused, for permission or for a fork.
            ('true', 'false', 'true', ''): 'false',
            ('true', 'false', 'false', ''): 'false',
            ('true', 'true', 'true', 'feature'): 'true',
            # An empty value is what a renamed or dropped output yields.
            ('', '', '', ''): None,
            ('true', '', '', ''): None,
            ('true', 'true', '', 'feature'): None,
            ('true', 'true', 'false', 'feature'): None,
            ('true', 'true', 'true', ''): None,
            ('TRUE', 'true', 'true', 'feature'): None,
        }
        for inputs, want in expected.items():
            with self.subTest(inputs=inputs):
                returncode, written = self.run_confirm(*inputs)
                if want is None:
                    self.assertNotEqual(returncode, 0, 'should have failed')
                    self.assertNotIn('confirmed=true', written)
                else:
                    self.assertEqual(returncode, 0)
                    self.assertEqual(written, 'confirmed=%s\n' % want)

    def test_a_failed_confirmation_is_reported_on_the_pull_request(self):
        steps = self.parsed['runs']['steps']
        tell = [s for s in steps if "steps.confirm.outcome == 'failure'" in str(s.get('if', ''))]
        self.assertEqual(len(tell), 1)
        self.assertIn('gh pr comment', tell[0]['run'])
        self.assertIs(steps[steps.index(self.confirm) + 1], tell[0],
                      'the report must come straight after the confirm step')
        # When triggered cannot be determined there may be no request to
        # answer, and a caller that does not filter on the phrase would
        # get the notice on every comment.
        self.assertIn("steps.check_trigger.outputs.triggered == 'true'", tell[0]['if'],
                      'the report must only fire for a comment that was a request')

    def test_nothing_says_starting_before_the_verdict(self):
        """A requester must not be told a request is starting and then that it is not."""
        steps = self.parsed['runs']['steps']
        starting = [s for s in steps if 'inputs.starting-message' in str(s.get('env', {}))]
        self.assertEqual(len(starting), 1, 'cannot find the step posting the starting message')
        self.assertGreater(steps.index(starting[0]), steps.index(self.confirm),
                           'the starting message is posted before the confirm step')
        self.assertIn("steps.confirm.outputs.confirmed == 'true'", starting[0]['if'],
                      'the starting message must wait for the verdict')


class RefusedBranchNameTest(unittest.TestCase):
    """A refused branch name is reported on the pull request.

    The branch-name check runs after the reaction, and failing it skips
    the confirm step and that step's report, so a refusal used to look
    to the requester like a request acknowledged and then ignored
    (shakenfist/actions#146).
    """

    ACTION = os.path.join(REPO_ROOT, 'pr-bot-trigger', 'action.yml')

    def setUp(self):
        with open(self.ACTION) as f:
            self.parsed = yaml.safe_load(f)
        self.steps = self.parsed['runs']['steps']
        self.details = {s.get('id'): s for s in self.steps}['pr_details']

    def run_details(self, head_ref, gh_status=0):
        """Run the shipped step against a stub gh that reports head_ref."""
        # The runner expands expressions before bash sees the script, and
        # bash rejects them unexpanded.
        script = re.sub(r'\$\{\{[^}]*\}\}', 'x', self.details['run'])
        with tempfile.TemporaryDirectory() as tmp:
            gh = os.path.join(tmp, 'gh')
            with open(gh, 'w') as f:
                f.write('#!/bin/sh\nprintf \'%%s\\n\' "${HEAD_REF}"\nexit %d\n' % gh_status)
            os.chmod(gh, 0o755)
            output = os.path.join(tmp, 'gh-output')
            open(output, 'w').close()
            env = dict(os.environ, HEAD_REF=head_ref, GITHUB_OUTPUT=output,
                       PATH='%s:%s' % (tmp, os.environ['PATH']))
            # `shell: bash` runs with -eo pipefail, which is what stops
            # the step at a failed gh call.
            result = subprocess.run(
                ['bash', '-eo', 'pipefail', '-c', script], env=env, check=False,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            with open(output) as f:
                return result.returncode, f.read()

    def test_refusals_are_recorded_and_acceptances_are_not(self):
        cases = {
            'feature/thing-1.2_x': 'pr_ref=feature/thing-1.2_x\n',
            'has space': 'rejected=true\n',
            'semi;colon': 'rejected=true\n',
            '-leading-hyphen': 'rejected=true\n',
        }
        for head_ref, want in cases.items():
            with self.subTest(head_ref=head_ref):
                returncode, written = self.run_details(head_ref)
                self.assertEqual(returncode != 0, 'rejected' in want)
                self.assertEqual(written, want)

    def test_an_api_failure_is_not_a_refusal(self):
        # An API error has its own message in the log and must not tell
        # the requester their branch name is at fault.
        returncode, written = self.run_details('feature', gh_status=1)
        self.assertNotEqual(returncode, 0)
        self.assertEqual(written, '')

    def test_a_refusal_is_reported_on_the_pull_request(self):
        tell = [s for s in self.steps if 'steps.pr_details.outputs.rejected' in str(s.get('if', ''))]
        self.assertEqual(len(tell), 1)
        self.assertIn('failure()', tell[0]['if'],
                      'the report follows a failed step, so it needs failure() to run at all')
        self.assertIn('gh pr comment', tell[0]['run'])
        self.assertIs(self.steps[self.steps.index(self.details) + 1], tell[0],
                      'the report must come straight after the branch-name check')

    def test_the_report_does_not_repeat_the_refused_name(self):
        tell = [s for s in self.steps if 'steps.pr_details.outputs.rejected' in str(s.get('if', ''))][0]
        self.assertNotIn('pr_ref', str(tell))
        self.assertNotIn('PR_REF', str(tell))


# Answers `gh api PATH [--jq EXPR]` from FAKE_GH_RESPONSES, a JSON map of
# path to {"status": ..., "body": ...}, the way gh does: a 200 has the jq
# expression applied, an HTTP error writes its body to *stdout* and exits
# 1 (measured against the real API), and a status of null is a request
# that got no answer at all. Only the jq the shipped steps use is
# understood -- a path, optionally `// empty` -- and anything else, or a
# path nobody provided, exits 99, so a step that changes what it asks
# fails its test rather than reading an answer meant for another call.
FAKE_GH = """\
import json, os, re, sys

args = sys.argv[1:]
with open(os.environ['FAKE_GH_RESPONSES']) as f:
    responses = json.load(f)
if args[:1] != ['api'] or len(args) < 2 or args[1] not in responses:
    sys.stderr.write('fake gh: nothing to answer %r with\\n' % args)
    sys.exit(99)
response = responses[args[1]]
if response['status'] is None:
    sys.stderr.write('error connecting to api.github.com\\n')
    sys.exit(1)
if response['status'] != 200:
    sys.stdout.write(json.dumps(response['body']))
    sys.stderr.write('gh: %s (HTTP %d)\\n' % (response['body']['message'], response['status']))
    sys.exit(1)
value = response['body']
if '--jq' in args:
    expression = args[args.index('--jq') + 1]
    match = re.fullmatch(r'((?:\\.[A-Za-z_]\\w*)+)( // empty)?', expression)
    if not match:
        sys.stderr.write('fake gh: cannot evaluate --jq %r\\n' % expression)
        sys.exit(99)
    for key in match.group(1).split('.')[1:]:
        value = value.get(key) if isinstance(value, dict) else None
    # Not `in (None, False)`: 0 == False, and jq's // empty keeps a 0.
    if match.group(2) and (value is None or value is False):
        sys.exit(0)
print(value if isinstance(value, str) else json.dumps(value))
"""

# What the runner substitutes for the expressions in the steps run below.
STEP_CONTEXT = {
    'github.repository': 'shakenfist/actions',
    'github.event.issue.number': '42',
    'github.event.comment.user.login': 'alice',
    'github.token': 'x',
}


def run_shipped_step(step, responses):
    """Run a shipped composite step's script against FAKE_GH.

    Returns the exit status and what the step wrote to GITHUB_OUTPUT.
    The runner expands expressions before bash sees the script, so they
    are substituted from STEP_CONTEXT here; an expression the context
    does not hold fails the test rather than being guessed at, because
    a comparison against `github.repository` is the thing under test.
    The step's environment is its own `env:` block expanded the same
    way, not one the test supplies, so a step that renames or rewires a
    variable is run with what the runner would hand it.
    """
    def substitute(match):
        name = match.group(1).strip()
        if name not in STEP_CONTEXT:
            raise AssertionError('the step uses ${{ %s }}, which STEP_CONTEXT does not provide' % name)
        return STEP_CONTEXT[name]

    def expand(text):
        return re.sub(r'\$\{\{([^}]*)\}\}', substitute, str(text))

    script = expand(step['run'])
    step_env = {name: expand(value) for name, value in (step.get('env') or {}).items()}
    with tempfile.TemporaryDirectory() as tmp:
        gh = os.path.join(tmp, 'gh')
        with open(gh, 'w') as f:
            f.write('#!%s\n%s' % (sys.executable, FAKE_GH))
        os.chmod(gh, 0o755)
        answers = os.path.join(tmp, 'responses.json')
        with open(answers, 'w') as f:
            json.dump(responses, f)
        output = os.path.join(tmp, 'gh-output')
        open(output, 'w').close()
        # Nothing of the job running the tests reaches the step: a
        # step appending to GITHUB_ENV would otherwise change that job.
        run_env = {k: v for k, v in os.environ.items() if not k.startswith('GITHUB_')}
        run_env.update(GITHUB_OUTPUT=output, FAKE_GH_RESPONSES=answers, PATH='%s:%s' % (tmp, os.environ['PATH']))
        run_env.update(step_env)
        # The command line `shell: bash` runs a composite step with.
        result = subprocess.run(
            ['bash', '--noprofile', '--norc', '-eo', 'pipefail', '-c', script], env=run_env, check=False,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        with open(output) as f:
            return result.returncode, f.read()


def pr_bot_trigger_step(step_id):
    with open(os.path.join(REPO_ROOT, 'pr-bot-trigger', 'action.yml')) as f:
        steps = yaml.safe_load(f)['runs']['steps']
    return {s.get('id'): s for s in steps}[step_id]


class OriginCheckTest(unittest.TestCase):
    """Run pr-bot-trigger's fork check for real.

    ForkGuardTest pins that the comparison exists and that `authorized`
    folds it in; this pins that it gives the right answer. A check that
    calls any head repository this one would defeat the fork guard for
    every bot workflow in the fleet, and still pass a text search.
    """

    PULL = 'repos/shakenfist/actions/pulls/42'

    def setUp(self):
        self.step = pr_bot_trigger_step('check_origin')

    def run_origin(self, status, body):
        return run_shipped_step(self.step, {self.PULL: {'status': status, 'body': body}})

    def test_only_a_head_in_this_repository_is_same_repo(self):
        cases = {
            'shakenfist/actions': 'head_repo=shakenfist/actions\nsame_repo=true\n',
            'someone/actions': 'head_repo=someone/actions\nsame_repo=false\n',
            # A match on part of the name is not a match.
            'someone/shakenfist-actions': 'head_repo=someone/shakenfist-actions\nsame_repo=false\n',
            # .head.repo is null once the fork is deleted.
            None: 'head_repo=\nsame_repo=false\n',
        }
        for head_repo, want in cases.items():
            with self.subTest(head_repo=head_repo):
                repo = {'full_name': head_repo} if head_repo else None
                returncode, written = self.run_origin(200, {'head': {'ref': 'main', 'repo': repo}})
                self.assertEqual(returncode, 0)
                self.assertEqual(written, want)

    def test_an_api_failure_fails_the_step(self):
        # Neither answer is safe to guess, so the step must stop and
        # write nothing a later step could read as a verdict.
        for status in (404, None):
            with self.subTest(status=status):
                returncode, written = self.run_origin(status, {'message': 'Not Found'})
                self.assertNotEqual(returncode, 0)
                self.assertEqual(written, '')


class PermissionCheckTest(unittest.TestCase):
    """Run pr-bot-trigger's commenter permission check for real.

    The action means "write access or more" (its `authorized` output and
    its refusal message both say so). It reads `.permission`, which
    GitHub documents as the legacy base role: admin, write, read or none,
    with maintain reported as write and triage as read; role_name carries
    the real role. So maintain is authorized by way of that mapping and
    triage is refused, which is the intent -- and a step that switched to
    role_name would quietly start refusing maintainers, which ROLES below
    catches. Measured on shakenfist/actions on 2026-10-17: an admin is
    reported as admin, and a non-collaborator on a public repository as
    read rather than none. Nobody there holds maintain or triage, so
    their mapping is GitHub's documentation rather than a measurement.
    """

    PERMISSION = 'repos/shakenfist/actions/collaborators/alice/permission'

    # The role a collaborator holds, the .permission GitHub reports for
    # it, and whether the action should accept them.
    ROLES = {
        'admin': ('admin', True),
        'maintain': ('write', True),
        'write': ('write', True),
        'triage': ('read', False),
        'read': ('read', False),
        'none': ('none', False),
    }

    def setUp(self):
        self.step = pr_bot_trigger_step('check_permission')

    def run_permission(self, status, body):
        return run_shipped_step(self.step, {self.PERMISSION: {'status': status, 'body': body}})

    def test_only_write_access_and_above_is_permitted(self):
        for role, (permission, permitted) in self.ROLES.items():
            with self.subTest(role=role):
                returncode, written = self.run_permission(200, {'permission': permission, 'role_name': role})
                self.assertEqual(returncode, 0)
                self.assertEqual(written, 'permitted=%s\n' % ('true' if permitted else 'false'))

    def test_an_api_failure_is_not_permission(self):
        # The step deliberately carries on with "none" so the requester
        # is told they are refused. gh writes a 404's body to stdout, so
        # what it reads then is that body with "none" appended, which
        # must refuse just the same.
        for status in (404, None):
            with self.subTest(status=status):
                returncode, written = self.run_permission(status, {'message': 'Not Found'})
                self.assertEqual(returncode, 0)
                self.assertEqual(written, 'permitted=false\n')


class ToolScriptReferenceTest(unittest.TestCase):
    """A `run:` step naming a script under tools/ must find it there.

    This is the same class of cross-file reference as the dispatch
    targets above, and it fails the same way: renaming or deleting a
    script leaves a workflow that only breaks the next time somebody
    depends on it. prune-reviews.yml invoking tools/ci-prune-reviews.sh
    directly -- not through an interpreter -- also means the executable
    bit is load bearing, and check-executables-have-shebangs tests only
    the converse.

    Only bare `tools/...` references are checked. Paths reached through
    another checkout, like ${GITHUB_WORKSPACE}/shakenfist/tools/..., are
    another repository's files and are not ours to assert about.

    The executable bit is only asserted when the script is the command
    word. `tools/run_remote ${primary} "sudo bash tools/ci_drain_check.sh"`
    names a path on a cluster node, executed there through bash, so the
    mode of this checkout's copy says nothing about whether it will run
    -- and asserting it would fail on the first reference to a script
    like tools/ci_node_checks.sh, which is 0644 and correctly so.
    """

    # Not preceded by a word character, dot, slash or hyphen, so
    # trusted-tools/ and .../shakenfist/tools/ do not match. The name
    # must start with a word character, so prose ending in "tools/."
    # does not either. An interpreter prefix is captured when present,
    # because that is what distinguishes "run this file" from "hand
    # this path to something else".
    REFERENCE = re.compile(
        r'(?<![\w./-])(?:(bash|sh|python3?)\s+)?tools/(\w[\w.-]*)')

    def run_blocks(self):
        for name, text in workflows():
            parsed = yaml.safe_load(text)
            for job_name, job in parsed.get('jobs', {}).items():
                for step in job.get('steps') or []:
                    if not step.get('run'):
                        continue
                    # Shell comments inside a run: block are prose, and
                    # prose mentions paths it does not execute.
                    lines = [line for line in step['run'].splitlines()
                             if not line.lstrip().startswith('#')]
                    yield name, job_name, '\n'.join(lines)

    def test_every_referenced_tools_script_exists_and_is_executable(self):
        found = False
        for name, job_name, block in self.run_blocks():
            references = set((interp, script.rstrip('.,'))
                             for interp, script
                             in self.REFERENCE.findall(block))
            for interpreter, script in references:
                found = True
                path = os.path.join(REPO_ROOT, 'tools', script)
                with self.subTest(workflow=name, job=job_name, script=script):
                    self.assertTrue(
                        os.path.isfile(path),
                        '%s (job %s) names tools/%s, which does not exist'
                        % (name, job_name, script))
                    if interpreter:
                        continue
                    self.assertTrue(
                        os.access(path, os.X_OK),
                        '%s (job %s) runs tools/%s directly, but it is not '
                        'executable' % (name, job_name, script))
        self.assertTrue(found, 'no tools/ references found to check')

    def test_every_job_running_a_tools_script_checks_out_the_repository(self):
        # Each job in a workflow gets its own runner and its own empty
        # workspace, so a checkout in one job does not help another --
        # proxmox-substrate.yml's report-failure job ran its reporter
        # (now tools/report-proxmox-substrate-outage.sh) as its only step
        # with no checkout of its own, and could only ever fail with "No
        # such file or directory". canary.yml's reporter was exempt only
        # while it inlined its gh commands; since #247 it names a tools/
        # script and checks out, in both of its jobs.
        #
        # A job that reaches the tree some other way -- through a
        # composite action such as setup-test-environment that checks
        # itself out -- is not this test's business, so a job is only
        # flagged when it has no uses: step of any kind that could have
        # brought the repository in.
        found = False
        for name, text in workflows():
            parsed = yaml.safe_load(text)
            for job_name, job in (parsed.get('jobs') or {}).items():
                steps = job.get('steps') or []
                lines = []
                for step in steps:
                    run = step.get('run')
                    if not run:
                        continue
                    lines.extend(line for line in run.splitlines()
                                 if not line.lstrip().startswith('#'))
                if not self.REFERENCE.search('\n'.join(lines)):
                    continue
                found = True
                has_checkout = any(
                    (step.get('uses') or '').startswith('actions/checkout')
                    for step in steps)
                has_other_uses = any(step.get('uses') for step in steps)
                with self.subTest(workflow=name, job=job_name):
                    self.assertTrue(
                        has_checkout or has_other_uses,
                        '%s (job %s) runs a tools/ script in a run: step '
                        'but has no actions/checkout step and no uses: '
                        'step of any kind that could have brought the '
                        'repository into its own, separate runner '
                        'workspace' % (name, job_name))
        self.assertTrue(found, 'no tools/ references found to check')


def github_glob(pattern):
    """A compiled regex for a GitHub Actions path filter pattern.

    '**' matches across directories and '*' within one, which is the
    part of GitHub's filter syntax canary.yml uses.
    """
    out = ''
    i = 0
    while i < len(pattern):
        if pattern.startswith('**', i):
            out += '.*'
            i += 2
        elif pattern[i] == '*':
            out += '[^/]*'
            i += 1
        else:
            out += re.escape(pattern[i])
            i += 1
    return re.compile('^' + out + '$')


class LaneWalk:
    """What a lane runs, found by following the names its files use.

    Shared by the tests that hold a path filter against the code it
    guards. From a starting text, every tracked file it names -- a
    composite action by repository or by relative path, anything
    path-shaped, a sibling script called by bare name -- is read and
    followed in turn, comments aside. Documentation is never walked: it
    names everything. Inside ansible/, a relative name is also resolved
    the way Ansible resolves it, against the naming file's directory
    and the playbook's.
    """

    # Every playbook lives directly in ansible/, so this is the playbook
    # directory Ansible resolves a relative import_tasks, vars_files or
    # src against. test_every_playbook_lives_in_the_playbook_directory
    # holds that.
    PLAYBOOK_DIR = 'ansible'

    def bases(self, path):
        """Where Ansible looks for a relative name used in path.

        The naming file's directory and the playbook's, and for a bare
        name given to copy or template, their files/ and templates/.
        Nothing outside ansible/ is resolved this way.
        """
        if not path.startswith(self.PLAYBOOK_DIR + '/'):
            return set()
        directories = {os.path.dirname(path), self.PLAYBOOK_DIR}
        return directories | {d + '/' + sub for d in directories
                              for sub in ('files', 'templates')}

    def tracked(self):
        out = subprocess.run(['git', 'ls-files'], cwd=REPO_ROOT,
                             capture_output=True, text=True, check=True)
        return out.stdout.split()

    @staticmethod
    def strings(node):
        """Every string in a parsed YAML document: comments are gone."""
        if isinstance(node, str):
            yield node
        elif isinstance(node, dict):
            for key, value in node.items():
                yield from LaneWalk.strings(key)
                yield from LaneWalk.strings(value)
        elif isinstance(node, list):
            for value in node:
                yield from LaneWalk.strings(value)

    def text_of(self, path):
        """What a file says, without its comments."""
        full = os.path.join(REPO_ROOT, path)
        with open(full, encoding='utf-8', errors='replace') as f:
            content = f.read()
        if path.endswith(('.yml', '.yaml')):
            try:
                return '\n'.join(self.strings(yaml.safe_load(content)))
            except yaml.YAMLError:
                pass
        return '\n'.join(line for line in content.splitlines()
                         if not line.lstrip().startswith('#'))

    @staticmethod
    def prose(path):
        return path.endswith('.md') or path.startswith(('docs/', '.vscode/'))

    def jobs_of(self, workflow):
        """A workflow's jobs, not its triggers.

        A trigger's path filter names the very paths under test, and
        would be read as references.
        """
        with open(os.path.join(WORKFLOW_DIR, workflow)) as f:
            jobs = yaml.safe_load(f)['jobs']
        return ('.github/workflows/' + workflow, '\n'.join(self.strings(jobs)))

    def walk(self, start):
        """Every tracked file reachable from start, a (path, text) pair."""
        tracked = self.tracked()
        reached = {start[0]}
        queue = []
        pending = [start]
        while pending or queue:
            if pending:
                path, text = pending.pop()
            else:
                path = queue.pop()
                if path in reached or self.prose(path):
                    continue
                reached.add(path)
                text = self.text_of(path)
            found = set()
            # A composite action named by repository: all of it.
            for name in re.findall(r'shakenfist/actions/([\w.-]+)@', text):
                found.update(f for f in tracked if f.startswith(name + '/'))
            # A composite action named by relative path, as uses:
            # ./deploy-proxmox-on-shakenfist does: all of it. The walk
            # below never tries a token's last part on its own, so it
            # would not reach one of these.
            for name in re.findall(r'(?<![\w.-])\./([\w.-]+)(?![\w./-])', text):
                found.update(f for f in tracked if f.startswith(name + '/'))
            # Anything path-shaped: every tracked file it names or is a
            # prefix of, which also covers a name assembled from an
            # expression, like ansible/ci-topology-${{ ... }}.yml. A
            # path is often written under the runner's checkout, as
            # .../actions/tools/run_remote, so every tail of it after a
            # '/' is tried too.
            for token in re.findall(r'(?<![\w.-])((?:[\w.-]+/)+[\w.-]*)', text):
                parts = token.split('/')
                for i in range(len(parts) - 1):
                    if parts[i] in ('', '.', '..'):
                        continue
                    tail = '/'.join(parts[i:])
                    found.update(f for f in tracked if f.startswith(tail))
                # Ansible's relative forms: import_tasks: tasks/x.yml
                # from a playbook, include_tasks: tasks/proxmox/y.yml
                # from a task file below it, and the like. Whole path
                # components only: against files/, a prefix match would
                # turn a sed expression's s/ into every file there
                # starting with s.
                for base in self.bases(path):
                    relative = os.path.normpath(os.path.join(base, token))
                    if relative.startswith('..'):
                        continue
                    found.update(f for f in tracked
                                 if f == relative or f.startswith(relative + '/'))
            # A script calling a sibling by bare name, as
            # $(dirname "$0")/ci_headroom_verdict.sh does, or an Ansible
            # file naming one in a directory it resolves against, as
            # src: ci-runner-alloy.alloy does for ansible/files/.
            directories = ({os.path.dirname(path)} | self.bases(path)) - {''}
            for f in tracked:
                if (os.path.dirname(f) in directories
                        and re.search(r'(?<![\w.-])' + re.escape(os.path.basename(f))
                                      + r'(?![\w.-])', text)):
                    found.add(f)
            queue.extend(found - reached)
        return reached


class CanaryScopeTest(LaneWalk, unittest.TestCase):
    """canary.yml skips only what the smoke lane cannot run.

    Its paths-ignore names composite actions, tests and workflows that a
    smoke cluster never touches, so that merging one of them does not
    book a cluster that cannot fail. The risk runs the other way: a path
    the smoke lane does use, listed there, would make the canary skip
    exactly the merge it exists to check, and nothing would say so. This
    walks the smoke lane from canary.yml's jobs -- the workflow they
    call, the composite actions it names, and every tracked file their
    YAML values or script lines name -- and fails if any of it is
    ignored.
    """

    # The documentation and review-tracking group, whose rules are
    # ReviewTrackingExclusionTest's. '**.md' is the one broad glob.
    PROSE = {'**.md', 'docs/**', '.vscode/*.weaudit',
             '.vscode/*.weaudit-shas.json', '.vscode/review-scope.toml'}

    def ignored(self):
        with open(os.path.join(WORKFLOW_DIR, 'canary.yml')) as f:
            canary = yaml.safe_load(f)
        # 'on' is parsed as the boolean True by YAML 1.1.
        return canary[True]['push']['paths-ignore']

    def smoke_lane(self):
        return self.walk(self.jobs_of('canary.yml'))

    def test_the_walk_follows_a_relative_action(self):
        # canary.yml may call a composite action as ./<name>, which
        # AGENTS.md says is correct there; the smoke lane does not today,
        # so the tree alone would not show this rule going missing.
        reached = self.walk(('example.yml', 'uses: ./build-smoke-cluster'))
        self.assertIn('build-smoke-cluster/action.yml', reached)

    def test_the_walk_resolves_ansible_names_as_ansible_does(self):
        # A task file's include_tasks resolves against the playbook
        # directory, not its own; a bare src against files/.
        reached = self.walk(('ansible/tasks/example.yml',
                             'include_tasks: tasks/proxmox/resolver-check.yml\n'
                             'src: ci-runner-alloy.alloy'))
        self.assertIn('ansible/tasks/proxmox/resolver-check.yml', reached)
        self.assertIn('ansible/files/ci-runner-alloy.alloy', reached)
        # Outside ansible/ a relative name is only ever from the root.
        reached = self.walk(('tools/example.sh', 'tasks/proxmox/resolver-check.yml'))
        self.assertNotIn('ansible/tasks/proxmox/resolver-check.yml', reached)

    def test_every_playbook_lives_in_the_playbook_directory(self):
        # The walk resolves an Ansible name against PLAYBOOK_DIR. A
        # playbook anywhere else would have its imports resolved against
        # the wrong directory, and reach nothing.
        for f in self.tracked():
            if not (f.startswith(self.PLAYBOOK_DIR + '/') and f.endswith(('.yml', '.yaml'))):
                continue
            with open(os.path.join(REPO_ROOT, f)) as stream:
                try:
                    document = yaml.safe_load(stream)
                except yaml.YAMLError:
                    continue
            plays = (isinstance(document, list) and document
                     and all(isinstance(play, dict) and ('hosts' in play or 'import_playbook' in play)
                             for play in document))
            if plays:
                with self.subTest(playbook=f):
                    self.assertEqual(self.PLAYBOOK_DIR, os.path.dirname(f))

    def test_nothing_the_smoke_lane_uses_is_ignored(self):
        reached = self.smoke_lane()
        # The walk has to reach well past the two workflows to mean
        # anything: if it stops there, every assertion below is vacuous.
        for expected in ('build-smoke-cluster/action.yml',
                         'setup-test-environment/action.yml',
                         'tools/run_remote',
                         'ansible/tasks/create-topology-node.yml',
                         'ansible/files/netplan-eth1.yaml'):
            self.assertIn(expected, reached,
                          'the smoke-lane walk no longer reaches %s' % expected)
        for pattern in self.ignored():
            regex = github_glob(pattern)
            used = sorted(f for f in reached if regex.match(f)
                          and not f.endswith('.md'))
            with self.subTest(pattern=pattern):
                self.assertEqual(
                    [], used,
                    "canary.yml's paths-ignore has %s, but the smoke lane "
                    'uses %s, so a merged change to it would skip the very '
                    'canary that tests it' % (pattern, ', '.join(used)))

    def test_ignored_code_paths_are_named_not_globbed(self):
        # Outside the prose group every entry is one file or one
        # directory that exists. A broad glob would ignore whatever is
        # added under it next, and a stale entry is a list nobody is
        # checking against the tree any more.
        tracked = self.tracked()
        for pattern in self.ignored():
            if pattern in self.PROSE:
                continue
            with self.subTest(pattern=pattern):
                if pattern.endswith('/**'):
                    directory = pattern[:-len('/**')]
                    self.assertNotIn('*', directory)
                    self.assertTrue(
                        any(f.startswith(directory + '/') for f in tracked),
                        '%s names a directory with no tracked files' % pattern)
                else:
                    self.assertNotIn('*', pattern)
                    self.assertIn(pattern, tracked,
                                  '%s names a file that is not tracked' % pattern)


class ProxmoxSubstrateScopeTest(LaneWalk, unittest.TestCase):
    """proxmox-substrate.yml runs for a change to anything it runs.

    Its pull_request path filter is the lane's whole pre-merge trigger,
    and the action reaches well outside its own directory: the playbook
    and its task files, and shared helpers such as install-collection.sh
    and whatever those call in turn. A pull request changing a file the
    filter misses skips the one lane that tests that file before merge.
    This walks the lane from its jobs and fails on anything the filter
    does not match.
    """

    def test_the_path_filter_covers_what_the_lane_runs(self):
        with open(os.path.join(WORKFLOW_DIR, 'proxmox-substrate.yml')) as f:
            paths = yaml.safe_load(f)[True]['pull_request']['paths']
        reached = self.walk(self.jobs_of('proxmox-substrate.yml'))
        # The jobs reach the action only as ./deploy-proxmox-on-shakenfist,
        # the rest only through it, and the task files only by names
        # relative to the playbook: if the walk stops short, the check
        # below is vacuous.
        for expected in ('deploy-proxmox-on-shakenfist/action.yml',
                         'ansible/proxmox-single-node.yml',
                         'ansible/tasks/wait-for-cloud-init.yml',
                         'ansible/tasks/proxmox/install.yml',
                         'ansible/tasks/proxmox/resolver-check.yml',
                         'ansible/vars/proxmox.yml',
                         'tools/install-collection.sh'):
            self.assertIn(expected, reached,
                          'the proxmox-substrate walk no longer reaches %s' % expected)
        missed = sorted(f for f in reached
                        if not any(github_glob(p).match(f) for p in paths))
        self.assertEqual(
            [], missed,
            "proxmox-substrate.yml's path filter does not match %s, which "
            'the lane runs, so a pull request changing only that would '
            'skip it' % ', '.join(missed))


class ReviewTrackingExclusionTest(unittest.TestCase):
    """The review-tracking exclusions have to agree across three files.

    Recording a review writes generated files under .vscode/. Those are
    named in ci.yml's path filter so a review-only pull request does not
    book four ephemeral VMs, in canary.yml's paths-ignore so a merged
    stamp does not book a smoke cluster, and in two pre-commit hook
    excludes because the generator emits them without a trailing
    newline. The lists are written in three different syntaxes in three
    different files, and nothing else notices one of them going stale --
    which is how canary.yml came to be missing them in the first place.
    """

    def ci_exclusions(self):
        """Every negated pattern in ci.yml's code filter, '!' stripped."""
        with open(os.path.join(WORKFLOW_DIR, 'ci.yml')) as f:
            parsed = yaml.safe_load(f)
        for step in parsed['jobs']['check_paths']['steps']:
            filters = (step.get('with') or {}).get('filters')
            if filters:
                patterns = yaml.safe_load(filters)['code']
                found = [p[1:] for p in patterns if p.startswith('!')]
                self.assertTrue(
                    found, "ci.yml's code filter excludes nothing")
                return found
        self.fail('no paths-filter step found in ci.yml')

    def test_canary_ignores_what_the_ci_filter_excludes(self):
        # Every exclusion, not just the .vscode/ ones: a maintainer who
        # adds '!ARCHITECTURE.md' to the filter should be told if
        # canary.yml does not follow, which is the whole point of
        # claiming the invariant is enforced.
        #
        # Coverage is not always a literal match. canary.yml ignores
        # '**.md', which subsumes any markdown path ci.yml names -- and
        # deliberately reaches further, since a change to README.md
        # cannot alter an action but is still worth linting. The
        # asymmetry only ever runs one way: canary ignores at least
        # what the filter excludes, never less.
        with open(os.path.join(WORKFLOW_DIR, 'canary.yml')) as f:
            canary = yaml.safe_load(f)
        # 'on' is parsed as the boolean True by YAML 1.1.
        ignored = canary[True]['push']['paths-ignore']
        for pattern in self.ci_exclusions():
            with self.subTest(pattern=pattern):
                covered = (
                    pattern in ignored
                    or (pattern.endswith('.md') and '**.md' in ignored))
                self.assertTrue(
                    covered,
                    "ci.yml's path filter excludes %s but canary.yml's "
                    'paths-ignore neither names it nor subsumes it, so a '
                    'merged change to it books a smoke cluster' % pattern)

    def test_the_generated_review_files_skip_the_rewriting_hooks(self):
        # trailing-whitespace and end-of-file-fixer rewrite the weAudit
        # file and its sidecar on every run and then fail, because the
        # generator emits them without a trailing newline and committing
        # one only means the next regen drops it again. The exclude is
        # scoped to those two hooks rather than set at the top level, so
        # gitleaks and check-json still read the review notes -- prose is
        # where a secret lands.
        with open(os.path.join(REPO_ROOT, '.pre-commit-config.yaml')) as f:
            config = yaml.safe_load(f)
        excludes = {}
        for repo in config['repos']:
            for hook in repo['hooks']:
                if hook.get('exclude'):
                    excludes[hook['id']] = hook['exclude']

        generated = ['.vscode/example.weaudit',
                     '.vscode/example.weaudit-shas.json']
        for hook_id in ('trailing-whitespace', 'end-of-file-fixer'):
            with self.subTest(hook=hook_id):
                self.assertIn(
                    hook_id, excludes,
                    '%s has no exclude, so it will rewrite the generated '
                    'review files and then fail on them' % hook_id)
                pattern = re.compile(excludes[hook_id])
                for path in generated:
                    self.assertIsNotNone(
                        pattern.search(path),
                        "%s's exclude %r does not cover %s"
                        % (hook_id, excludes[hook_id], path))

    def test_the_exclude_does_not_reach_beyond_the_generated_files(self):
        # review-scope.toml is hand edited and should keep getting the
        # hygiene fixes; only the generated pair is exempt.
        with open(os.path.join(REPO_ROOT, '.pre-commit-config.yaml')) as f:
            config = yaml.safe_load(f)
        for repo in config['repos']:
            for hook in repo['hooks']:
                if hook['id'] not in ('trailing-whitespace',
                                      'end-of-file-fixer'):
                    continue
                if not hook.get('exclude'):
                    # A missing exclude is the other test's failure.
                    continue
                with self.subTest(hook=hook['id']):
                    self.assertIsNone(
                        re.compile(hook['exclude']).search(
                            '.vscode/review-scope.toml'),
                        "%s's exclude also covers review-scope.toml, which "
                        'is hand edited' % hook['id'])


class LaneConditionTest(unittest.TestCase):
    """The conditions on ci.yml's lanes fail silently when they rot.

    Each term here is load bearing in a way that produces no error when
    it is lost -- a lane that quietly stops running, or one that quietly
    starts running fork code. Both are the shape this file exists for:
    a defect nothing reports until somebody is relying on the guard.
    """

    def setUp(self):
        with open(os.path.join(WORKFLOW_DIR, 'ci.yml')) as f:
            self.ci = yaml.safe_load(f)

    def test_lanes_gated_on_check_paths_fail_open(self):
        # Without !cancelled(), GitHub skips a job whose dependency did
        # not succeed -- and a skipped job satisfies branch protection.
        # A broken check_paths would then read as "the required checks
        # are green" on a repository where a merge to main deploys to
        # ten others.
        found = False
        for name, job in self.ci['jobs'].items():
            if 'check_paths' not in job_needs(job):
                continue
            found = True
            with self.subTest(job=name):
                self.assertIn(
                    '!cancelled()', job.get('if', ''),
                    '%s depends on check_paths without !cancelled(), so a '
                    'failure of the path filter would skip this lane and '
                    'still satisfy branch protection' % name)
                self.assertIn(
                    "!= 'false'", job.get('if', ''),
                    "%s should run unless the filter positively answered "
                    "'false'; testing for == 'true' would skip the lane on "
                    'an empty output' % name)
        self.assertTrue(found, 'no job depends on check_paths')

    def test_every_vm_lane_carries_the_fork_guard(self):
        """Every workflow's VM lanes, not only ci.yml's.

        These runners hold /srv/github/id_ci, the key that reaches every
        node in the CI mesh, and each lane executes the branch's own
        code. The guard is per job, so a new lane added without it is
        the whole estate -- and a new lane is exactly what this walked
        past while it read ci.yml alone: mermaid-lint.yml and
        proxmox-substrate.yml both carry the guard and neither was
        covered.

        Only lanes a pull request can reach need it. A lane on push,
        schedule or workflow_dispatch runs on a ref somebody with write
        access produced, so github.event.pull_request is null there and
        the guard would make the lane unconditionally false. A
        workflow_call lane can be reached: it inherits the calling
        workflow's event, so a caller triggered by pull_request runs it
        on a fork's branch, which is why the guard is written in the
        called workflow rather than left to each caller. Reading the
        trigger alone would skip those, which is how a vm lane published
        for adopters to call came to be unasserted.
        """
        found = []
        called = []
        for name, text in workflows():
            parsed = yaml.safe_load(text)
            # 'on' is parsed as the boolean True by YAML 1.1.
            triggers = parsed.get(True) or parsed.get('on') or {}
            if isinstance(triggers, str):
                triggers = {triggers: None}
            if not ({'pull_request', 'pull_request_target',
                     'workflow_call'} & set(triggers)):
                continue
            reached_by_a_caller = not ({'pull_request', 'pull_request_target'}
                                       & set(triggers))
            for job_name, job in (parsed.get('jobs') or {}).items():
                runs_on = job.get('runs-on')
                if not isinstance(runs_on, list) or 'vm' not in runs_on:
                    continue
                found.append('%s:%s' % (name, job_name))
                if reached_by_a_caller:
                    called.append('%s:%s' % (name, job_name))
                with self.subTest(workflow=name, job=job_name):
                    self.assertIn(
                        'github.event.pull_request.head.repo.full_name == '
                        'github.repository', job.get('if', ''),
                        '%s in %s runs branch code on a self-hosted VM '
                        'runner without the fork guard' % (job_name, name))
        self.assertTrue(found, 'no self-hosted VM lanes found')
        # The walk has to reach more than the file it used to read, or
        # the generalisation is only a rewrite of the same test.
        self.assertTrue(
            [f for f in found if not f.startswith('ci.yml:')],
            'the walk found VM lanes in ci.yml alone, so a lane in '
            'another workflow would again be unguarded and unreported')
        # And reaching the called lanes is the other half: a lane
        # published for adopters names no pull_request trigger of its
        # own, so a walk reading triggers alone passes it by.
        self.assertTrue(
            called,
            'the walk found no VM lane that only a caller can reach, so a '
            'workflow_call lane would again be unguarded and unreported')

    def test_the_secret_scanner_does_not_consume_the_path_filter(self):
        # The rule this whole design rests on, stated in ci.yml's
        # comment, canary.yml's comment and docs/ci.md, and enforced
        # until now by nothing: a scanner exists to read the
        # human-written text a filter skips. Wiring gitleaks to
        # check_paths would make the secret scan skip exactly the
        # documentation and review notes it is there to read -- which
        # is the bug the fleet's other copy of this pattern has today,
        # and not repeating it is the point.
        gitleaks = self.ci['jobs']['gitleaks']
        self.assertNotIn(
            'check_paths', job_needs(gitleaks),
            'gitleaks must not depend on check_paths: prose is where a '
            'secret or a smuggled character lands, so the scanner has to '
            'read what the filter skips')
        self.assertNotIn(
            'code_changed', gitleaks.get('if', ''),
            'gitleaks must not consume the path filter output, for the '
            'reason its needs: list already avoids')

    def test_the_filter_includes_everything_and_subtracts(self):
        # An "everything except" filter is only correct while it
        # actually starts from everything. Losing the '**' inclusion,
        # or reverting the quantifier to the default 'some', turns
        # every '!' exclusion below into a no-op -- silently, and in
        # the direction where the lanes simply always run, which
        # nobody notices.
        for step in self.ci['jobs']['check_paths']['steps']:
            spec = step.get('with') or {}
            if not spec.get('filters'):
                continue
            self.assertEqual(
                spec.get('predicate-quantifier'), 'some-with-excludes',
                "the filter needs 'some-with-excludes': the default 'some' "
                "makes '**' match everything and voids every exclusion")
            patterns = yaml.safe_load(spec['filters'])['code']
            self.assertIn(
                '**', patterns,
                "the code filter must start from '**'; without it the "
                'exclusions below subtract from nothing')
            return
        self.fail('no paths-filter step found in ci.yml')

    def test_check_paths_does_not_check_out_the_branch(self):
        # The absence of a fork guard on check_paths is only correct
        # because the job never obtains the branch's content: on a
        # pull_request event paths-filter reads pulls.listFiles instead.
        # Adding a checkout back would put a fork's files on the static
        # runner, which is what the missing guard would then be hiding.
        for step in self.ci['jobs']['check_paths']['steps']:
            self.assertNotIn(
                'actions/checkout', step.get('uses', ''),
                'check_paths carries no fork guard, which is only safe '
                'while it does not check the branch out')


class ReviewWorkflowGuardTest(unittest.TestCase):
    """The review lanes' guards fail silently when they rot.

    Both workflows put a pull request's code on a claude-code runner and
    run Claude Code over it with --dangerously-skip-permissions. Losing
    any term pinned here raises no error: the lane starts reviewing fork
    code, re-fires on its own comments, reviews a pull request twice, or
    leaves a token in the tree the reviewer reads.
    """

    AUTO = 'pr-auto-review.yml'
    RE_REVIEW = 'pr-re-review.yml'
    FORK_GUARD = 'github.event.pull_request.head.repo.full_name == github.repository'

    def setUp(self):
        self.workflows = {}
        for name in (self.AUTO, self.RE_REVIEW):
            with open(os.path.join(WORKFLOW_DIR, name)) as f:
                self.workflows[name] = yaml.safe_load(f)

    def claude_jobs(self, name):
        jobs = {}
        for job_name, job in self.workflows[name]['jobs'].items():
            labels = job.get('runs-on')
            # A label list is the only form whose runner can be read here;
            # an expression or a group would slip past every check below.
            self.assertTrue(isinstance(labels, list) and all(isinstance(label, str) for label in labels),
                            '%s in %s does not name its runner as a list of labels' % (job_name, name))
            if 'claude-code' in labels:
                jobs[job_name] = job
        self.assertTrue(jobs, '%s has no claude-code job' % name)
        return jobs

    def terms(self, condition):
        """The terms an `if:` requires, which only holds without a disjunction.

        Comparing whole terms rather than searching for text is what
        stops a negated guard, or one compared against the wrong value,
        from passing.
        """
        self.assertNotIn('||', condition, 'a disjunction would let the job run without its guard')
        return [term.strip() for term in condition.split('&&')]

    def assert_bot_trigger_output(self, job, output, action_output):
        """The job output has to be pr-bot-trigger's verdict, not a value the job made up."""
        source = re.fullmatch(r'\$\{\{\s*steps\.([\w-]+)\.outputs\.%s\s*\}\}' % re.escape(action_output),
                              str((job.get('outputs') or {}).get(output, '')).strip())
        self.assertIsNotNone(source, '%s is not read from a pr-bot-trigger output' % output)
        step = {s.get('id'): s for s in job['steps']}[source.group(1)]
        self.assertEqual(step.get('uses'), 'shakenfist/actions/pr-bot-trigger@main')
        # These workflows are byte-identical copies of the templates every
        # adopter runs, so an output renamed or dropped here would leave
        # the fleet's gates reading empty and skipping without a word.
        with open(os.path.join(REPO_ROOT, 'pr-bot-trigger', 'action.yml')) as f:
            declared = yaml.safe_load(f)['outputs']
        self.assertIn(action_output, declared, 'pr-bot-trigger has no %s output' % action_output)

    def steps_using(self, name, action):
        return [(job_name, step)
                for job_name, job in self.workflows[name]['jobs'].items()
                for step in job.get('steps', [])
                if step.get('uses', '').split('@')[0] == action]

    def external_gate(self, name, job_name, job):
        """The gate a claude-code job may name in place of the fork guard.

        A fork pull request is reviewed only where a maintainer labelled
        it, and the label cannot be read in an ``if:``, so the review job
        reads a gate job's output instead. That makes the gate the whole
        of the restriction: everything it must be is checked here, and the
        job name is returned so the caller can require it in ``needs:``.
        """
        shape = re.compile(
            r"always\(\)\s*&&\s*github\.event_name == 'pull_request'\s*&&\s*"
            r"\(\s*%s\s*\|\|\s*needs\.([\w-]+)\.outputs\.labelled == 'true'\s*\)"
            % re.escape(self.FORK_GUARD))
        condition = ' '.join(str(job.get('if', '')).split())
        match = shape.fullmatch(condition)
        self.assertIsNotNone(
            match, '%s in %s has a disjunction in its if: which is not the '
            'external-contribution gate' % (job_name, name))
        gate_name = match.group(1)
        gate = self.workflows[name]['jobs'][gate_name]
        self.assertNotIn(
            'claude-code', gate.get('runs-on'),
            '%s decides whether a fork may be reviewed, so it must not '
            'itself hold a claude-code runner' % gate_name)
        self.assertIn(gate_name, job_needs(job))

        # The gate's own condition: opted into by the caller, and only
        # for a fork. Without the first a project inherits fork review
        # from whatever lands in this repository; without the second the
        # gate would also decide same-repository pull requests, and its
        # output is the only thing the review job reads.
        gate_terms = self.terms(gate.get('if', ''))
        self.assertIn('inputs.allow_external', gate_terms,
                      '%s is not gated on the caller opting in' % gate_name)
        self.assertIn(self.FORK_GUARD.replace('==', '!='), gate_terms,
                      '%s does not restrict itself to a fork head' % gate_name)

        # The verdict has to come from a step that asked GitHub, since a
        # job can declare an output of any value it likes.
        source = re.fullmatch(
            r'\$\{\{\s*steps\.([\w-]+)\.outputs\.labelled\s*\}\}',
            str((gate.get('outputs') or {}).get('labelled', '')).strip())
        self.assertIsNotNone(
            source, '%s does not publish labelled from a step' % gate_name)
        step = {s.get('id'): s for s in gate['steps']}[source.group(1)]
        run = step.get('run', '')
        self.assertIn('/labels', run,
                      '%s does not read the labels from the API' % gate_name)
        # The event payload holds the labels as they were when the run was
        # created, and a maintainer labels a fork pull request after that,
        # once they have read it. A gate on the payload refuses every
        # pull request this exists to allow.
        self.assertNotIn('github.event.pull_request.labels', run,
                         '%s reads the labels from the event, which predates '
                         'the label' % gate_name)
        return gate_name

    def test_every_claude_code_job_is_same_repository_only(self):
        for name in (self.AUTO, self.RE_REVIEW):
            jobs = self.workflows[name]['jobs']
            for job_name, job in self.claude_jobs(name).items():
                with self.subTest(workflow=name, job=job_name):
                    if '||' in str(job.get('if', '')):
                        # The one permitted disjunction, and only in the
                        # automatic lane: the re-review lane runs on a
                        # comment, which is a wider trigger, and nothing
                        # has asked for a forced review of a fork.
                        self.assertEqual(name, self.AUTO)
                        self.external_gate(name, job_name, job)
                        continue
                    terms = self.terms(job.get('if', ''))
                    if self.FORK_GUARD in terms:
                        continue
                    # Otherwise the job is gated on a trigger job, which
                    # has to vouch for the commenter as well as the origin:
                    # either alone lets someone run a forced review.
                    needed = [match.group(1) for match in
                              (re.fullmatch(r"needs\.([\w-]+)\.outputs\.same_repo == 'true'", term)
                               for term in terms) if match]
                    self.assertEqual(
                        len(needed), 1, '%s runs a pull request through Claude Code on a write-scoped '
                        'runner without a same-repository condition' % job_name)
                    trigger = needed[0]
                    # confirmed is true only for an authorized commenter;
                    # pr-bot-trigger vouches for it (#126).
                    self.assertIn("needs.%s.outputs.confirmed == 'true'" % trigger, terms,
                                  '%s does not require pr-bot-trigger to confirm the request' % job_name)
                    self.assertIn(trigger, job_needs(job))
                    self.assert_bot_trigger_output(jobs[trigger], 'same_repo', 'same-repo')
                    self.assert_bot_trigger_output(jobs[trigger], 'confirmed', 'confirmed')

    def test_only_a_human_request_forces_a_second_review(self):
        # review-pr-with-claude skips a pull request the bot has already
        # reviewed unless forced. The automatic lane must not force, or
        # every push is reviewed again; the re-review lane must, or
        # asking for a re-review does nothing.
        automatic = self.steps_using(self.AUTO, 'shakenfist/actions/review-pr-with-claude')
        self.assertEqual(len(automatic), 1)
        self.assertNotIn('force', automatic[0][1].get('with') or {})
        requested = self.steps_using(self.RE_REVIEW, 'shakenfist/actions/review-pr-with-claude')
        self.assertEqual(len(requested), 1)
        self.assertIn((requested[0][1].get('with') or {}).get('force'), ('true', True))

    def test_the_automatic_lane_reviews_an_external_contribution_per_head(self):
        # Scope is what makes an external contribution iterate: a round
        # ends with the re-review trigger, which needs write access, so a
        # contributor who pushes a fix has nothing that looks at it.
        # All three are expressions, so all three are pinned by value.
        # 'head' for every pull request would review the whole fleet on
        # every push; external-contribution 'true' for every one would
        # quote conventions at a reviewer that should read the tree's
        # own; an inverted delivery would stage every same-repository
        # review into an artifact nobody publishes -- green, with
        # review_posted true and the pull request untouched -- or hand
        # a fork's review back to the token that discards it. Its fork
        # half is a constant because the certainty about a fork's job is
        # that it cannot post. A merge here deploys to the fleet and
        # nothing can integration test this workflow first, so these are
        # the only cover.
        steps = self.steps_using(self.AUTO, 'shakenfist/actions/review-pr-with-claude')
        self.assertEqual(len(steps), 1)
        with_ = steps[0][1].get('with') or {}
        scope = ' '.join(str(with_.get('review-scope', '')).split())
        self.assertEqual(
            scope, "${{ github.event.pull_request.head.repo.full_name "
                   "== github.repository && 'pull-request' || 'head' }}")
        external = ' '.join(str(with_.get('external-contribution', '')).split())
        self.assertEqual(
            external, '${{ github.event.pull_request.head.repo.full_name '
                      '!= github.repository }}')
        delivery = ' '.join(str(with_.get('delivery', '')).split())
        self.assertEqual(
            delivery, '${{ github.event.pull_request.head.repo.full_name '
                      "!= github.repository && 'artifact' "
                      '|| steps.delivery.outputs.delivery }}')
        # Every value is an input the action declares, so a rename there
        # would otherwise leave these silently ignored.
        with open(os.path.join(REPO_ROOT, 'review-pr-with-claude', 'action.yml')) as f:
            declared = yaml.safe_load(f)['inputs']
        self.assertIn('review-scope', declared)
        self.assertIn('external-contribution', declared)
        self.assertIn('delivery', declared)

    def test_the_automatic_lane_asks_whether_a_publisher_is_live(self):
        # review-delivery-mode is what keeps the flip to artifact delivery
        # additive: a same-repository head is staged only where the adopter's
        # own default branch carries a publisher watching this workflow.
        # Dropping the step leaves steps.delivery.outputs.delivery empty,
        # which the action reads as inline -- reviews keep posting, so
        # nothing goes red -- and the publisher silently stops being
        # reached. Passing the callee's own workflow name instead of the
        # caller's matches no stub anywhere, with the same silence.
        steps = self.steps_using(self.AUTO, 'shakenfist/actions/review-delivery-mode')
        self.assertEqual(len(steps), 1)
        step = steps[0][1]
        self.assertEqual(step.get('id'), 'delivery')
        with_ = step.get('with') or {}
        self.assertEqual(' '.join(str(with_.get('ci-workflow', '')).split()), '${{ github.workflow }}')
        # An unsupplied required input does not reliably fail a
        # composite action's run: the probe would go on with an empty
        # GH_TOKEN, every gh api call would fail, and the answer would
        # be a warned inline -- today's behaviour, silently, which is
        # the degradation this whole test exists to catch.
        self.assertEqual(' '.join(str(with_.get('github-token', '')).split()), '${{ github.token }}')
        # Skipped for a fork, whose delivery is a constant above.
        self.assertIn('github.event.pull_request.head.repo.full_name == github.repository',
                      ' '.join(str(step.get('if', '')).split()))
        # Without this the reviewer step, whose if: carries no always(),
        # is skipped when the probe exits non-zero: a broken probe would
        # cost the review rather than the publisher.
        self.assertIn(step.get('continue-on-error'), (True, 'true'))
        # The action is composite, so its own steps cannot be bounded
        # and the job's hour is the only other limit.
        self.assertEqual(step.get('timeout-minutes'), 5)
        with open(os.path.join(REPO_ROOT, 'review-delivery-mode', 'action.yml')) as f:
            action = yaml.safe_load(f)
        self.assertIn('ci-workflow', action['inputs'])
        self.assertIn('github-token', action['inputs'])
        self.assertIn('delivery', action['outputs'])

    def test_the_re_review_trigger_ignores_bot_comments(self):
        # The automated review is model-generated text posted as the bot,
        # and the trigger is a contains() over the whole comment body, so
        # a review that quotes the phrase would fire another review.
        triggers = self.steps_using(self.RE_REVIEW, 'shakenfist/actions/pr-bot-trigger')
        self.assertEqual(len(triggers), 1)
        terms = self.terms(self.workflows[self.RE_REVIEW]['jobs'][triggers[0][0]].get('if', ''))
        self.assertIn("github.event.comment.user.type != 'Bot'", terms)
        # shakenfist-bot is a User-type admin account, so a comment it
        # posts through a token passes the type test above and
        # pr-bot-trigger's permission check alike. Only its login keeps
        # text it posts from firing a forced review.
        self.assertIn("github.event.comment.user.login != 'shakenfist-bot'", terms)

    def test_no_claude_code_checkout_persists_credentials(self):
        # The default writes the job's token into .git/config of the tree
        # the reviewer then reads with its permissions skipped.
        for name in (self.AUTO, self.RE_REVIEW):
            claude_jobs = self.claude_jobs(name)
            checkouts = [(job_name, step) for job_name, step in self.steps_using(name, 'actions/checkout')
                         if job_name in claude_jobs]
            self.assertTrue(checkouts, '%s checks nothing out on a claude-code runner' % name)
            for job_name, step in checkouts:
                with self.subTest(workflow=name, job=job_name):
                    self.assertIn((step.get('with') or {}).get('persist-credentials'), (False, 'false'))

    def test_hooks_are_disabled_straight_after_the_re_review_checkout(self):
        # pr-re-review.yml claims this control, and places it immediately
        # after the checkout so that any step added later inherits it. It
        # is per repository rather than --global because the claude-code
        # pool is shared between repositories.
        found = False
        for job_name, job in self.claude_jobs(self.RE_REVIEW).items():
            steps = job.get('steps', [])
            for index, step in enumerate(steps):
                if step.get('uses', '').split('@')[0] != 'actions/checkout':
                    continue
                found = True
                following = steps[index + 1] if index + 1 < len(steps) else {}
                with self.subTest(job=job_name):
                    self.assertEqual(following.get('run', '').strip(), 'git config core.hooksPath /dev/null')
        self.assertTrue(found, '%s checks nothing out on a claude-code runner' % self.RE_REVIEW)

    REF_ACTION = 'shakenfist/actions/pr-review-ref'

    def test_the_re_review_resolves_and_confirms_through_pr_review_ref(self):
        # The resolve and confirm logic is tools/pr-review-ref.sh, run in
        # tests/test_pr_review_ref.py. That is only worth anything while
        # this workflow calls it the way those tests assume: resolve
        # before the checkout, which takes its ref, and an unconditional
        # confirm straight after the hooks step, handed what resolve
        # validated. A confirm with an if: leaves one path unconfirmed,
        # and one fed a misspelt output compares against nothing.
        with open(os.path.join(REPO_ROOT, 'pr-review-ref', 'action.yml')) as f:
            declared = yaml.safe_load(f)['outputs']
        for job_name, job in self.claude_jobs(self.RE_REVIEW).items():
            steps = job.get('steps', [])
            calls = [(index, step) for index, step in enumerate(steps)
                     if step.get('uses', '').split('@')[0] == self.REF_ACTION]
            with self.subTest(job=job_name):
                self.assertEqual([step['uses'] for _, step in calls], ['%s@main' % self.REF_ACTION] * 2)
                (resolve_at, resolve), (confirm_at, confirm) = calls
                self.assertEqual(resolve['with']['mode'], 'resolve')
                self.assertEqual(confirm['with']['mode'], 'confirm')
                checkout = steps[resolve_at + 1]
                self.assertEqual(checkout.get('uses', '').split('@')[0], 'actions/checkout')
                self.assertEqual(checkout['with']['ref'], '${{ steps.%s.outputs.ref }}' % resolve['id'])
                self.assertEqual(confirm_at, resolve_at + 3, 'confirm must follow the checkout and the hooks step')
                self.assertNotIn('if', confirm)
                self.assertEqual(confirm['with']['head-sha'], '${{ steps.%s.outputs.head-sha }}' % resolve['id'])
                self.assertEqual(confirm['with']['merged'], '${{ steps.%s.outputs.merged }}' % resolve['id'])
                # Every output the job reads from either call is one the
                # action declares: a misspelt one reads empty.
                text = json.dumps(steps)
                for step in (resolve, confirm):
                    for output in re.findall(r'steps\.%s\.outputs\.([\w-]+)' % re.escape(step['id']), text):
                        self.assertIn(output, declared)


class PruneGuardTest(unittest.TestCase):
    def test_prune_only_runs_on_the_default_branch(self):
        # ci-prune-reviews.sh lands review state on the default branch
        # whatever ref is checked out, so a workflow_dispatch on a
        # feature branch would land it using that branch's unmerged
        # copy of the script. The workflow is a byte-identical copy of
        # shakenfist/development's templates/review-tracking/, so the
        # guard names the default branch by expression, not by name;
        # scheduled runs only ever run on the default branch.
        with open(os.path.join(WORKFLOW_DIR, 'prune-reviews.yml')) as f:
            parsed = yaml.safe_load(f)
        self.assertIn('workflow_dispatch', parsed[True])
        for name, job in parsed['jobs'].items():
            with self.subTest(job=name):
                self.assertIn(
                    "github.ref == format('refs/heads/{0}', "
                    'github.event.repository.default_branch)',
                    job.get('if', ''),
                    '%s lands on the default branch whatever ref is '
                    'checked out, so it must refuse to run on any other '
                    'ref' % name)


class ReviewScopeTest(unittest.TestCase):
    """The scope file decides what gets reviewed, and nothing else reads it.

    A typo in a pattern does not fail anything -- it silently shrinks
    the set of files under review, which is the one failure this whole
    adoption cannot afford and the one nothing else would report.
    """

    SCOPE = os.path.join(REPO_ROOT, '.vscode', 'review-scope.toml')

    def setUp(self):
        with open(self.SCOPE, 'rb') as f:
            self.scope = tomllib.load(f)

    def tracked_files(self):
        out = subprocess.run(
            ['git', 'ls-files'], cwd=REPO_ROOT, check=True,
            stdout=subprocess.PIPE, text=True).stdout.split()
        self.assertTrue(out, 'git ls-files returned nothing')
        return out

    def test_every_include_pattern_matches_a_tracked_file(self):
        # fnmatch against the whole repo-relative path, with '*'
        # matching across separators -- the semantics the scope file's
        # own header documents.
        files = self.tracked_files()
        for pattern in self.scope['include']:
            with self.subTest(pattern=pattern):
                self.assertTrue(
                    any(fnmatch.fnmatch(f, pattern) for f in files),
                    'include pattern %r matches no tracked file, so it is '
                    'either a typo or names a file that has gone away'
                    % pattern)

    def test_every_exclude_pattern_matches_a_tracked_file(self):
        files = self.tracked_files()
        for pattern in self.scope['exclude']:
            with self.subTest(pattern=pattern):
                self.assertTrue(
                    any(fnmatch.fnmatch(f, pattern) for f in files),
                    'exclude pattern %r matches no tracked file' % pattern)

    def test_the_documented_out_of_scope_files_are_out_of_scope(self):
        # The exclude list leaves these two out with a reason beside
        # each. If a later widening of the include list pulls one back
        # in, that reason needs revisiting rather than silently ceasing
        # to be true.
        deliberately_out = [
            '.flake8',
            '.gitignore',
        ]
        include = self.scope['include']
        for path in deliberately_out:
            with self.subTest(path=path):
                self.assertIn(path, self.tracked_files())
                self.assertFalse(
                    any(fnmatch.fnmatch(path, p) for p in include),
                    '%s is named in review-scope.toml as deliberately out '
                    'of scope, with a reason, but the include patterns now '
                    'match it' % path)


class MermaidLintScopeTest(LaneWalk, unittest.TestCase):
    """mermaid-lint.yml runs for a change to anything it checks.

    The lane is the only pre-merge test of the container half of
    tools/mermaid-lint.sh, and the script lints the caller's whole
    tracked tree, so the filter has to match two different kinds of
    thing: the lint machinery the lane runs, and every markdown file
    the script will read once it runs. A filter missing the first skips
    the test of the change under review; missing the second lets a
    broken diagram merge green and then fails whichever unrelated
    markdown pull request comes next, naming a file that author never
    touched.
    """

    def filter_paths(self):
        # 'on' is parsed as the boolean True by YAML 1.1.
        with open(os.path.join(WORKFLOW_DIR, 'mermaid-lint.yml')) as f:
            return yaml.safe_load(f)[True]['pull_request']['paths']

    def test_the_path_filter_covers_what_the_lane_runs(self):
        paths = self.filter_paths()
        reached = self.walk(self.jobs_of('mermaid-lint.yml'))
        # LaneWalk.prose drops markdown, so the fixtures are not in
        # here; they are covered by '**.md' and by the test below. What
        # this checks is the machinery, and the walk has to actually
        # get to it or the assertion is vacuous.
        for expected in ('mermaid-lint/action.yml',
                         'tools/mermaid-lint.sh',
                         'tools/ci-check-mermaid-lint-fail.sh'):
            self.assertIn(expected, reached,
                          'the mermaid-lint walk no longer reaches %s'
                          % expected)
        missed = sorted(f for f in reached
                        if not any(github_glob(p).match(f) for p in paths))
        self.assertEqual(
            [], missed,
            "mermaid-lint.yml's path filter does not match %s, which the "
            'lane runs, so a pull request changing only that would skip it'
            % ', '.join(missed))

    def test_the_path_filter_covers_every_file_the_script_will_lint(self):
        """What the lane runs on must be what the script reads.

        tools/mermaid-lint.sh walks `git ls-files '*.md'` minus
        REVIEWS.md minus tools/mermaid-lint-exclude, so that set is
        exactly what the filter has to match. Negated patterns are
        applied in order, like GitHub's, because the last matching
        pattern wins.
        """
        paths = self.filter_paths()

        def matched(path):
            verdict = False
            for pattern in paths:
                negated = pattern.startswith('!')
                if github_glob(pattern[1:] if negated else pattern).match(path):
                    verdict = not negated
            return verdict

        excluded = {'REVIEWS.md'}
        with open(os.path.join(REPO_ROOT, 'tools/mermaid-lint-exclude')) as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith('#'):
                    excluded.add(line)

        linted = [f for f in self.tracked()
                  if f.endswith('.md') and f not in excluded]
        self.assertTrue(linted, 'no markdown is in scope for the lint')
        missed = sorted(f for f in linted if not matched(f))
        self.assertEqual(
            [], missed,
            "mermaid-lint.yml's path filter does not match %s, which the "
            'script lints, so a diagram broken there would merge green and '
            'fail the next unrelated markdown pull request'
            % ', '.join(missed))

    def test_the_broken_fixture_is_excluded_from_the_walk_but_not_the_lane(self):
        """The one place this repository departs from the convention.

        docs/actions.md says a line added to tools/mermaid-lint-exclude
        is added to the caller's path filter as '!path'. Not for this
        fixture: the lane lints it by name in a second step, so the
        lane must run when it changes. If somebody "fixes" that by
        excluding it from the filter too, the FAIL-path check stops
        running on changes to the only file it reads, and nothing else
        would say so.
        """
        fixture = 'tests/fixtures/mermaid/broken.md'
        self.assertIn(fixture, self.tracked())
        with open(os.path.join(REPO_ROOT, 'tools/mermaid-lint-exclude')) as f:
            excluded = [line.strip() for line in f
                        if line.strip() and not line.startswith('#')]
        self.assertIn(fixture, excluded,
                      '%s is linted by the tree walk, so the lane cannot '
                      'be green' % fixture)
        self.assertNotIn('!' + fixture, self.filter_paths())

    def test_no_lint_checkout_hands_a_token_to_the_container(self):
        """Every lane that runs the lint, not the one named here first.

        test_every_vm_lane_carries_the_fork_guard covers the guard on
        every lane; this is the part particular to these. The checkout
        is bind-mounted into a third-party container, so a persisted
        GITHUB_TOKEN in .git/config is readable by anything in the
        image. The mount is read-only, which stops the container
        writing the tree, not reading a credential out of it.

        Scoped to the lanes that run the lint rather than to every VM
        lane: the others hand their checkout to nothing, so asserting it
        of them would assert a property their steps do not need. Scoped
        by what a job runs rather than by filename, because naming one
        file is how the lane published for adopters to call went
        unasserted while being the same shape.
        """
        lanes = self.lint_lanes()
        self.assertEqual(
            {'mermaid-lint.yml', 'mermaid-lint-adopter.yml'}, set(lanes),
            'the walk no longer finds both lint lanes, so one of them is '
            'running unasserted')
        for name, job in sorted(lanes.items()):
            with self.subTest(workflow=name):
                self.assertEqual(
                    job.get('permissions'), {'contents': 'read'},
                    'the lane calls no API and keeps no token, so reading '
                    'the repository is all it should be given')
                checkouts = [s for s in job['steps']
                             if 'actions/checkout' in str(s.get('uses', ''))]
                self.assertTrue(checkouts, 'the lane checks nothing out')
                for step in checkouts:
                    with self.subTest(step=step.get('uses')):
                        self.assertIs(
                            (step.get('with') or {}).get(
                                'persist-credentials'),
                            False,
                            'this checkout keeps its credentials and is '
                            'mounted into a third-party container')

    def lint_lanes(self):
        """The jobs that run the checker, by workflow filename.

        A job qualifies by the step it runs -- the action relatively, as
        this repository's own lane does, or at a ref, as the adopter
        workflow does -- so a third lane is covered by existing.
        """
        lanes = {}
        for name, text in workflows():
            for job in (yaml.safe_load(text).get('jobs') or {}).values():
                for step in (job.get('steps') or []):
                    uses = str(step.get('uses', ''))
                    if (uses == './mermaid-lint'
                            or uses.startswith(
                                'shakenfist/actions/mermaid-lint@')):
                        lanes[name] = job
        return lanes


class WorkflowPermissionsTest(unittest.TestCase):
    def test_every_workflow_declares_top_level_permissions(self):
        # AGENTS.md lists this as a hard convention: without it a
        # workflow inherits the default GITHUB_TOKEN scope.
        for name, text in workflows():
            with self.subTest(workflow=name):
                parsed = yaml.safe_load(text)
                self.assertIn(
                    'permissions', parsed,
                    '%s has no top-level permissions block' % name)


if __name__ == '__main__':
    unittest.main()

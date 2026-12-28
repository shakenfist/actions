#!/usr/bin/env python3
# Copyright 2026 Michael Still and contributors

"""Run review-delivery-mode's script for real.

The answer that costs something is "artifact" given wrongly: the review
is rendered, paid for, staged where nothing reads it, and the job goes
green, which is the exact failure the publisher was built to end. So
every test here says which way an uncertainty must fall, and the ones
that matter most are the refusals -- a stub that watches another
workflow, a stub that names this one only in a comment, and a name
differing from ours by a single capital letter.
"""

import base64
import json
import os
import subprocess
import sys
import tempfile
import unittest
import urllib.parse

from tests.helpers import REPO_ROOT


SCRIPT = os.path.join(REPO_ROOT, 'tools', 'review-delivery-mode.py')
ACTION = os.path.join(REPO_ROOT, 'review-delivery-mode', 'action.yml')

REPO = 'shakenfist/example'
BRANCH = 'develop'
STUB_PATH = '.github/workflows/pr-review-publish.yml'
CI_WORKFLOW = 'Functional tests'

# The stub as the template ships it, trimmed to the parts the probe
# reads, and carrying the comment that names another workflow -- which
# is in the real template and is exactly what a careless search for the
# workflow's name would match.
STUB = """\
# Posts the review a pull request's CI run staged as a "pr-review-bundle"
# artifact.
name: Publish the automated review

on:
  workflow_run:
    # The `name:` of this repository's CI workflow, written literally.
    # 'Functional lanes' is a different workflow and is not the one that
    # stages a review.
    workflows: ['%s']
    types: [completed]
  workflow_dispatch:
"""


FAKE_GH = """\
import json, os, sys

args = sys.argv[1:]
with open(os.environ['FAKE_GH_LOG'], 'a') as f:
    f.write(' '.join(args) + '\\n')
with open(os.environ['FAKE_GH_RESPONSES']) as f:
    responses = json.load(f)
if len(args) != 4 or args[:3] != ['api', '--method', 'GET'] or args[3] not in responses:
    sys.stderr.write('fake gh: nothing to answer %r with\\n' % args)
    sys.exit(99)
response = responses[args[3]]
sys.stdout.write(response['stdout'] if 'stdout' in response else json.dumps(response['body']))
if response['status'] != 200:
    sys.stderr.write(response['stderr'] if 'stderr' in response
                     else 'gh: %s (HTTP %d)\\n' % (response['body'].get('message'), response['status']))
    sys.exit(1)
"""


def ok(body):
    return {'status': 200, 'body': body}


def error(status, message):
    return {'status': status, 'body': {'message': message, 'status': str(status)}}


def contents_path(repo=REPO, branch=BRANCH):
    return 'repos/%s/contents/%s?ref=%s' % (repo, STUB_PATH, urllib.parse.quote(branch, safe=''))


def workflows_path(repo=REPO):
    return 'repos/%s/actions/workflows?per_page=100' % repo


class GitHub:
    """What the stub gh answers with: a repository, its publisher stub and its workflow list."""

    def __init__(self, default=BRANCH):
        self.default = default
        self.responses = {'repos/%s' % REPO: ok({'default_branch': default})}
        self.listed(STUB_PATH, 'active')

    def stub(self, source):
        """The publisher stub's source as the default branch has it."""
        raw = base64.b64encode(source.encode('utf-8')).decode('ascii')
        # Wrapped as the contents API really wraps it, rather than as one
        # unbroken line, so b64decode's tolerance of newlines is exercised.
        encoded = '\n'.join(raw[at:at + 60] for at in range(0, len(raw), 60)) + '\n'
        self.responses[contents_path(branch=self.default)] = ok({'content': encoded, 'encoding': 'base64'})
        return self

    def watching(self, *names):
        """A template stub whose trigger names these workflows."""
        return self.stub(STUB % "', '".join(names))

    def no_stub(self):
        self.responses[contents_path(branch=self.default)] = error(404, 'Not Found')
        return self

    def listed(self, path, state):
        """What the workflow listing says about a workflow."""
        self.responses[workflows_path()] = ok(
            {'workflows': [{'path': '.github/workflows/functional-tests.yml', 'state': 'active'},
                           {'path': path, 'state': state}]})
        return self

    def unlisted(self):
        self.responses[workflows_path()] = ok(
            {'workflows': [{'path': '.github/workflows/functional-tests.yml', 'state': 'active'}]})
        return self

    def answers(self, path, response):
        self.responses[path] = response
        return self


class Result:
    """What one run of the script did."""

    def __init__(self, returncode, stdout, gh_calls, outputs, summary):
        self.returncode = returncode
        self.stdout = stdout
        self.gh_calls = gh_calls
        self.outputs = outputs
        self.summary = summary

    @property
    def delivery(self):
        return self.outputs.get('delivery')

    def warnings(self):
        return [line[len('::warning::'):] for line in self.stdout.splitlines() if line.startswith('::warning::')]

    def asked(self, path):
        return 'api --method GET %s' % path in self.gh_calls


def run_script(github=None, ci_workflow=CI_WORKFLOW, env=None):
    """Run the script with a stub gh on PATH."""
    with tempfile.TemporaryDirectory() as tmp:
        gh = os.path.join(tmp, 'gh')
        with open(gh, 'w') as f:
            f.write('#!%s\n%s' % (sys.executable, FAKE_GH))
        os.chmod(gh, 0o755)
        answers = os.path.join(tmp, 'responses.json')
        with open(answers, 'w') as f:
            json.dump(github.responses if github else {}, f)
        for name in ('gh-log', 'summary', 'output'):
            open(os.path.join(tmp, name), 'w').close()
        run_env = {k: v for k, v in os.environ.items() if not k.startswith('GITHUB_') and k != 'GH_TOKEN'}
        run_env.update(
            CI_WORKFLOW=ci_workflow, GITHUB_REPOSITORY=REPO, GH_TOKEN='x',
            GITHUB_OUTPUT=os.path.join(tmp, 'output'), GITHUB_STEP_SUMMARY=os.path.join(tmp, 'summary'),
            FAKE_GH_RESPONSES=answers, FAKE_GH_LOG=os.path.join(tmp, 'gh-log'),
            PATH='%s:%s' % (tmp, os.environ['PATH']))
        run_env.update(env or {})
        # A script that loops forever fails its test rather than hanging
        # the suite.
        result = subprocess.run(
            [sys.executable, '-I', SCRIPT], env=run_env, check=False, timeout=60,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)

        def read(name):
            with open(os.path.join(tmp, name)) as f:
                return f.read()

        outputs = dict(line.split('=', 1) for line in read('output').splitlines() if '=' in line)
        return Result(result.returncode, result.stdout, read('gh-log').splitlines(), outputs, read('summary'))


class DeliveryModeTestCase(unittest.TestCase):
    def assertStages(self, result):
        """The review is handed to a publisher."""
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual(result.delivery, 'artifact', result.stdout)

    def assertPostsItself(self, result, because=None):
        """The reviewer posts the review itself, as it does today."""
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual(result.delivery, 'inline', result.stdout)
        if because is not None:
            self.assertIn(because, result.stdout)


class TestPublisherLive(DeliveryModeTestCase):
    def test_a_stub_watching_this_workflow_stages_the_review(self):
        result = run_script(GitHub().watching(CI_WORKFLOW))
        self.assertStages(result)
        self.assertEqual(result.warnings(), [])

    def test_the_stub_is_read_from_the_default_branch(self):
        # Named 'trunk' rather than 'main' on purpose: a probe that
        # reached for a hardcoded 'main' would pass this test if the
        # fixture agreed with the mistake.
        result = run_script(GitHub(default='trunk').watching(CI_WORKFLOW))
        self.assertStages(result)
        self.assertTrue(result.asked(contents_path(branch='trunk')), result.gh_calls)

    def test_the_ref_is_encoded_into_the_contents_url(self):
        # git permits '&' in a branch name, and an unencoded one would
        # truncate the query string and read the stub from `try` instead.
        result = run_script(GitHub(default='try&main').watching(CI_WORKFLOW))
        self.assertStages(result)
        self.assertTrue(result.asked(contents_path(branch='try&main')), result.gh_calls)

    def test_a_stub_watching_several_workflows_stages_when_ours_is_one(self):
        result = run_script(GitHub().watching('Sanity checks', CI_WORKFLOW, 'CI'))
        self.assertStages(result)

    def test_a_trigger_written_as_a_block_sequence_is_read(self):
        source = STUB.replace("    workflows: ['%s']", "    workflows:\n      - '%s'\n      - 'CI'")
        result = run_script(GitHub().stub(source % CI_WORKFLOW))
        self.assertStages(result)

    def test_a_block_sequence_at_the_key_s_own_column_is_read(self):
        # YAML allows the dash in the key's column, and `workflows:` is
        # the one line each adopter hand-edits, so it is written in
        # whichever style that adopter writes sequences in.
        source = STUB.replace("    workflows: ['%s']", "    workflows:\n    - '%s'\n    - 'CI'")
        result = run_script(GitHub().stub(source % CI_WORKFLOW))
        self.assertStages(result)

    def test_a_trigger_written_without_quotes_is_read(self):
        source = STUB.replace("['%s']", '[%s]')
        result = run_script(GitHub().stub(source % CI_WORKFLOW))
        self.assertStages(result)

    def test_an_apostrophe_does_not_swallow_the_comment_after_it(self):
        # Quote tracking treated the apostrophe in an unquoted scalar as
        # opening a quote that never closed, so everything after it on the
        # line -- its comment included -- was read as part of the name.
        source = STUB.replace("['%s']", "%s  # the name of our CI workflow")
        result = run_script(GitHub().stub(source % "Mikal's CI"), ci_workflow="Mikal's CI")
        self.assertStages(result)

    def test_an_escaped_apostrophe_in_a_name_is_read(self):
        # YAML's own escape inside a single-quoted scalar, which would
        # otherwise be compared to the real name two apostrophes long.
        source = STUB.replace("['%s']", "['Mikal''%ss CI']")
        result = run_script(GitHub().stub(source % ''), ci_workflow="Mikal's CI")
        self.assertStages(result)

    def test_a_publisher_missing_from_the_workflow_listing_still_stages(self):
        # The listing lags a stub that has just landed, and that must not
        # cost the first review after it merges.
        result = run_script(GitHub().unlisted().watching(CI_WORKFLOW))
        self.assertStages(result)

    def test_a_workflow_listing_the_token_cannot_read_still_stages(self):
        # The reviewer's job is not granted actions: read, and asking its
        # caller for one more scope would fail the call everywhere.
        github = GitHub().watching(CI_WORKFLOW).answers(workflows_path(), error(403, 'Forbidden'))
        result = run_script(github)
        self.assertStages(result)


class TestNoPublisher(DeliveryModeTestCase):
    def test_a_repository_with_no_stub_posts_inline(self):
        result = run_script(GitHub().no_stub())
        self.assertPostsItself(result, because='carries no %s' % STUB_PATH)

    def test_a_repository_with_no_stub_is_not_warned_about(self):
        # Every adopter looks like this until the rollout reaches it, and
        # its reviews are posting perfectly well.
        self.assertEqual(run_script(GitHub().no_stub()).warnings(), [])


class TestNotAPublisherStub(DeliveryModeTestCase):
    """The stub path occupied by something else, which is this repository's own case."""

    def test_a_file_with_no_workflow_run_trigger_is_not_a_stub(self):
        # shakenfist/actions keeps the reusable publisher the stubs call
        # at this very path, and it is `on: workflow_call`. Reporting that
        # as a stub naming no workflows is wrong about what the file is.
        source = 'name: Publish the automated review\non:\n  workflow_call:\n    inputs:\n      run_id:\n'
        result = run_script(GitHub().stub(source))
        self.assertPostsItself(result, because='carries no workflow_run trigger')
        self.assertEqual(result.warnings(), [])

    def test_a_workflows_key_outside_the_trigger_is_not_read(self):
        # The dangerous direction: an input of that name, written above
        # the trigger, staged a review for a publisher whose trigger
        # watches something else entirely.
        source = ("name: Publish the automated review\non:\n  workflow_dispatch:\n    inputs:\n"
                  "      workflows: ['%s']\n  workflow_run:\n"
                  "    workflows: ['Functional lanes']\n    types: [completed]\n")
        result = run_script(GitHub().stub(source % CI_WORKFLOW))
        self.assertPostsItself(result, because='watches "Functional lanes"')


class TestPublisherWouldNotFire(DeliveryModeTestCase):
    """A stub that is present and does nothing, which reads from here exactly like one that works."""

    def test_a_stub_watching_another_workflow_posts_inline(self):
        result = run_script(GitHub().watching('Functional lanes'))
        self.assertPostsItself(result, because='watches "Functional lanes", not "%s"' % CI_WORKFLOW)

    def test_a_stub_whose_name_differs_only_in_case_posts_inline(self):
        # instar's CI workflow is 'Functional Tests' and the template
        # ships 'Functional tests'. workflow_run matches the name
        # exactly, so this stub never fires.
        result = run_script(GitHub().watching('Functional tests'), ci_workflow='Functional Tests')
        self.assertPostsItself(result, because='not "Functional Tests"')

    def test_a_stub_watching_another_workflow_is_warned_about(self):
        result = run_script(GitHub().watching('Functional lanes'))
        self.assertEqual(len(result.warnings()), 1, result.stdout)

    def test_a_workflow_named_only_in_a_comment_does_not_count(self):
        # The template's own comment names 'Functional lanes' to say it is
        # not the one that stages a review. A probe that searched the file
        # for the caller's name would stage for it and publish nothing.
        result = run_script(GitHub().watching('CI'), ci_workflow='Functional lanes')
        self.assertPostsItself(result, because='not "Functional lanes"')

    def test_a_trailing_comment_is_not_read_as_part_of_a_name(self):
        # Exact matching makes a mangled name an inline either way, so
        # what this pins is the reason: the job summary and the warning
        # name the workflow the publisher really watches, which is what
        # somebody debugging a review that stopped arriving reads first.
        source = STUB.replace("    workflows: ['%s']",
                              "    workflows:\n      - 'CI'  # and '%s'")
        result = run_script(GitHub().stub(source % CI_WORKFLOW))
        self.assertPostsItself(result, because='watches "CI", not "%s"' % CI_WORKFLOW)

    def test_a_commented_out_trigger_does_not_count(self):
        source = STUB.replace("    workflows: ['%s']", "    # workflows: ['%s']\n    workflows: []")
        result = run_script(GitHub().stub(source % CI_WORKFLOW))
        self.assertPostsItself(result, because='names no workflows')

    def test_a_disabled_publisher_posts_inline(self):
        github = GitHub().watching(CI_WORKFLOW).listed(STUB_PATH, 'disabled_manually')
        result = run_script(github)
        self.assertPostsItself(result, because='disabled_manually')
        self.assertEqual(len(result.warnings()), 1, result.stdout)

    def test_a_trigger_with_no_workflows_key_posts_inline(self):
        # A trigger that is there and names nothing is a misconfigured
        # stub, which is warned about -- unlike a file carrying no
        # trigger at all, which is not a stub and is silent.
        source = STUB.replace("    workflows: ['%s']\n", '')
        result = run_script(GitHub().stub(source))
        self.assertPostsItself(result, because='names no workflows')
        self.assertEqual(len(result.warnings()), 1, result.stdout)

    def test_an_unterminated_flow_sequence_posts_inline(self):
        source = STUB.replace("['%s']", "['%s'")
        result = run_script(GitHub().stub(source % CI_WORKFLOW))
        self.assertPostsItself(result, because='names no workflows')


class TestGitHubCannotBeAsked(DeliveryModeTestCase):
    def test_an_unreadable_repository_posts_inline(self):
        github = GitHub().watching(CI_WORKFLOW).answers('repos/%s' % REPO, error(500, 'Server Error'))
        result = run_script(github)
        self.assertPostsItself(result, because='GitHub could not be asked')
        self.assertEqual(len(result.warnings()), 1, result.stdout)

    def test_an_unreadable_stub_posts_inline(self):
        github = GitHub().watching(CI_WORKFLOW).answers(contents_path(), error(500, 'Server Error'))
        result = run_script(github)
        self.assertPostsItself(result, because='GitHub could not be asked')

    def test_a_repository_naming_no_default_branch_posts_inline(self):
        github = GitHub().watching(CI_WORKFLOW).answers('repos/%s' % REPO, ok({}))
        self.assertPostsItself(run_script(github), because='names no default branch')

    def test_a_missing_gh_posts_inline(self):
        result = run_script(GitHub().watching(CI_WORKFLOW), env={'PATH': '/nonexistent'})
        self.assertPostsItself(result, because='GitHub could not be asked')

    def test_an_unset_repository_posts_inline(self):
        result = run_script(GitHub().watching(CI_WORKFLOW), env={'GITHUB_REPOSITORY': ''})
        self.assertPostsItself(result, because='GITHUB_REPOSITORY is unset')

    def test_an_unnamed_calling_workflow_posts_inline(self):
        result = run_script(GitHub().watching(CI_WORKFLOW), ci_workflow='')
        self.assertPostsItself(result, because='the name of the calling workflow is unknown')


class TestReporting(DeliveryModeTestCase):
    def test_the_job_summary_says_who_posts(self):
        self.assertIn('the publisher posts it', run_script(GitHub().watching(CI_WORKFLOW)).summary)
        self.assertIn('the reviewer posts it itself', run_script(GitHub().no_stub()).summary)

    def test_nothing_fails_the_job(self):
        # Every refusal here is "post it the way you always did", which is
        # not a failure and must never stop a review being produced.
        for github in (GitHub().no_stub(), GitHub().watching('Functional lanes'),
                       GitHub().answers('repos/%s' % REPO, error(500, 'Server Error'))):
            self.assertEqual(run_script(github).returncode, 0)

    def test_the_action_hands_the_workflow_name_to_the_script(self):
        # Which workflow name the caller passes is pinned where the
        # caller is, in tests/test_workflow_references.py; this is only
        # that the action carries it through to the script it names.
        with open(ACTION) as f:
            self.assertIn('CI_WORKFLOW: ${{ inputs.ci-workflow }}', f.read())

    def test_the_action_runs_the_script_isolated_from_its_own_path(self):
        # A workflow_call job runs in the caller's checkout, so a script
        # named relatively would be looked for in the adopter. -I is for
        # the shared claude-code pool, whose home directory any other job
        # on it can write: user site-packages and PYTHONPATH would
        # otherwise shadow what this imports.
        with open(ACTION) as f:
            self.assertIn('python3 -I "${GITHUB_ACTION_PATH}/../tools/review-delivery-mode.py"',
                          f.read())


if __name__ == '__main__':
    unittest.main()

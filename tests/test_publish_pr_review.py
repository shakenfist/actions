#!/usr/bin/env python3

"""Tests for how publish-pr-review.sh turns a staged bundle into a post.

The publisher is a trust boundary: the manifest it reads was written by
a workflow definition a contributor's branch can influence, while the
job running it holds a token that may write. What is pinned here is
what it does with such a manifest, by running the shipped script
against a stub gh and recording every call it made and everything it
sent -- not by searching the script's text, which a reworded check
would pass while still posting.

Three things are asserted on nearly every case, because a publisher
that refuses loudly and posts anyway is worse than one that posts: the
exit status, that nothing reached the pull request, and the heading the
job summary carries. The summary is the only thing a human sees, and a
green run that posted nothing is the failure this script replaces.
"""

import json
import os
import stat
import subprocess
import tempfile
import textwrap
import unittest

from tests.helpers import REPO_ROOT


SCRIPT = os.path.join(REPO_ROOT, 'tools', 'publish-pr-review.sh')

REPOSITORY = 'shakenfist/example'
PR_NUMBER = 7
HEAD_SHA = 'c0ffeec0ffeec0ffeec0ffeec0ffeec0ffeec0ff'
OLDER_SHA = 'dec0dedec0dedec0dedec0dedec0dedec0dedec0'
FOREIGN_SHA = 'ba5eba11ba5eba11ba5eba11ba5eba11ba5eba11'

# A body no rendering path would refuse: prose, and no mention at all.
BODY = 'The reviewer found one thing worth saying about this change.\n'

# Headings the script writes to GITHUB_STEP_SUMMARY, one per path it can
# take. Pinned because the summary is the only record of which path a
# green run took.
NOTHING_HEADING = '### :robot: No review to publish'
REFUSED_HEADING = '### :robot: Review bundle refused'
REVIEW_HEADING = '### :robot: Review published'
COMMENT_HEADING = '### :robot: Review comment published'
ALREADY_HEADING = '### :robot: Review comment already posted'

# The byte bound the script enforces on a body.
MAX_BODY_BYTES = 65536

# Answers the five calls the publisher can make, logging each one first
# so a run that stopped early shows where. The reviews POST is read from
# stdin, which is where the script puts it and is the only way to see
# what it asked GitHub to record.
#   FAKE_GH_HEAD             the pull request's current head sha.
#   FAKE_GH_COMMITS          its commits, newline separated.
#   FAKE_GH_COMMENT_BODIES   bodies the comments query returns.
#   FAKE_GH_REVIEW_LINES     'login sha' lines the reviews query
#       returns, which is what the publisher's filter reads.
#   FAKE_GH_REVIEWS_FAIL     fails the already-reviewed query.
#   FAKE_GH_PR_FAIL, FAKE_GH_COMMITS_FAIL, FAKE_GH_REVIEW_FAIL,
#   FAKE_GH_COMMENTS_FAIL, FAKE_GH_COMMENT_FAIL   fail that call.
#   FAKE_GH_REVIEW_POSTED, FAKE_GH_COMMENT_POSTED   files the posted
#       review JSON and comment body are written to, so their absence
#       is how a test says nothing was posted.
FAKE_GH = textwrap.dedent('''\
    #!/bin/bash
    echo "gh $*" >> "${FAKE_GH_LOG}"

    if [ "$1" = 'api' ]; then
        # The path is the first argument that is neither a flag nor the
        # value of one: --jq, --method and --input all take a value.
        api_path=''
        method='GET'
        prev=''
        for arg in "$@"; do
            if [ "${prev}" = '--method' ]; then
                method="${arg}"
            fi
            case "${arg}" in
                api|-*) ;;
                *)
                    case "${prev}" in
                        --jq|--method|--input) ;;
                        *) [ -n "${api_path}" ] || api_path="${arg}" ;;
                    esac
                    ;;
            esac
            prev="${arg}"
        done
        case "${api_path}" in
            */commits)
                if [ -n "${FAKE_GH_COMMITS_FAIL:-}" ]; then
                    echo 'gh: Server Error (HTTP 500)' >&2
                    exit 1
                fi
                if [ -n "${FAKE_GH_COMMITS:-}" ]; then
                    printf '%s\\n' "${FAKE_GH_COMMITS}"
                fi
                exit 0 ;;
            */reviews)
                if [ "${method}" != 'POST' ]; then
                    if [ -n "${FAKE_GH_REVIEWS_FAIL:-}" ]; then
                        echo 'gh: Server Error (HTTP 500)' >&2
                        exit 1
                    fi
                    if [ -n "${FAKE_GH_REVIEW_LINES:-}" ]; then
                        printf '%s\\n' "${FAKE_GH_REVIEW_LINES}"
                    fi
                    exit 0
                fi
                if [ -n "${FAKE_GH_REVIEW_FAIL:-}" ]; then
                    cat > /dev/null
                    echo 'gh: Unprocessable Entity (HTTP 422)' >&2
                    exit 1
                fi
                cat >> "${FAKE_GH_REVIEW_POSTED}"
                exit 0 ;;
            *)
                if [ -n "${FAKE_GH_PR_FAIL:-}" ]; then
                    echo 'gh: Not Found (HTTP 404)' >&2
                    exit 1
                fi
                printf '%s\\n' "${FAKE_GH_HEAD:-}"
                exit 0 ;;
        esac
    fi

    case "$1 $2" in
        'pr view')
            if [ -n "${FAKE_GH_COMMENTS_FAIL:-}" ]; then
                echo 'gh: Server Error (HTTP 500)' >&2
                exit 1
            fi
            if [ -n "${FAKE_GH_COMMENT_BODIES:-}" ]; then
                printf '%s\\n' "${FAKE_GH_COMMENT_BODIES}"
            fi
            exit 0 ;;
        'pr comment')
            body_file=''
            prev=''
            for arg in "$@"; do
                case "${prev}" in
                    --body-file) body_file="${arg}" ;;
                esac
                prev="${arg}"
            done
            if [ -n "${FAKE_GH_COMMENT_FAIL:-}" ]; then
                echo 'gh: Unprocessable Entity (HTTP 422)' >&2
                exit 1
            fi
            cat "${body_file}" >> "${FAKE_GH_COMMENT_POSTED}"
            exit 0 ;;
    esac
    exit 0
    ''')


def write_executable(path, content):
    with open(path, 'w') as f:
        f.write(content)
    os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)


def read_if_present(path):
    try:
        with open(path) as f:
            return f.read()
    except FileNotFoundError:
        return None


class PublisherRun:
    """What one run of the publisher did, as the stubs recorded it."""

    def __init__(self, completed, gh_log, summary, review, comment):
        self.returncode = completed.returncode
        self.stdout = completed.stdout
        self.stderr = completed.stderr
        self.summary = summary or ''
        self.calls = [line for line in (gh_log or '').splitlines() if line]
        self.review = json.loads(review) if review else None
        self.comment = comment

    def calls_matching(self, fragment):
        return [call for call in self.calls if fragment in call]

    def describe(self):
        return ('exit %d\nstdout:\n%s\nstderr:\n%s\ngh calls:\n%s\nsummary:\n%s'
                % (self.returncode, self.stdout, self.stderr,
                   '\n'.join(self.calls) or '(none)', self.summary))


class PublisherTestCase(unittest.TestCase):
    """Runs the shipped script against a stub gh and a bundle on disk.

    The script is run from its place in the tree rather than a copy,
    because it resolves the mention guard relative to its own directory
    and the real guard is part of what is under test.
    """

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = self.tmp.name
        self.bin_dir = os.path.join(self.root, 'bin')
        os.mkdir(self.bin_dir)
        write_executable(os.path.join(self.bin_dir, 'gh'), FAKE_GH)
        self.bundle_dir = os.path.join(self.root, 'bundle')
        os.mkdir(self.bundle_dir)
        self.gh_log = os.path.join(self.root, 'gh.log')
        self.summary = os.path.join(self.root, 'summary.md')
        self.review_posted = os.path.join(self.root, 'posted-review.json')
        self.comment_posted = os.path.join(self.root, 'posted-comment.md')

    def stage(self, kind='review', body=BODY, body_name='body.md',
              manifest_text=None, **overrides):
        """Write a bundle and return its directory.

        overrides replace or, with a value of None, drop a manifest
        field. manifest_text writes the manifest verbatim instead.
        """
        if body is not None:
            with open(os.path.join(self.bundle_dir, body_name), 'w') as f:
                f.write(body)
        manifest = {
            'schema': 1,
            'kind': kind,
            'repository': REPOSITORY,
            'pr_number': PR_NUMBER,
            'head_sha': HEAD_SHA,
            'body_file': body_name,
        }
        for key, value in overrides.items():
            if value is None:
                manifest.pop(key, None)
            else:
                manifest[key] = value
        with open(os.path.join(self.bundle_dir, 'bundle.json'), 'w') as f:
            f.write(manifest_text if manifest_text is not None
                    else json.dumps(manifest, indent=2) + '\n')
        return self.bundle_dir

    def environment(self, **overrides):
        env = dict(os.environ)
        env.pop('BUNDLE_DIR', None)
        env.update({
            'PATH': self.bin_dir + os.pathsep + env.get('PATH', ''),
            'FAKE_GH_LOG': self.gh_log,
            'FAKE_GH_HEAD': HEAD_SHA,
            'FAKE_GH_COMMITS': HEAD_SHA,
            'FAKE_GH_REVIEW_POSTED': self.review_posted,
            'FAKE_GH_COMMENT_POSTED': self.comment_posted,
            'GH_TOKEN': 'a-token-that-may-write',
            'GITHUB_REPOSITORY': REPOSITORY,
            'GITHUB_STEP_SUMMARY': self.summary,
            'EVENT_HEAD_SHA': '',
        })
        for key, value in overrides.items():
            if value is None:
                env.pop(key, None)
            else:
                env[key] = value
        return env

    def publish(self, *args, **overrides):
        completed = subprocess.run(
            ['bash', SCRIPT, *args], cwd=self.root,
            env=self.environment(**overrides), stdin=subprocess.DEVNULL,
            capture_output=True, text=True, timeout=120)
        return PublisherRun(
            completed, read_if_present(self.gh_log),
            read_if_present(self.summary),
            read_if_present(self.review_posted),
            read_if_present(self.comment_posted))

    def assertPostedNothing(self, run):
        # Asking whether a review is already there is not posting one,
        # so this reads the calls that send rather than every call that
        # names the endpoint.
        self.assertIsNone(run.review, run.describe())
        self.assertIsNone(run.comment, run.describe())
        self.assertEqual(run.calls_matching('--method POST'), [],
                         run.describe())
        self.assertEqual(run.calls_matching('pr comment'), [], run.describe())

    def assertRefused(self, run, *fragments):
        self.assertEqual(run.returncode, 1, run.describe())
        self.assertIn(REFUSED_HEADING, run.summary, run.describe())
        self.assertIn('Nothing was posted to the pull request.', run.summary)
        self.assertPostedNothing(run)
        for fragment in fragments:
            self.assertIn(fragment, run.stderr + run.summary, run.describe())


class PostingTest(PublisherTestCase):
    """The two bundles that reach a pull request, and what they send."""

    def test_a_review_bundle_posts_a_review_and_no_comment(self):
        run = self.publish(self.stage('review'))

        self.assertEqual(run.returncode, 0, run.describe())
        posts = run.calls_matching(
            'repos/%s/pulls/%d/reviews --method POST' % (REPOSITORY, PR_NUMBER))
        self.assertEqual(len(posts), 1, run.describe())
        self.assertEqual(run.calls_matching('pr comment'), [], run.describe())
        self.assertIsNone(run.comment, run.describe())
        self.assertEqual(run.review['event'], 'COMMENT')
        self.assertEqual(run.review['body'], BODY)
        self.assertIn(REVIEW_HEADING, run.summary)

    def test_the_posted_review_names_the_commit_the_manifest_recorded(self):
        """The already-reviewed gate keys on commit_id, so a wrong one blinds it.

        gh pr review would stamp the head as it is when this job runs,
        which is a commit nothing has read; the endpoint is used so the
        bundle's own sha is what GitHub records.
        """
        run = self.publish(self.stage('review', head_sha=OLDER_SHA),
                           FAKE_GH_COMMITS='\n'.join([HEAD_SHA, OLDER_SHA]))

        self.assertEqual(run.returncode, 0, run.describe())
        self.assertEqual(run.review['commit_id'], OLDER_SHA, run.describe())

    def test_an_unknown_head_posts_a_review_with_no_commit_id_at_all(self):
        """An empty commit_id is not the same ask: it would be rejected."""
        run = self.publish(self.stage('review', head_sha=''))

        self.assertEqual(run.returncode, 0, run.describe())
        self.assertNotIn('commit_id', run.review, run.describe())
        self.assertEqual(run.review['body'], BODY)

    def test_a_comment_bundle_posts_a_comment_and_no_review(self):
        run = self.publish(self.stage('comment'))

        self.assertEqual(run.returncode, 0, run.describe())
        self.assertEqual(run.comment, BODY, run.describe())
        self.assertIsNone(run.review, run.describe())
        self.assertEqual(run.calls_matching('/reviews'), [], run.describe())
        self.assertIn('--repo %s' % REPOSITORY, '\n'.join(run.calls_matching('pr comment')))
        self.assertIn(COMMENT_HEADING, run.summary)

    def test_a_review_that_cannot_be_posted_refuses(self):
        run = self.publish(self.stage('review'), FAKE_GH_REVIEW_FAIL='1')

        self.assertEqual(run.returncode, 1, run.describe())
        self.assertIn(REFUSED_HEADING, run.summary)
        self.assertIn('The review could not be posted', run.stderr)

    def test_a_comment_that_cannot_be_posted_refuses(self):
        run = self.publish(self.stage('comment'), FAKE_GH_COMMENT_FAIL='1')

        self.assertEqual(run.returncode, 1, run.describe())
        self.assertIn(REFUSED_HEADING, run.summary)
        self.assertIn('The comment could not be posted', run.stderr)


class NothingToPublishTest(PublisherTestCase):
    """The three silent paths, which finish green and must say so.

    Most runs stage no bundle, so these are the common case. Each one
    writes to the job summary because a green job that posted nothing
    is otherwise indistinguishable from one that failed to.
    """

    def test_no_bundle_directory_named(self):
        run = self.publish(BUNDLE_DIR=None)

        self.assertEqual(run.returncode, 0, run.describe())
        self.assertIn(NOTHING_HEADING, run.summary)
        self.assertIn('No bundle directory was named', run.summary)
        self.assertEqual(run.calls, [], run.describe())
        self.assertPostedNothing(run)

    def test_the_named_directory_does_not_exist(self):
        absent = os.path.join(self.root, 'not-downloaded')
        run = self.publish(absent)

        self.assertEqual(run.returncode, 0, run.describe())
        self.assertIn(NOTHING_HEADING, run.summary)
        self.assertIn(absent, run.summary)
        self.assertEqual(run.calls, [], run.describe())
        self.assertPostedNothing(run)

    def test_the_directory_holds_no_manifest(self):
        with open(os.path.join(self.bundle_dir, 'body.md'), 'w') as f:
            f.write(BODY)
        run = self.publish(self.bundle_dir)

        self.assertEqual(run.returncode, 0, run.describe())
        self.assertIn(NOTHING_HEADING, run.summary)
        self.assertIn('holds no bundle.json', run.summary)
        self.assertEqual(run.calls, [], run.describe())
        self.assertPostedNothing(run)

    def test_the_bundle_directory_may_come_from_the_environment(self):
        run = self.publish(BUNDLE_DIR=self.stage('comment'))

        self.assertEqual(run.returncode, 0, run.describe())
        self.assertEqual(run.comment, BODY, run.describe())


class ManifestRefusalTest(PublisherTestCase):
    """A manifest a fork's workflow definition could have written.

    Each of these posts nothing and exits non-zero: the bundle outlives
    the run as an artifact, so a refusal loses a post and nothing else.
    """

    def test_a_manifest_naming_another_repository(self):
        run = self.publish(self.stage('review', repository='someone/else'))

        self.assertRefused(run, "names repository 'someone/else'")
        self.assertEqual(run.calls, [], run.describe())

    def test_an_unknown_schema(self):
        run = self.publish(self.stage('review', schema=2))

        self.assertRefused(run, "declares schema '2'")

    def test_an_unknown_kind(self):
        run = self.publish(self.stage(kind='approval'))

        self.assertRefused(run, "declares kind 'approval'")

    def test_a_manifest_that_is_not_json(self):
        run = self.publish(self.stage('review', manifest_text='{not json\n'))

        self.assertRefused(run, 'is not readable JSON')

    def test_the_repository_is_not_set(self):
        run = self.publish(self.stage('review'), GITHUB_REPOSITORY=None)

        self.assertRefused(run, 'GITHUB_REPOSITORY is not set')

    def test_a_pull_request_number_that_is_not_a_positive_integer(self):
        for value in ('0', '-3', 'seven', '7; rm -rf .', '', '1.5'):
            with self.subTest(pr_number=value):
                # stage() rewrites the bundle, so each value is refused
                # on its own manifest rather than the previous one's.
                run = self.publish(self.stage('review', pr_number=value))
                self.assertRefused(run, 'is not a pull request number')

    def test_a_manifest_that_is_json_but_not_an_object(self):
        # Every field is read into a plain assignment under errexit, so
        # without this the script dies on jq's own 'cannot index' error
        # with nothing in the summary saying which path it took.
        run = self.publish(self.stage('review', manifest_text='[1, 2]'))

        self.assertRefused(run, 'not an object')

    def test_a_head_sha_that_is_not_hexadecimal(self):
        run = self.publish(self.stage('review', head_sha='not-a-sha'))

        self.assertRefused(run, 'not the hexadecimal of a commit')

    def test_a_head_sha_carrying_a_newline_is_refused(self):
        # grep -F reads a newline as a pattern separator, so a value
        # carrying one is several patterns and any of them matching
        # answers for the whole: a junk line paired with a real commit
        # of the pull request would otherwise satisfy the membership
        # test and post a review against a sha nobody reviewed.
        run = self.publish(self.stage(
            'review', head_sha='deadbeefdeadbeef\n%s' % HEAD_SHA))

        self.assertRefused(run, 'not the hexadecimal of a commit')
        self.assertPostedNothing(run)

    def test_a_marker_carrying_a_newline_is_refused(self):
        run = self.publish(self.stage(
            'comment', marker='x\nAutomated review'))

        self.assertRefused(run, 'carrying a newline')
        self.assertPostedNothing(run)

    def test_no_body_file_field(self):
        run = self.publish(self.stage('review', body_file=None))

        self.assertRefused(run, 'names no body file')


class BodyRefusalTest(PublisherTestCase):
    """The body is named by a path, so the path is checked, not trusted."""

    def test_a_body_path_leaving_the_bundle_with_a_parent_reference(self):
        outside = os.path.join(self.root, 'outside.md')
        with open(outside, 'w') as f:
            f.write('A body the bundle does not own.\n')
        run = self.publish(self.stage('review', body_file='../outside.md'))

        self.assertRefused(run, 'resolves outside the bundle directory')

    def test_a_body_path_leaving_the_bundle_through_a_symlink(self):
        outside = os.path.join(self.root, 'outside.md')
        with open(outside, 'w') as f:
            f.write('A body the bundle does not own.\n')
        link = os.path.join(self.bundle_dir, 'body.md')
        os.symlink(outside, link)
        run = self.publish(self.stage('review', body=None))

        self.assertRefused(run, 'resolves outside the bundle directory')

    def test_a_body_file_that_is_not_in_the_bundle(self):
        run = self.publish(self.stage('review', body=None,
                                      body_file='missing.md'))

        self.assertRefused(run, 'is not a file in the bundle')

    def test_a_body_file_naming_an_absolute_path(self):
        """An absolute name reads under the bundle, not from the host.

        realpath joins it to the bundle directory, so /etc/passwd reads
        as <bundle>/etc/passwd: the containment test passes and the
        refusal comes from there being no such file in the bundle. That
        the host's own copy is never opened is the property worth
        pinning, since the manifest comes from a fork's workflow.
        """
        run = self.publish(self.stage('review', body=None,
                                      body_file='/etc/passwd'))

        self.assertRefused(run, 'is not a file in the bundle')
        self.assertNotIn('root:', run.stdout + run.stderr + run.summary)

    def test_an_empty_body(self):
        run = self.publish(self.stage('review', body=''))

        self.assertRefused(run, 'is empty, so there is nothing to post')

    def test_a_body_past_what_github_accepts(self):
        run = self.publish(self.stage('review', body='x' * (MAX_BODY_BYTES + 1)))

        self.assertRefused(run, '%d bytes' % (MAX_BODY_BYTES + 1),
                           'past the %d' % MAX_BODY_BYTES)

    def test_a_body_at_the_limit_is_posted(self):
        """The bound is inclusive, so the largest body GitHub takes goes."""
        run = self.publish(self.stage('review', body='x' * MAX_BODY_BYTES))

        self.assertEqual(run.returncode, 0, run.describe())
        self.assertEqual(len(run.review['body']), MAX_BODY_BYTES)


class HeadBindingTest(PublisherTestCase):
    """Binding the bundle to the run and the pull request that produced it.

    A head the pull request has never carried says the bundle was not
    written by a review of this pull request; one that has merely moved
    on is normal, because the review names the commit it read.
    """

    def test_a_stale_head_that_is_still_in_the_pull_request_posts_with_a_note(self):
        run = self.publish(self.stage('review', head_sha=OLDER_SHA),
                           FAKE_GH_COMMITS='\n'.join([HEAD_SHA, OLDER_SHA]))

        self.assertEqual(run.returncode, 0, run.describe())
        self.assertEqual(run.review['commit_id'], OLDER_SHA)
        self.assertIn(REVIEW_HEADING, run.summary)
        self.assertIn('is no longer its head', run.summary)
        self.assertIn(OLDER_SHA, run.summary)
        self.assertIn(HEAD_SHA, run.summary)
        self.assertIn('Warning', run.stdout)

    def test_a_stale_head_notes_itself_on_a_comment_too(self):
        run = self.publish(self.stage('comment', head_sha=OLDER_SHA),
                           FAKE_GH_COMMITS='\n'.join([HEAD_SHA, OLDER_SHA]))

        self.assertEqual(run.returncode, 0, run.describe())
        self.assertEqual(run.comment, BODY)
        self.assertIn('is no longer its head', run.summary)

    def test_a_head_the_pull_request_has_never_carried_refuses(self):
        run = self.publish(self.stage('review', head_sha=FOREIGN_SHA),
                           FAKE_GH_COMMITS='\n'.join([HEAD_SHA, OLDER_SHA]))

        self.assertRefused(run, FOREIGN_SHA, 'is not a commit of')

    def test_a_head_disagreeing_with_the_triggering_event_refuses(self):
        run = self.publish(self.stage('review', head_sha=OLDER_SHA),
                           EVENT_HEAD_SHA=HEAD_SHA)

        self.assertRefused(run, 'this run was triggered for %s' % HEAD_SHA)

    def test_the_event_head_mismatch_does_not_need_the_commits_call(self):
        """It is decided from the manifest, so an unreachable list cannot save it."""
        run = self.publish(self.stage('review', head_sha=OLDER_SHA),
                           EVENT_HEAD_SHA=HEAD_SHA, FAKE_GH_COMMITS_FAIL='1')

        self.assertRefused(run, 'this run was triggered for %s' % HEAD_SHA)
        self.assertEqual(run.calls_matching('/commits'), [], run.describe())

    def test_a_head_agreeing_with_the_triggering_event_posts(self):
        run = self.publish(self.stage('review'), EVENT_HEAD_SHA=HEAD_SHA)

        self.assertEqual(run.returncode, 0, run.describe())
        self.assertEqual(run.review['commit_id'], HEAD_SHA)

    def test_a_bundle_with_no_head_refuses_when_the_run_had_one(self):
        """Neither test binds a bundle naming no head, so it is refused.

        A run triggered for a commit whose bundle names none did not
        write that bundle from a review of this pull request. Accepting
        it would let a manifest skip both the event comparison and the
        commit list by leaving one field out.
        """
        run = self.publish(self.stage('review', head_sha=''),
                           EVENT_HEAD_SHA=HEAD_SHA)

        self.assertRefused(run, 'records no head sha',
                           'triggered for %s' % HEAD_SHA)
        self.assertEqual(run.calls_matching('/commits'), [], run.describe())

    def test_a_bundle_with_no_head_posts_when_the_run_had_none_either(self):
        """With no head on either side there is nothing to compare."""
        run = self.publish(self.stage('review', head_sha=''))

        self.assertEqual(run.returncode, 0, run.describe())
        self.assertNotIn('commit_id', run.review, run.describe())
        self.assertEqual(run.calls_matching('/commits'), [], run.describe())
        self.assertIn('records no head sha', run.stdout)

    def test_a_commits_query_that_fails_refuses(self):
        run = self.publish(self.stage('review'), FAKE_GH_COMMITS_FAIL='1')

        self.assertRefused(run, 'commits of', 'could not be read')

    def test_a_pull_request_that_cannot_be_read_refuses(self):
        run = self.publish(self.stage('review'), FAKE_GH_PR_FAIL='1')

        self.assertRefused(run, 'could not be read',
                           'names nothing verifiable')

    def test_the_commits_call_paginates(self):
        """A long pull request's later commits are in the list or nothing matches."""
        run = self.publish(self.stage('review'))

        self.assertEqual(run.returncode, 0, run.describe())
        self.assertIn('--paginate', '\n'.join(run.calls_matching('/commits')),
                      run.describe())


class DuplicateReviewTest(PublisherTestCase):
    """Publishing one run twice must not post the review twice.

    The producing run's already-reviewed gate ran in another run and
    cannot see this one, and the concurrency group only serialises two
    publishes of the same run id -- so a re-dispatch, a re-run or a
    redelivered event is what this answers.
    """

    def test_a_head_the_bot_has_already_reviewed_is_not_posted_again(self):
        run = self.publish(
            self.stage('review'),
            FAKE_GH_REVIEW_LINES='github-actions[bot] %s' % HEAD_SHA)

        self.assertEqual(run.returncode, 0, run.describe())
        self.assertPostedNothing(run)
        self.assertIn('already carries a bot review', run.summary)

    def test_the_other_bot_login_counts_as_the_same_bot(self):
        run = self.publish(
            self.stage('review'),
            FAKE_GH_REVIEW_LINES='shakenfist-bot %s' % HEAD_SHA)

        self.assertEqual(run.returncode, 0, run.describe())
        self.assertPostedNothing(run)

    def test_a_humans_review_of_the_same_head_is_not_a_duplicate(self):
        # The gate exists to stop the bot posting twice, not to stand
        # down because somebody else has already said something.
        run = self.publish(self.stage('review'),
                           FAKE_GH_REVIEW_LINES='octocat %s' % HEAD_SHA)

        self.assertEqual(run.returncode, 0, run.describe())
        self.assertEqual(run.review['commit_id'], HEAD_SHA)

    def test_a_head_no_earlier_review_names_is_posted(self):
        run = self.publish(
            self.stage('review'),
            FAKE_GH_REVIEW_LINES='github-actions[bot] %s' % OLDER_SHA)

        self.assertEqual(run.returncode, 0, run.describe())
        self.assertEqual(run.review['commit_id'], HEAD_SHA)

    def test_a_pull_request_with_no_earlier_reviews_is_posted(self):
        run = self.publish(self.stage('review'))

        self.assertEqual(run.returncode, 0, run.describe())
        self.assertEqual(run.review['commit_id'], HEAD_SHA)

    def test_the_already_reviewed_query_failing_refuses(self):
        # Posting anyway risks the duplicate this check exists to stop,
        # and the bundle stays on its run either way.
        run = self.publish(self.stage('review'), FAKE_GH_REVIEWS_FAIL='1')

        self.assertRefused(run, 'could not be read')
        self.assertPostedNothing(run)

    def test_a_bundle_with_no_head_is_posted_without_the_check(self):
        # Nothing to recognise a duplicate by. The binding above has
        # already refused this unless the producing run had no head
        # either, which is the dispatch path.
        run = self.publish(
            self.stage('review', head_sha=''),
            FAKE_GH_REVIEW_LINES='github-actions[bot] %s' % HEAD_SHA)

        self.assertEqual(run.returncode, 0, run.describe())
        self.assertNotIn('commit_id', run.review)


class MarkerTest(PublisherTestCase):
    """At most one copy of each explanation per pull request.

    The producer's own check cannot run in the producing job any more,
    because the job which reads is no longer the job which posts.
    """

    MARKER = '<!-- sf-review-unavailable -->'

    def test_a_marker_already_on_the_pull_request_posts_nothing(self):
        run = self.publish(self.stage('comment', marker=self.MARKER),
                           FAKE_GH_COMMENT_BODIES='An earlier copy\n'
                           + self.MARKER)

        self.assertEqual(run.returncode, 0, run.describe())
        self.assertIn(ALREADY_HEADING, run.summary)
        self.assertIn('already carries this explanation', run.summary)
        self.assertPostedNothing(run)

    def test_a_marker_not_yet_on_the_pull_request_posts(self):
        run = self.publish(self.stage('comment', marker=self.MARKER),
                           FAKE_GH_COMMENT_BODIES='Some other comment')

        self.assertEqual(run.returncode, 0, run.describe())
        self.assertEqual(run.comment, BODY, run.describe())
        self.assertIn(COMMENT_HEADING, run.summary)
        self.assertEqual(
            len(run.calls_matching('--json comments')), 1, run.describe())

    def test_a_marker_query_that_fails_posts_nothing_and_refuses(self):
        """Treating a failure as absence would post again on every retry."""
        run = self.publish(self.stage('comment', marker=self.MARKER),
                           FAKE_GH_COMMENTS_FAIL='1')

        self.assertRefused(run, 'could not be read to check for an earlier copy')

    def test_a_comment_with_no_marker_is_posted_without_a_marker_query(self):
        """The unparsed-review path stages no marker and is not deduplicated."""
        run = self.publish(self.stage('comment'),
                           FAKE_GH_COMMENT_BODIES='Some other comment')

        self.assertEqual(run.returncode, 0, run.describe())
        self.assertEqual(run.comment, BODY, run.describe())
        self.assertEqual(run.calls_matching('--json comments'), [],
                         run.describe())

    def test_a_review_bundle_is_never_deduplicated_by_marker(self):
        run = self.publish(self.stage('review', marker=self.MARKER),
                           FAKE_GH_COMMENT_BODIES='An earlier copy\n'
                           + self.MARKER)

        self.assertEqual(run.returncode, 0, run.describe())
        self.assertIsNotNone(run.review, run.describe())
        self.assertEqual(run.calls_matching('--json comments'), [],
                         run.describe())


class MentionGuardTest(PublisherTestCase):
    """A body that would notify somebody is a rendering defect, not a repair.

    Every rendering path either breaks its mentions or fences the text
    carrying them, so a live one here says a renderer changed and wants
    a human.
    """

    def test_a_live_mention_in_a_review_body_refuses(self):
        run = self.publish(
            self.stage('review', body='Ask @octocat about this change.\n'))

        self.assertRefused(run, 'carries a mention GitHub would linkify',
                           'live mention')
        self.assertIn('@octocat', run.stderr)

    def test_a_live_mention_in_a_comment_body_refuses(self):
        run = self.publish(
            self.stage('comment', body='Ask @octocat about this change.\n'))

        self.assertRefused(run, 'carries a mention GitHub would linkify')

    def test_a_mention_inside_a_code_fence_is_posted(self):
        run = self.publish(self.stage(
            'comment',
            body='The model said:\n\n```\nAsk @octocat about it.\n```\n'))

        self.assertEqual(run.returncode, 0, run.describe())
        self.assertIn('@octocat', run.comment)

    def test_a_body_the_guard_cannot_read_is_not_called_a_mention(self):
        # The guard says exit 1 for a mention and exit 2 for a body it
        # could not read. Collapsing the two sends a maintainer looking
        # for a mention that was never there, in the one path that is
        # written to want a human.
        bundle = self.stage('review')
        with open(os.path.join(bundle, 'body.md'), 'wb') as f:
            f.write(b'A review with a stray \xff byte in it.\n')
        run = self.publish(bundle)

        self.assertRefused(run, 'could not run', 'exit 2')
        self.assertNotIn('linkify', run.stderr)
        self.assertPostedNothing(run)

    def test_a_broken_mention_is_posted(self):
        run = self.publish(self.stage(
            'review', body='Ask @\u200boctocat about this change.\n'))

        self.assertEqual(run.returncode, 0, run.describe())
        self.assertIn('@\u200boctocat', run.review['body'])


if __name__ == '__main__':
    unittest.main()

#!/usr/bin/env python3

"""Tests for review-pr-with-claude/live-mention.py.

The guard stands between a staged bundle and the pull request, and it
fails closed: a trip stops the review being posted at all. So what is
pinned here is both halves of the definition -- that a mention GitHub
would linkify is refused, and that the bodies the two renderers write
today are posted, including the raw mentions sitting inside the fence
render-unparsed-review.py puts around a model response.

The exit status and the text of the refusal are part of the contract,
because tools/publish-pr-review.sh reads both.
"""

import os
import subprocess
import sys
import tempfile
import unittest

from tests.helpers import REPO_ROOT, load_script


guard = load_script('review-pr-with-claude/live-mention.py', 'live_mention')
render = load_script('review-pr-with-claude/render-review.py',
                     'render_review_for_guard')
unparsed = load_script('review-pr-with-claude/render-unparsed-review.py',
                       'render_unparsed_for_guard')

SCRIPT = os.path.join(REPO_ROOT, 'review-pr-with-claude', 'live-mention.py')

ZWSP = '\u200b'


def offenders(body):
    """Return each live mention the guard finds, as it names them."""
    return [guard.snippet(body, match) for match in guard.live_mentions(body)]


def fenced(text, fence='```'):
    """Return text inside a code fence, as a renderer would write it."""
    return f'A heading\n\n{fence}text\n{text}\n{fence}\n'


class PassingBodyTest(unittest.TestCase):
    def test_an_empty_body_passes(self):
        self.assertEqual(offenders(''), [])

    def test_a_body_with_no_at_sign_passes(self):
        self.assertEqual(offenders('Nothing to see here.\n'), [])

    def test_a_broken_mention_passes(self):
        # MENTION's lookahead wants a letter, digit or character
        # reference after the @, and a zero-width space is none of
        # those, so the renderer's own output never reaches the rest of
        # the guard.
        self.assertEqual(offenders(f'see @{ZWSP}alice\n'), [])

    def test_a_mention_broken_with_a_character_reference_passes(self):
        # GitHub decodes &#8203; before it links anything, so this
        # reads to it exactly as the literal form above does.
        self.assertEqual(offenders('see @&#8203;alice\n'), [])

    def test_an_email_address_is_not_a_mention(self):
        self.assertEqual(offenders('mail a@b.com or foo.bar@baz.com\n'), [])

    def test_a_character_reference_that_is_not_an_at_sign_passes(self):
        # MENTION admits any character reference before a letter, so
        # this matches it and is not a mention.
        self.assertEqual(offenders('the R&amp;D team\n'), [])
        self.assertEqual(offenders(f'{ZWSP} &#8203;alice\n'), [])


class LiveMentionTest(unittest.TestCase):
    def test_a_raw_mention_outside_a_fence_fails(self):
        self.assertEqual(offenders('thanks @alice\n'), ['@alice'])

    def test_a_mention_at_the_start_of_the_body_fails(self):
        self.assertEqual(offenders('@alice please look\n'), ['@alice'])

    def test_a_mention_after_punctuation_fails(self):
        self.assertEqual(offenders('cc (@alice)\n'), ['@alice)'])

    def test_a_character_reference_mention_fails(self):
        self.assertEqual(offenders('cc &#64;alice\n'), ['&#64;alice'])
        self.assertEqual(offenders('cc &commat;alice\n'), ['&commat;alice'])
        self.assertEqual(offenders('cc &#x40;alice\n'), ['&#x40;alice'])

    def test_the_bots_own_mention_fails(self):
        body = 'ask ' + render.BOT_MENTION + ' to look\n'
        self.assertEqual(offenders(body), [render.BOT_MENTION])

    def test_every_live_mention_is_reported_in_order(self):
        self.assertEqual(offenders('@alice and &#64;bob\n'),
                         ['@alice', '&#64;bob'])


class FenceTest(unittest.TestCase):
    def test_a_mention_inside_a_fence_passes(self):
        self.assertEqual(offenders(fenced('thanks @alice')), [])

    def test_a_mention_inside_a_longer_fence_passes(self):
        self.assertEqual(offenders(fenced('thanks @alice', '`````')), [])

    def test_a_fence_with_no_info_string_still_fences(self):
        self.assertEqual(offenders('```\n@alice\n```\n'), [])

    def test_an_indented_fence_still_fences(self):
        self.assertEqual(offenders('   ```\n   @alice\n   ```\n'), [])

    def test_a_four_space_indent_is_not_read_as_a_fence(self):
        # Four spaces is an indented code block, which GitHub does not
        # linkify either; reading it as live text refuses a body no
        # renderer here writes rather than trusting the indent.
        self.assertEqual(offenders('    ```\n    @alice\n    ```\n'),
                         ['@alice'])

    def test_a_shorter_run_does_not_close_a_longer_fence(self):
        # The shape render-unparsed-review.py writes whenever the
        # response it is wrapping holds a fence of its own.
        body = '````text\n```\n@alice\n```\n````\n'
        self.assertEqual(offenders(body), [])

    def test_a_longer_run_closes_a_shorter_fence(self):
        self.assertEqual(offenders('```text\n@alice\n`````\n'), [])

    def test_a_mention_after_the_fence_closes_fails(self):
        self.assertEqual(offenders(fenced('inside') + 'thanks @alice\n'),
                         ['@alice'])

    def test_a_mention_in_the_info_string_fails(self):
        # The fence line itself is live text, so an info string cannot
        # carry a mention past the guard.
        self.assertEqual(offenders('```@alice\nbody\n```\n'), ['@alice'])

    def test_an_unterminated_fence_leaves_its_content_live(self):
        # CommonMark runs an unclosed fence to the end of the document,
        # so this refuses a body GitHub would not linkify. Nothing here
        # writes an unclosed fence, so one is the signal that the body
        # came from somewhere else.
        self.assertEqual(offenders('```text\nthanks @alice\n'), ['@alice'])

    def test_a_second_fence_fences_again(self):
        body = fenced('@alice') + 'text\n' + fenced('@bob')
        self.assertEqual(offenders(body), [])

    def test_carriage_returns_do_not_stop_a_fence_closing(self):
        self.assertEqual(offenders('```text\r\n@alice\r\n```\r\n'), [])

    def test_fenced_spans_cover_only_the_lines_between_the_fences(self):
        body = '```text\n@alice\n```\n'
        self.assertEqual(guard.fenced_spans(body), [(8, 15)])
        self.assertEqual(body[8:15], '@alice\n')


class RendererAgreementTest(unittest.TestCase):
    """The guard must pass what the two renderers actually write."""

    def test_what_break_mentions_writes_passes(self):
        broken = render.break_mentions('thanks @alice and &#64;bob\n')
        self.assertEqual(offenders(broken), [])

    def test_an_unparsed_response_quoting_a_mention_passes(self):
        body = unparsed.render('thanks @alice\n```json\n@bob\n```\n', 'reason')
        self.assertEqual(offenders(body), [])

    def test_an_unparsed_response_quoting_the_bots_mention_passes(self):
        response = 'the phrase is ' + render.BOT_MENTION + ' please look\n'
        self.assertEqual(offenders(unparsed.render(response, 'reason')), [])

    def test_the_guard_takes_its_definitions_from_the_renderer(self):
        # A second spelling of either is the drift this guards against,
        # so these are the renderer's own objects, not copies of them.
        self.assertIs(guard.MENTION, guard._RENDERER.MENTION)
        self.assertIs(guard.BREAK_MENTION, guard._RENDERER._break_mention)
        self.assertEqual(guard.MENTION.pattern, render.MENTION.pattern)


class DescribeTest(unittest.TestCase):
    def test_the_description_names_the_offender_and_where_it_is(self):
        body = 'one\ntwo\nthanks @alice for this\n'
        match = next(guard.live_mentions(body))
        description = guard.describe(body, match)
        self.assertIn("'@alice'", description)
        self.assertIn('line 3', description)
        self.assertIn('offset %d' % body.index('@alice'), description)


def run(body, args=None, stdin=None):
    """Run the guard as the publisher runs it."""
    return subprocess.run(
        [sys.executable, '-I', SCRIPT] + (args or []),
        input=stdin if stdin is not None else '',
        capture_output=True, text=True, check=False)


class CommandLineTest(unittest.TestCase):
    def body_file(self, body):
        handle = tempfile.NamedTemporaryFile(
            mode='w', suffix='.md', delete=False)
        self.addCleanup(os.unlink, handle.name)
        with handle:
            handle.write(body)
        return handle.name

    def test_a_clean_body_named_as_an_argument_exits_zero_and_says_nothing(self):
        path = self.body_file(fenced('thanks @alice'))
        result = run(None, [path])
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout, '')
        self.assertEqual(result.stderr, '')

    def test_a_live_mention_exits_one_naming_the_offender(self):
        path = self.body_file('one\ntwo\nthanks @alice\n')
        result = run(None, [path])
        self.assertEqual(result.returncode, 1)
        self.assertIn("'@alice'", result.stderr)
        self.assertIn('line 3', result.stderr)
        self.assertIn(path, result.stderr)

    def test_a_refusal_writes_nothing_to_stdout(self):
        path = self.body_file('thanks @alice\n')
        self.assertEqual(run(None, [path]).stdout, '')

    def test_a_clean_body_on_stdin_exits_zero(self):
        result = run(None, [], stdin=fenced('thanks @alice'))
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stderr, '')

    def test_a_live_mention_on_stdin_exits_one(self):
        result = run(None, [], stdin='thanks @alice\n')
        self.assertEqual(result.returncode, 1)
        self.assertIn("'@alice'", result.stderr)
        self.assertIn('stdin', result.stderr)

    def test_a_dash_reads_stdin(self):
        result = run(None, ['-'], stdin='thanks @alice\n')
        self.assertEqual(result.returncode, 1)
        self.assertIn('stdin', result.stderr)

    def test_an_unreadable_body_exits_two(self):
        result = run(None, [os.path.join(REPO_ROOT, 'no-such-body.md')])
        self.assertEqual(result.returncode, 2)
        self.assertIn('cannot read', result.stderr)

    def test_more_than_one_argument_exits_two(self):
        path = self.body_file('clean\n')
        result = run(None, [path, path])
        self.assertEqual(result.returncode, 2)
        self.assertIn('Usage', result.stderr)


if __name__ == '__main__':
    unittest.main()

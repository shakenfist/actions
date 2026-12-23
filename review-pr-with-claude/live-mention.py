#!/usr/bin/env python3
"""Refuse a comment body that carries a mention GitHub would linkify.

Usage:
    live-mention.py [body.md]

Reads the body from the named file, or from stdin when nothing is named
or the name is "-". Exits 0 when the body carries no live mention, and
1 having named the first offender on stderr when it does; 2 is a usage
or read error. Any non-zero exit means the body must not be posted.

"Live" is narrower than "contains an @". render-review.py breaks every
mention it renders, including ones inside code, so a body from it has
none at all. render-unparsed-review.py instead fences the model's
response in a backtick fence longer than any run inside it and breaks
only the bot's own mention, so raw mentions sit inside that fence,
where GitHub links nothing. Refusing those would refuse a body the
reviewer posts today, so a fenced span is skipped.

What the definition of a mention is belongs to render-review.py, whose
MENTION and _break_mention are imported rather than copied: a second
spelling of either that drifts from the first is the defect this
guards against. A trip here therefore says a rendering path changed
and wants a human, not that this body needs repairing.
"""

import html
import importlib.util
import re
import sys
from pathlib import Path


ZERO_WIDTH_SPACE = '\u200b'

# How far past an @ to look for the zero-width space that defuses it:
# far enough to span a character reference spelling of one, such as
# &#8203;, which GitHub decodes before it links anything.
BROKEN_WINDOW = 32

# How much of the body to quote when naming an offender.
SNIPPET_CHARS = 40

# A fenced code block opens on three or more backticks indented by at
# most three spaces, carrying an info string with no backtick of its
# own, and closes on a fence at least as long with nothing after it.
# Four spaces would be an indented code block, which this does not read
# as code: erring towards live text costs a refusal, erring the other
# way posts a mention.
FENCE_OPEN = re.compile(r'^ {0,3}(`{3,})([^`]*)$')
FENCE_CLOSE = re.compile(r'^ {0,3}(`{3,})[ \t]*$')


def _renderer():
    """Load render-review.py, which owns what counts as a mention."""
    path = Path(__file__).resolve().parent / 'render-review.py'
    spec = importlib.util.spec_from_file_location('render_review', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_RENDERER = _renderer()
MENTION = _RENDERER.MENTION
BREAK_MENTION = _RENDERER._break_mention


def fenced_spans(text):
    """Return the offset ranges of text sitting inside a fenced block.

    Only the lines between an opening fence and its closing fence are
    inside: a fence line is read as live text, so an info string cannot
    carry a mention past this. An unterminated fence closes nothing and
    leaves its content live. CommonMark would run such a fence to the
    end of the document, so that refuses a body GitHub would not
    linkify -- but no path here writes an unclosed fence, and a fence
    that was never closed is exactly the signal that the body did not
    come from one of them.
    """
    spans = []
    offset = 0
    fence = None
    content = 0
    for line in text.split('\n'):
        stripped = line.rstrip('\r')
        if fence is None:
            opened = FENCE_OPEN.match(stripped)
            if opened:
                fence = len(opened.group(1))
                content = offset + len(line) + 1
        else:
            closed = FENCE_CLOSE.match(stripped)
            if closed and len(closed.group(1)) >= fence:
                spans.append((content, offset))
                fence = None
        offset += len(line) + 1
    return spans


def is_broken(text, index):
    """Is the mention starting at index already defused?

    The renderer writes a zero-width space straight after the @. A
    character reference for one reads the same to GitHub, so the window
    is unescaped before it is tested.
    """
    window = html.unescape(text[index:index + BROKEN_WINDOW])
    return window.startswith(ZERO_WIDTH_SPACE)


def live_mentions(text):
    """Yield each match in text that GitHub would turn into a mention."""
    spans = fenced_spans(text)
    for match in MENTION.finditer(text):
        # MENTION admits any character reference before a letter, so
        # `R&amp;D` matches it. The renderer's own test for an @ is
        # what tells those apart.
        if BREAK_MENTION(match) == match.group(0):
            continue
        if any(start <= match.start() < end for start, end in spans):
            continue
        if is_broken(text, match.end()):
            continue
        yield match


def snippet(text, match):
    """Return the offending mention as it reads in the body."""
    words = text[match.start():match.start() + SNIPPET_CHARS].split()
    return words[0] if words else match.group(0)


def describe(text, match):
    """Return a one-line description of the mention at match."""
    line = text.count('\n', 0, match.start()) + 1
    return (f'live mention {snippet(text, match)!r} at line {line}, '
            f'offset {match.start()}')


def main(argv):
    if len(argv) > 1:
        print(__doc__, file=sys.stderr)
        return 2

    if not argv or argv[0] == '-':
        source = 'stdin'
        text = sys.stdin.read()
    else:
        source = argv[0]
        # Exit 1 means one thing only: a live mention. A body that is
        # not UTF-8 raises UnicodeDecodeError, which is a ValueError and
        # so escapes an OSError handler -- and an escaping traceback
        # exits 1, telling the caller to go looking for a mention that
        # was never read. The encoding is named rather than taken from
        # the locale, which on a runner is not the author's.
        try:
            text = Path(source).read_text(encoding='utf-8')
        except (OSError, UnicodeDecodeError) as error:
            print(f'live-mention: cannot read {source}: {error}',
                  file=sys.stderr)
            return 2

    for match in live_mentions(text):
        print(f'live-mention: {source}: {describe(text, match)}',
              file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))

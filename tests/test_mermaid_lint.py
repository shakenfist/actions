#!/usr/bin/env python3

"""Tests for tools/mermaid-lint.sh, run rather than read.

The script is the fleet's only copy of the mermaid checker. The
mermaid-lint composite action runs it through github.action_path, and
every adopting repository's tools/mermaid-lint.sh is a wrapper that
execs it, so a change here changes the lint in every repository at
once with nothing in between -- the whole of AGENTS.md's first
section applies to it.

Reading it is not enough. Its characteristic failure is exiting zero
having looked at nothing: a fence it stopped recognising, a listing
that failed into an empty list, a renderer whose status was dropped by
a pipeline. Each of those looks exactly like a clean run. So these
build throwaway git repositories, run the script in them with a stub
docker on PATH, and assert what it selected as well as what it
returned.

The criterion that requires repositories to run this lives in
shakenfist/development as mermaid-lint-ci, and it draws the same line
around what counts as a diagram. Where the two deliberately disagree
is recorded in that repository's docs/audits/mermaid-lint-ci.md; the
cases below name it where they pin this side of a disagreement.

Run with: python3 -m unittest tests.test_mermaid_lint
"""

import os
import re
import subprocess
import tempfile
import unittest

from tests.helpers import REPO_ROOT


# Backticks, with no space before the language, and nothing after it.
# A second opinion about what a diagram is, deliberately written as a
# line match rather than as a second fence parser: it is the same
# narrow form shakenfist/development's mermaid-lint-ci criterion
# matches, and the point of comparing against it is to pin the
# agreement the two halves claim rather than to restate the scan.
#
# Duplicated rather than imported because the criterion lives in
# another repository, and this one cannot import from it. What the
# test below pins is the script against *this* copy, so a change to
# the criterion's copy is invisible here and the two parting company
# is a thing a reader has to notice: change both, in the same way, or
# the audit and the checker disagree about what a diagram is.
MERMAID_FENCE_RE = re.compile(r'^\s*```mermaid\b')


class MermaidLintScriptTest(unittest.TestCase):
    """The script's own behaviour, run rather than read.

    Everything here stops short of the container: a repository with
    nothing lintable, and one the script refuses outright, are both
    decided before docker is invoked. That is what makes the central
    behaviour of this lane testable in a suite that has no docker --
    and it needs testing, because a linter whose failure mode is
    exiting zero cannot be checked by reading it.
    """

    # A stub on PATH rather than the real container. What the script
    # decides -- which files it selects, and how it combines a refusal
    # with the renderer's verdict -- is decided before docker is
    # reached, so stubbing it makes the positive path assertable in a
    # suite that has no docker. Without it every case here asserts a
    # refusal or an empty result, and a scanner that selected nothing
    # at all would pass the lot.
    # It also copies out the selected list. Recording only that the
    # container ran leaves the identity of what was rendered
    # unasserted, so a scan that selected the wrong file -- or wrote
    # an empty list -- would satisfy a count assertion.
    STUB = ('#!/bin/sh\n'
            'printf "%s\\n" "$@" >> "${MERMAID_LINT_TEST_ARGV}"\n'
            'for a in "$@"; do\n'
            '  case "${a}" in\n'
            '    *:/work) cp "${a%:/work}/files.txt" \\\n'
            '        "${MERMAID_LINT_TEST_FILES}" 2>/dev/null || true ;;\n'
            '  esac\n'
            'done\n'
            'exit ${MERMAID_LINT_TEST_DOCKER_RC}\n')

    BACKTICK = '# P\n\n```mermaid\nflowchart TB\n  a --> b\n```\n'
    TILDE = '# P\n\n~~~mermaid\nflowchart TB\n  a --> b\n~~~\n'

    # Stub scans, for the protocol between the scan and the reader.
    # The records are NUL delimited, and the shapes below are the
    # three ways that protocol can lie: a kind the reader does not
    # know, a scan cut short, and a scan whose printf emitted no NUL
    # at all. All three produce a selection of nothing, which is
    # indistinguishable from a tree with no diagrams in it unless the
    # reader refuses to infer one from the other -- so each is run
    # against a repository that *does* contain a diagram, and a run
    # that reports success has lost it.
    #
    # Stubbing awk rather than editing the script keeps the reader
    # itself under test, and it is the technique the docker stub
    # already uses one step further down. /bin/sh is dash on the
    # fleet, whose printf emits \0 as a NUL; the cases below would
    # fail loudly rather than vacuously on a shell where it does not,
    # because the first of them asserts a NUL-delimited record was
    # parsed.
    AWK_UNKNOWN_KIND = ('#!/bin/sh\n'
                        'printf "wat:3:docs/x.md\\0"\n'
                        'printf "sentinel:0:\\0"\n')
    AWK_NO_SENTINEL = ('#!/bin/sh\n'
                       'printf "backtick:3:docs/x.md\\0"\n')
    AWK_NO_NUL = ('#!/bin/sh\n'
                  'printf "backtick:3:docs/x.md"\n')

    def _run(self, files, args=(), docker_rc=0, untracked=None,
             removed=(), subdir=None, awk_stub=None):
        """Lint a throwaway repository built from {path: content}.

        `untracked` is written after the add, for the cases that turn
        on the difference between a file being present and being in
        the index. `removed` is unlinked after it, for the opposite
        case: an entry the index still carries and the working tree
        no longer has. `subdir` runs the script from there rather
        than from the repository root, and `awk_stub` replaces the
        scan.
        """
        env = dict(os.environ)
        # A stray global excludesFile or template would change what
        # git ls-files reports, and the script trusts that list.
        env['GIT_CONFIG_GLOBAL'] = os.devnull
        env['GIT_CONFIG_SYSTEM'] = os.devnull

        with tempfile.TemporaryDirectory() as repo:
            subprocess.run(['git', 'init', '-q', repo],
                           check=True, env=env)
            for name, content in files.items():
                target = os.path.join(repo, name)
                os.makedirs(os.path.dirname(target) or repo, exist_ok=True)
                # Binary, so that a fixture can carry CRLF endings
                # without the platform rewriting them.
                with open(target, 'wb') as f:
                    f.write(content.encode('utf-8'))
            # Tracked, not merely present: the script walks the index.
            subprocess.run(['git', 'add', '-A'],
                           cwd=repo, check=True, env=env)

            for name, content in (untracked or {}).items():
                target = os.path.join(repo, name)
                os.makedirs(os.path.dirname(target) or repo, exist_ok=True)
                with open(target, 'wb') as f:
                    f.write(content.encode('utf-8'))

            for name in removed:
                os.unlink(os.path.join(repo, name))

            return self._invoke(repo, args, docker_rc, env,
                                subdir=subdir, awk_stub=awk_stub)

    def _invoke(self, repo, args, docker_rc, env=None, subdir=None,
                awk_stub=None):
        """Run the script in `repo` with a stub docker on PATH."""
        env = dict(env if env is not None else os.environ)
        script = os.path.join(REPO_ROOT, 'tools', 'mermaid-lint.sh')
        with tempfile.TemporaryDirectory() as stub_dir:
            stub = os.path.join(stub_dir, 'docker')
            with open(stub, 'w') as f:
                f.write(self.STUB)
            os.chmod(stub, 0o755)
            if awk_stub is not None:
                awk = os.path.join(stub_dir, 'awk')
                with open(awk, 'w') as f:
                    f.write(awk_stub)
                os.chmod(awk, 0o755)
            env['PATH'] = stub_dir + os.pathsep + env['PATH']
            env['MERMAID_LINT_TEST_ARGV'] = os.path.join(stub_dir, 'argv')
            env['MERMAID_LINT_TEST_FILES'] = os.path.join(
                stub_dir, 'files')
            env['MERMAID_LINT_TEST_DOCKER_RC'] = str(docker_rc)
            result = subprocess.run(
                [script, *args],
                cwd=repo if subdir is None else os.path.join(repo, subdir),
                env=env,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                universal_newlines=True)
            result.docker_ran = os.path.exists(
                env['MERMAID_LINT_TEST_ARGV'])
            result.rendered = []
            if os.path.exists(env['MERMAID_LINT_TEST_FILES']):
                # splitlines, not split: files.txt is newline
                # delimited and a tracked path may contain a space,
                # which is one of the shapes these cases exist to
                # pin. Splitting on whitespace would turn such a path
                # into two entries and pass the wrong thing.
                with open(env['MERMAID_LINT_TEST_FILES']) as f:
                    result.rendered = f.read().splitlines()
            return result

    def test_a_tilde_fence_is_refused(self):
        """Refused, not skipped -- and the message says what to do.

        GitHub renders a ~~~mermaid block and mmdc reads nothing in
        one, so skipping it ships an unlinted diagram while the run
        reports success. The criterion's matching half is
        MermaidLintCiTest.test_a_tilde_fence_does_not_make_it_applicable
        in shakenfist/development, which declines to count such a
        block rather than refusing it.
        """
        result = self._run({'docs/x.md': self.TILDE})
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn('docs/x.md', result.stderr)
        self.assertIn('use a backtick fence', result.stderr)
        self.assertNotIn('nothing to lint', result.stdout)

    def test_a_named_file_is_refused_the_same_way(self):
        """The per-file form is the one a person reaches for by hand."""
        result = self._run(
            {'docs/x.md': '# P\n\n~~~mermaid\nflowchart TB\n~~~\n'},
            args=('docs/x.md',))
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn('use a backtick fence', result.stderr)

    def test_a_fence_inside_a_longer_fence_is_an_example(self):
        """Writing about the rule must not fail the repository.

        A page explaining that tilde fences are refused contains a
        tilde fence, wrapped in a longer one. A line match would
        refuse that page; the scan tracks fence state instead. The
        mermaid-lint template's README in shakenfist/development is a
        real instance.
        """
        result = self._run({
            'docs/x.md': (
                '# P\n\n````markdown\n~~~mermaid\n'
                'flowchart TB\n  a --> b\n~~~\n````\n'
            ),
        })
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('nothing to lint', result.stdout)

    def test_a_repository_with_no_diagrams_passes(self):
        result = self._run({'docs/x.md': '# P\n\nProse only.\n'})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('nothing to lint', result.stdout)

    def test_a_missing_named_file_is_an_error(self):
        """A typo must not be an empty run that exits zero."""
        result = self._run({'docs/x.md': '# P\n'}, args=('docs/nope.md',))
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn('no such file', result.stderr)
        self.assertFalse(result.docker_ran)

    def test_a_backtick_fence_is_selected_and_rendered(self):
        """The positive path, which the refusal cases cannot pin.

        A scanner that classified nothing at all would satisfy every
        other case here while linting nothing, ever, and exiting 0 --
        which is this lane's defining failure. So assert that the file
        reaches the renderer.
        """
        result = self._run({'docs/x.md': self.BACKTICK})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('Linting 1 file(s)', result.stdout)
        self.assertEqual(result.rendered, ['docs/x.md'])

    def test_a_crlf_file_is_still_selected(self):
        """mmdc reads CRLF, so the scanner must too.

        A carriage return left on the line would land in the info
        string, so no fence would open and none would close, and the
        whole file would go unlinted behind a green run.
        """
        result = self._run(
            {'docs/x.md': self.BACKTICK.replace('\n', '\r\n')})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('Linting 1 file(s)', result.stdout)

    def test_a_crlf_tilde_fence_is_still_refused(self):
        result = self._run(
            {'docs/x.md': self.TILDE.replace('\n', '\r\n')})
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn('use a backtick fence', result.stderr)

    def test_a_space_before_the_language_is_refused(self):
        """GitHub renders it and mmdc reads nothing in it.

        That is the same failure as a tilde fence, so it gets the same
        answer. Selecting the file instead would be worse than the old
        grep, which at least did not print "ok" for a diagram nothing
        rendered.
        """
        result = self._run({'docs/x.md': self.BACKTICK.replace(
            '```mermaid', '``` mermaid')})
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn('remove the space', result.stderr)
        self.assertFalse(result.docker_ran)

    def test_a_refusal_and_a_lint_are_reported_together(self):
        """One virtual machine, both halves of the answer."""
        result = self._run({
            'docs/good.md': self.BACKTICK,
            'docs/bad.md': self.TILDE,
        })
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn('use a backtick fence', result.stderr)
        self.assertIn('Linting 1 file(s)', result.stdout)
        # The good one, not whichever the scan happened to reach.
        self.assertEqual(result.rendered, ['docs/good.md'])

    def test_a_failing_render_fails_the_run(self):
        """The renderer's verdict is the point of the script.

        Asserted with 125 rather than 1 so that it also pins the
        status reaching the caller unchanged: a failed image pull
        stays distinguishable from a diagram that does not parse, and
        a pipeline added around the docker call -- the mistake the
        script's own comment warns about -- would flatten it.
        """
        result = self._run({'docs/x.md': self.BACKTICK}, docker_rc=125)
        self.assertEqual(result.returncode, 125, result.stderr)

    def test_a_refusal_survives_a_clean_render(self):
        """rc is combined, not overwritten by the renderer's success."""
        result = self._run({
            'docs/good.md': self.BACKTICK,
            'docs/bad.md': self.TILDE,
        }, docker_rc=0)
        self.assertEqual(result.returncode, 1, result.stderr)

    def test_a_closed_fence_lets_the_next_one_open(self):
        """Fence state must clear, or nothing after the first opens.

        A scan that never recognised a closing fence would skip every
        diagram below the first fence in the file -- and would still
        satisfy the nesting case above, which asserts only that
        something is skipped.
        """
        result = self._run({'docs/x.md': (
            '# P\n\n```text\nnot a diagram\n```\n\n' + self.BACKTICK
        )})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('Linting 1 file(s)', result.stdout)

    def test_a_shorter_fence_does_not_close_a_longer_one(self):
        """CommonMark closes on a run at least as long, not any run.

        Without the length rule the lone ``` below would close the
        outer fence, putting the tilde example at the top level and
        refusing a page that is only quoting one.
        """
        result = self._run({'docs/x.md': (
            '# P\n\n````markdown\n```\n~~~mermaid\nflowchart TB\n'
            '~~~\n````\n'
        )})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('nothing to lint', result.stdout)

    def test_a_different_character_does_not_close_a_fence(self):
        """A tilde fence is not closed by backticks, or the reverse.

        Without the character rule the backtick run below would close
        the tilde fence, and the quoted diagram would be selected and
        sent to the renderer as though it were real.
        """
        result = self._run({'docs/x.md': (
            '# P\n\n~~~~markdown\n````\n```mermaid\nflowchart TB\n'
            '```\n~~~~\n'
        )})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('nothing to lint', result.stdout)
        self.assertFalse(result.docker_ran)

    def test_a_fence_carrying_an_info_string_does_not_close(self):
        """Only a bare fence closes, or a quoted example leaks out.

        The ````python line below is content, not a close. Treating it
        as one would put the tilde example at the top level and refuse
        a page that is merely showing two fenced blocks.
        """
        result = self._run({'docs/x.md': (
            '# P\n\n````markdown\n````python\n~~~mermaid\n'
            'flowchart TB\n~~~\n````\n'
        )})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('nothing to lint', result.stdout)

    def test_inline_code_at_the_start_of_a_line_is_not_a_fence(self):
        """Under three characters is not a fence, and must not open one.

        A line beginning with a single backtick is ordinary prose. If
        it opened a fence, every diagram below it in the file would be
        swallowed as fence content and go unlinted -- silently, and
        behind a green run.
        """
        result = self._run({'docs/x.md': (
            '# P\n\n`config.yaml` is read at startup.\n\n'
            + self.BACKTICK
        )})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('Linting 1 file(s)', result.stdout)

    def test_a_line_initial_code_span_does_not_open_a_fence(self):
        """CommonMark: a backtick fence's info may hold no backtick.

        A sentence quoting a fence begins with an inline code span, so
        this is how a page documenting the rule starts a line. Opening
        a fence there swallows every diagram below it in the file --
        the exact silent skip this lane exists to prevent, and one the
        template README shipped a live instance of.
        """
        result = self._run({'docs/x.md': (
            '# P\n\n```` ```mermaid ```` is the only linted form.\n\n'
            + self.BACKTICK
        )})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.rendered, ['docs/x.md'])

    def test_a_code_span_does_not_hide_a_tilde_fence_below_it(self):
        """The same phantom fence would also swallow a refusal."""
        result = self._run({'docs/x.md': (
            '# P\n\n```` ```mermaid ```` is the only linted form.\n\n'
            + self.TILDE
        )})
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn('use a backtick fence', result.stderr)

    def test_a_filename_shaped_like_an_awk_assignment_is_scanned(self):
        """awk reads a name=value operand as an assignment, not a file.

        Only reachable at the repository root, since a path with a
        slash cannot match, but the result is a diagram that is never
        looked at while the run reports success.
        """
        result = self._run({'a=b.md': self.BACKTICK})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.rendered, ['a=b.md'])

    def test_a_refusal_outranks_the_renderers_status(self):
        """A content failure must not be reported as a failed pull."""
        result = self._run({
            'docs/good.md': self.BACKTICK,
            'docs/bad.md': self.TILDE,
        }, docker_rc=125)
        self.assertEqual(result.returncode, 1, result.stderr)

    def test_a_refusal_names_the_line(self):
        """A filename alone is not a location in a long document."""
        result = self._run({'docs/x.md': '# P\n\n\n\n' + self.TILDE})
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn('docs/x.md:7:', result.stderr)

    def test_a_spaced_refusal_names_the_line_too(self):
        result = self._run({'docs/x.md': '# P\n\n\n\n' + self.BACKTICK
                            .replace('```mermaid', '``` mermaid')})
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn('docs/x.md:7:', result.stderr)

    def test_a_non_ascii_path_is_scanned(self):
        """git quotes such a path by default, naming no real file.

        The C-quoted string does not exist on disk, so the file is
        dropped before the scan ever sees it and its diagram is never
        linted -- with the run reporting success.
        """
        result = self._run({'docs/caf\u00e9.md': self.BACKTICK})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.rendered, ['docs/caf\u00e9.md'])

    def test_awkwardly_named_paths_are_all_scanned(self):
        """The other half of the quoting bug, which a setting cannot fix.

        `core.quotePath=false` governs non-ASCII bytes only. git
        C-quotes a double quote, a backslash or a control character
        whatever that setting says, and each quoted string names no
        file on disk, fails the -f test and is dropped in silence --
        the same unlinted diagram behind a green run as the case
        above. Listing NUL-delimited quotes nothing at all, so these
        pass for the reason the non-ASCII one does rather than by a
        second rule.

        The space is here as well because it needs no quoting and so
        would pass either way; it pins the parsing of the scan output
        and of files.txt, both of which are whitespace-sensitive in a
        way the paths above are not.
        """
        names = ['docs/back\\slash.md', 'docs/quote".md', 'docs/a b.md',
                 'docs/caf\u00e9.md']
        result = self._run(dict((n, self.BACKTICK) for n in names))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(sorted(result.rendered), sorted(names))

    def test_a_backslash_path_carrying_a_tilde_fence_is_refused(self):
        """Dropping such a path loses a refusal, not just a lint.

        A file the scan never reads cannot be refused either, so the
        quoting bug hid the tilde and spaced rules as well as the
        selection. Nothing else in the repository is lintable, so a
        silent drop here would print "nothing to lint" and exit 0.
        """
        result = self._run({'docs/back\\slash.md': self.TILDE})
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn('docs/back\\slash.md', result.stderr)
        self.assertIn('use a backtick fence', result.stderr)
        self.assertNotIn('nothing to lint', result.stdout)

    def test_a_line_starting_with_a_tilde_is_not_a_fence(self):
        """Under three characters is not a fence, tildes included.

        The backtick side of this is covered by the info-string rule,
        which rejects a line carrying a code span. A tilde has no such
        rule, so only the length minimum stops `~/.config` at the
        start of a line from opening a fence that swallows every
        diagram below it.
        """
        result = self._run({'docs/x.md': (
            '# P\n\n~/.config is read at startup.\n\n' + self.BACKTICK
        )})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.rendered, ['docs/x.md'])

    def test_this_repository_is_linted_as_a_fence_match_expects(self):
        """Real content, not a fixture, and against a second opinion.

        Every other case here is synthetic, which cannot catch a scan
        that has started refusing ordinary prose -- and prose about
        fences is exactly what this repository's own markdown is full
        of, because this is where the rules get written about.

        Two properties, both measured against the whole tracked tree.
        The script exits zero with nothing on stderr, so a fence
        landing in these documents in one of the four shapes mmdc
        cannot read fails here rather than in the fleet. And what it
        selected equals what MERMAID_FENCE_RE above selects, so the
        stateful scan and the narrow line match that the mermaid-lint-ci
        criterion uses agree on real content. A file that legitimately
        made them differ -- a nested example in a file with no other
        diagram -- fails here and wants a human to look, which is the
        point.

        The agreement used to be over the negative: this repository
        carried no mermaid fence at all, so nothing was selected and
        the stronger half of the claim -- that the two agree over
        files that *do* contain diagrams -- was untestable here. That
        changed when tests/fixtures/mermaid/valid.md landed to give
        .github/workflows/mermaid-lint.yml a reason to start a
        container (#281), so the selection is now non-empty and is
        itself guarded against emptying out again.

        The expectation subtracts tools/mermaid-lint-exclude as well
        as REVIEWS.md, because the script does. The excluded fixture
        is broken on purpose and would otherwise be selected, rendered
        and reported as the failure it is -- which is what the lane's
        second step asks for by name, and exactly what the tree walk
        must not do.
        """
        root = REPO_ROOT
        # -z and a NUL split, the same listing the script uses. Neither
        # quotePath nor a whitespace split survives a path with a space
        # in it, and building the expectation with the weaker of the
        # two would compare the script against nonsense.
        excludes = []
        with open(os.path.join(root, 'tools/mermaid-lint-exclude')) as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith('#'):
                    excludes.append(':(exclude,literal)' + line)
        self.assertTrue(
            excludes,
            'tools/mermaid-lint-exclude excludes nothing, so this no '
            'longer checks that the script reads it')

        tracked = [n for n in subprocess.run(
            ['git', 'ls-files', '-z', '*.md', ':(exclude)REVIEWS.md']
            + excludes,
            cwd=root, check=True, stdout=subprocess.PIPE,
            universal_newlines=True).stdout.split('\0') if n]

        expected = []
        for name in tracked:
            path = os.path.join(root, name)
            if not os.path.exists(path):
                continue
            with open(path, errors='replace') as f:
                if any(MERMAID_FENCE_RE.match(line) for line in f):
                    expected.append(name)

        result = self._invoke(root, (), 0)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, '')
        self.assertTrue(tracked, 'no tracked markdown to check against')
        # Non-empty now, and kept that way: if the diagram fixture ever
        # stops being selected, the lane stops starting a container and
        # the container half of the script goes back to being tested
        # nowhere, which is the state #281 was filed about.
        self.assertTrue(
            expected,
            'no tracked markdown contains a mermaid diagram, so the '
            'mermaid-lint lane starts no container and the renderer is '
            'again untested (see tests/fixtures/mermaid/valid.md)')
        self.assertEqual(sorted(result.rendered), sorted(expected))

    def test_the_diagram_fixture_carries_both_awkward_types(self):
        """Both of the types that forced the container, not just one.

        tests/fixtures/mermaid/valid.md exists to make the lane start a
        container, and it carries a flowchart and a stateDiagram-v2
        because those are the two mermaid's own parse() under plain
        node throws "DOMPurify.addHook is not a function" for -- the
        reason the lint renders in a container rather than checking
        syntax in node, written up in tools/mermaid-lint.sh and in
        docs/actions.md.

        A fixture that lost one of them would still start a container
        and still look like a covered lane, while the renderer stopped
        being exercised on the type a DOM-free checker would have to
        get right. That is the claim the two diagrams make, so it is
        held here rather than left to the comment.
        """
        with open(os.path.join(REPO_ROOT,
                               'tests/fixtures/mermaid/valid.md')) as f:
            fixture = f.read()
        for kind in ('flowchart', 'stateDiagram-v2'):
            with self.subTest(kind=kind):
                self.assertRegex(
                    fixture, r'(?m)^```mermaid\n%s\b' % re.escape(kind),
                    'tests/fixtures/mermaid/valid.md no longer opens a '
                    'linted fence with a %s, so the lane stops rendering '
                    'one of the two types that put this lint in a '
                    'container' % kind)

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
        echo = script.index('cat "${output}"')
        self.assertLess(
            guard, echo,
            'the workflow-command check runs after the output is echoed, so '
            'it can only report an injection the runner has already acted on')
        fence = script.index('::stop-commands::${fence}')
        self.assertLess(fence, echo, 'the echo is not fenced')
        self.assertLess(echo, script.index('::${fence}::'),
                        'the fence is closed before the output is echoed')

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

    def test_a_closed_tilde_fence_lets_a_diagram_below_it_open(self):
        result = self._run({'docs/x.md': (
            '# P\n\n~~~text\nnot a diagram\n~~~\n\n' + self.TILDE
        )})
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn('use a backtick fence', result.stderr)

    def test_a_path_keeping_a_leading_or_trailing_space_is_scanned(self):
        """The NUL listing is undone if the scan output is not NUL too.

        The scan hands bash `kind:line:name` records, and a default
        `read` strips leading and trailing IFS whitespace from the
        name. So a tracked path that begins or ends with a space was
        listed correctly, scanned correctly, and then handed to the
        renderer under a name matching no file -- the quoting fix
        undone one step later.
        """
        names = [' lead.md', 'trail .md']
        result = self._run(dict((n, self.BACKTICK) for n in names))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(sorted(result.rendered), sorted(names))

    def test_a_newline_in_a_path_is_refused_not_truncated(self):
        """Refused, because the container side cannot carry it.

        files.txt is newline delimited and the loop reading it inside
        the image is POSIX sh, which has no `read -d` to switch. Such
        a path was split across two scan records, the first truncated
        and the second dropped, so the diagram went unlinted and a
        name matching no file reached the renderer. Naming it makes
        the run red instead, which is the rule the tilde and spaced
        refusals follow.
        """
        result = self._run({'new\nline.md': self.BACKTICK})
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn('a newline in the path', result.stderr)
        self.assertEqual(result.rendered, [])

    def test_a_spaced_tilde_fence_gets_one_remedy(self):
        """Both faults at once, or the author fixes it twice.

        Classified as merely spaced, the remedy is "remove the space",
        which leaves a tilde fence the next run refuses -- the round
        trip the fall-through design exists to avoid. The fence
        character is therefore tested before the info string.
        """
        result = self._run({'docs/x.md': (
            '# P\n\n~~~ mermaid\nflowchart TB\n~~~\n'
        )})
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn('spaced tilde fence', result.stderr)
        self.assertIn('backtick fence with no space', result.stderr)
        self.assertNotIn('remove the space', result.stderr)

    def test_a_blockquoted_fence_is_skipped_and_that_is_deliberate(self):
        """A documented blind spot, pinned so a change to it is seen.

        The scan does not look past a leading ">", so the fence is
        neither selected nor refused. GitHub renders it and mmdc
        reports "No mermaid charts found" for the same file, so unlike
        the indented-list case this one does fail open. It is left
        that way because the audit's MERMAID_FENCE_RE does not match
        such a line either -- the two halves agree, so no repository
        is called covered for a diagram nothing renders -- and because
        refusing one means ruling on a fence nested inside a
        blockquoted fence. The mermaid-lint template's README in
        shakenfist/development and that repository's
        docs/audits/mermaid-lint-ci.md both say so.

        If this case ever starts failing, the scanner has grown an
        opinion about blockquotes and those two documents need to
        stop saying it has not.
        """
        result = self._run({'docs/x.md': (
            '# P\n\n> ```mermaid\n> flowchart TB\n>   a --> b\n> ```\n'
        )})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.rendered, [])
        self.assertIn('nothing to lint', result.stdout)

    def test_a_blockquoted_fence_does_not_disturb_a_real_one(self):
        """Skipping it must not leave a fence open across the file.

        The blockquoted line is dropped before any fence bookkeeping,
        so a diagram below it is still selected. Were it to open a
        fence instead, everything after would be read as fence content
        and go unlinted behind an exit 0.
        """
        result = self._run({'docs/x.md': (
            '# P\n\n> ```mermaid\n> flowchart TB\n> ```\n\n'
            + self.BACKTICK
        )})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.rendered, ['docs/x.md'])

    def test_every_refusal_in_a_file_is_reported(self):
        """One run, every offending fence -- not one per run.

        Reporting only the first would make an author fix a fence,
        re-run the lane and be told about the next: the same round
        trip the refusals fall through to the render step to avoid.
        The selection stays deduped, because each selected name
        becomes an operand for the renderer.
        """
        result = self._run({'docs/x.md': (
            '# P\n\n~~~mermaid\nflowchart TB\n~~~\n\n'
            'text\n\n~~~mermaid\nflowchart TB\n~~~\n\n'
            '``` mermaid\nflowchart TB\n```\n'
        )})
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn('docs/x.md:3:', result.stderr)
        self.assertIn('docs/x.md:9:', result.stderr)
        self.assertIn('docs/x.md:13:', result.stderr)
        self.assertIn('remove the space', result.stderr)

    def test_a_file_with_two_diagrams_is_rendered_once(self):
        """The dedupe the refusals no longer have.

        files.txt is the renderer's operand list, so a file named
        twice starts a second render of the same content.
        """
        result = self._run({'docs/x.md': self.BACKTICK + '\n' +
                            self.BACKTICK})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.rendered, ['docs/x.md'])

    def test_a_fence_indented_inside_a_list_item_is_still_linted(self):
        """Four spaces is a list item far more often than a quote.

        The scan does not model indented code blocks, deliberately: a
        fence indented under a list item is an ordinary diagram, and
        skipping it would fail open on real content to spare a rarer
        false positive. The mermaid-lint template's README in
        shakenfist/development documents the consequence -- quote a
        fence by nesting, not by indenting.
        """
        result = self._run({'docs/x.md': (
            '# P\n\n- item\n\n    ```mermaid\n    flowchart TB\n'
            '      a --> b\n    ```\n'
        )})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('Linting 1 file(s)', result.stdout)

    def test_a_failed_listing_is_not_an_empty_run(self):
        """A process substitution loses git's status; a file keeps it.

        Before the listing was written to a file with the status
        checked, an ls-files that failed after rev-parse had
        succeeded left the candidate list empty, printed "nothing to
        lint" and exited 0 -- measured, by giving git a pathspec it
        rejects. That is the fail-open shape this whole lane exists
        to prevent, and the awk scan was already guarded this way.

        A truncated index is the break that isolates the two: it does
        not stop `git rev-parse --show-toplevel`, which reads no
        index, and it does stop `git ls-files`. Breaking git some
        other way tends to fail both, which makes the case pass on
        the earlier exit and assert nothing about this one.
        """
        env = dict(os.environ)
        env['GIT_CONFIG_GLOBAL'] = os.devnull
        env['GIT_CONFIG_SYSTEM'] = os.devnull

        with tempfile.TemporaryDirectory() as repo:
            subprocess.run(['git', 'init', '-q', repo],
                           check=True, env=env)
            with open(os.path.join(repo, 'x.md'), 'w') as f:
                f.write(self.BACKTICK)
            subprocess.run(['git', 'add', '-A'], cwd=repo,
                           check=True, env=env)

            # Confirm the premise rather than assuming it, so this
            # cannot quietly become a test of the rev-parse path.
            with open(os.path.join(repo, '.git', 'index'), 'wb') as f:
                f.write(b'GARBAGE')
            self.assertEqual(subprocess.run(
                ['git', 'rev-parse', '--show-toplevel'], cwd=repo,
                env=env, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL).returncode, 0)
            self.assertNotEqual(subprocess.run(
                ['git', 'ls-files', '-z', '*.md'], cwd=repo, env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL).returncode, 0)

            result = self._invoke(repo, (), 0, env)

        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn('could not list', result.stderr)
        self.assertNotIn('nothing to lint', result.stdout)
        self.assertFalse(result.docker_ran)

    def test_a_four_backtick_fence_is_refused(self):
        """CommonMark opens on three backticks or more; mmdc reads three.

        GitHub renders a ````mermaid block as a diagram and mmdc finds
        no chart in it, so the file used to be selected, sent to the
        renderer, and reported ok inside the "Linting N file(s)"
        count -- a diagram nobody rendered, wearing the shape of one
        that rendered cleanly. Worse than a skip, and measured
        against the pinned image rather than assumed.
        """
        result = self._run({'docs/x.md': self.BACKTICK.replace(
            '```', '````')})
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn('docs/x.md:3:', result.stderr)
        self.assertIn('use exactly three', result.stderr)
        self.assertEqual(result.rendered, [])
        self.assertFalse(result.docker_ran)

    def test_a_trailing_info_word_is_refused(self):
        """GitHub takes the first info word; mmdc matches the whole one.

        So ```mermaid title=x renders on GitHub and reads as nothing
        in mmdc -- the same silent pass as the four-backtick case,
        and the same fix.
        """
        result = self._run({'docs/x.md': self.BACKTICK.replace(
            '```mermaid', '```mermaid title=x')})
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn('make it exactly mermaid', result.stderr)
        self.assertEqual(result.rendered, [])

    def test_trailing_whitespace_alone_is_not_an_extra_word(self):
        """The info string is trimmed at both ends before comparison.

        mmdc reads ```mermaid followed by spaces perfectly well, so
        refusing one would be a false red on a file a stray editor
        setting touched.
        """
        result = self._run({'docs/x.md': self.BACKTICK.replace(
            '```mermaid', '```mermaid   ')})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.rendered, ['docs/x.md'])

    def test_two_faults_in_one_fence_get_the_target_form(self):
        """One remedy that reaches the linted form, not the first of two.

        Told only "use exactly three backticks", the author of a
        ```` mermaid extra fence re-runs into the next fault in the
        same fence. The combined case states the target instead.
        """
        result = self._run({'docs/x.md': (
            '# P\n\n```` mermaid extra\nflowchart TB\n  a --> b\n````\n'
        )})
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn('exactly three backticks followed by mermaid',
                      result.stderr)
        self.assertNotIn('use exactly three\n', result.stderr)
        self.assertEqual(result.rendered, [])

    def test_a_long_tilde_fence_gets_the_target_form_too(self):
        """"Use a backtick fence" alone would yield ````mermaid."""
        result = self._run({'docs/x.md': (
            '# P\n\n~~~~mermaid\nflowchart TB\n~~~~\n'
        )})
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn('exactly three backticks followed by mermaid',
                      result.stderr)

    def test_a_long_outer_fence_still_quotes_an_example(self):
        """The nesting convention must survive the length rule.

        An outer ````markdown fence carries a non-mermaid info string,
        so it is never classified and the length rule never sees it.
        Were it otherwise, every page documenting these rules would
        refuse itself.
        """
        result = self._run({'docs/x.md': (
            '# P\n\n`````markdown\n````mermaid\nflowchart TB\n````\n'
            '`````\n\n' + self.BACKTICK
        )})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.rendered, ['docs/x.md'])

    def test_reviews_md_is_skipped_by_the_tree_walk(self):
        """The script's exclusion must match the workflow's.

        mermaid-lint.yml filters REVIEWS.md out of its triggers, so
        the lane never runs on the pull request that changes it. The
        script lints the whole tree, so without the matching exclusion
        a diagram landing there merges green and then fails whichever
        unrelated markdown pull request comes next, naming a file that
        author never touched -- and fails every developer's pre-push
        audit the same way.
        """
        result = self._run({
            'REVIEWS.md': self.TILDE,
            'docs/x.md': self.BACKTICK,
        })
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.rendered, ['docs/x.md'])
        self.assertNotIn('REVIEWS.md', result.stderr)

    def test_reviews_md_is_still_linted_when_named(self):
        """Excluded from the walk, not from the script.

        The exclusion is about what the lane goes looking for, not
        about what it is able to read: a person who wants the file
        checked says so, and gets the ordinary answer.
        """
        result = self._run({'REVIEWS.md': self.TILDE},
                           args=('REVIEWS.md',))
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn('REVIEWS.md', result.stderr)
        self.assertIn('use a backtick fence', result.stderr)

    def test_only_the_root_reviews_md_is_skipped(self):
        """The pathspec is a literal, like the workflow's pattern.

        `!REVIEWS.md` in a GitHub path filter means the file at the
        root. A pathspec that also swallowed docs/REVIEWS.md would
        stop linting an ordinary documentation page whose name
        happened to collide.
        """
        result = self._run({
            'REVIEWS.md': self.BACKTICK,
            'docs/REVIEWS.md': self.BACKTICK,
        })
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.rendered, ['docs/REVIEWS.md'])

    def test_a_repository_local_exclusion_drops_a_tree(self):
        """The case the file exists for: an imported tree.

        shakenfist/shakenfist syncs 664 markdown files from the
        sibling repositories into docs/components/ hourly and forbids
        editing them, so a diagram broken upstream would fail that
        repository's lane naming a file whose author cannot fix it.
        The exclusion has to reach everything beneath the directory,
        not only a file of that name.
        """
        result = self._run({
            'tools/mermaid-lint-exclude': 'docs/components\n',
            'docs/components/instar/x.md': self.TILDE,
            'docs/x.md': self.BACKTICK,
        })
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.rendered, ['docs/x.md'])

    def test_an_excluded_path_is_named_in_the_output(self):
        """A lane is trusted in proportion to what it says it skipped.

        The exclusion is invisible in a green run otherwise, which is
        how a tree stays unlinted for a release without anyone
        choosing that.
        """
        result = self._run({
            'tools/mermaid-lint-exclude': 'docs/components\n',
            'docs/components/x.md': self.BACKTICK,
            'docs/x.md': self.BACKTICK,
        })
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('excluding docs/components', result.stdout)

    def test_an_exclusion_matching_nothing_fails_the_run(self):
        """A misspelled path excludes nothing and looks identical.

        Deliberately stricter than the built-in REVIEWS.md pathspec,
        which a repository keeps whether or not the file exists. This
        file is for a tree that is already here, so a line that drops
        nothing is a typo rather than an anticipation -- and a typo
        that merely does nothing leaves the tree linted while the file
        says it is not.
        """
        result = self._run({
            'tools/mermaid-lint-exclude': 'docs/componets\n',
            'docs/x.md': self.BACKTICK,
        })
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn('excludes nothing tracked', result.stderr)
        self.assertIn('remove the line', result.stderr)
        self.assertIn('docs/componets', result.stderr)
        self.assertFalse(result.docker_ran)

    def test_comments_and_blank_lines_are_ignored(self):
        """The file is meant to say why, which needs comments.

        A '#' line read as a path would match nothing and, given the
        rule above, fail every run of a repository that documented its
        own exclusion.
        """
        result = self._run({
            'tools/mermaid-lint-exclude': (
                '# Imported hourly; fixed upstream.\n'
                '\n'
                '  docs/components  \n'
            ),
            'docs/components/x.md': self.TILDE,
            'docs/x.md': self.BACKTICK,
        })
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.rendered, ['docs/x.md'])

    def test_an_excluded_path_is_still_linted_when_named(self):
        """Excluded from the walk, not from the script.

        The same rule REVIEWS.md follows: somebody who wants the file
        checked says so and gets the ordinary answer. Fixing a diagram
        in an imported tree means running the lane over it by hand
        before pushing the fix to the repository it came from.
        """
        result = self._run({
            'tools/mermaid-lint-exclude': 'docs/components\n',
            'docs/components/x.md': self.TILDE,
        }, args=('docs/components/x.md',))
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn('use a backtick fence', result.stderr)

    def test_a_crlf_exclude_file_names_the_path_it_looks_like(self):
        """A carriage return would make every line match nothing.

        And now that a line matching nothing is fatal, a file saved on
        Windows would fail every run rather than silently linting the
        excluded tree.
        """
        result = self._run({
            'tools/mermaid-lint-exclude': 'docs/components\r\n',
            'docs/components/x.md': self.TILDE,
            'docs/x.md': self.BACKTICK,
        })
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.rendered, ['docs/x.md'])

    def test_a_final_line_without_a_newline_is_read(self):
        """An editor that does not terminate the last line.

        `read` returns non-zero on such a line having set it, so a
        loop conditioned on the status alone drops it -- the whole
        exclusion, silently, in the direction of linting a tree the
        repository said not to.
        """
        result = self._run({
            'tools/mermaid-lint-exclude': 'docs/components',
            'docs/components/x.md': self.TILDE,
            'docs/x.md': self.BACKTICK,
        })
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.rendered, ['docs/x.md'])

    def test_no_exclude_file_is_silence_rather_than_an_error(self):
        """The file is optional; most repositories have nothing to drop."""
        result = self._run({'docs/x.md': self.BACKTICK})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn('excluding', result.stdout)

    def test_a_line_of_pathspec_magic_is_refused(self):
        """The fail-open the :(literal) magic exists to close.

        Interpolated bare, ':(exclude)docs/components' is a pathspec
        rather than a path. git lists the whole tree for an
        only-negative pathspec, so the match check passes, and the
        exclusion becomes ':(exclude):(exclude)docs/components', which
        excludes nothing -- a run that says it skipped a tree it read.
        """
        result = self._run({
            'tools/mermaid-lint-exclude': ':(exclude)docs/components\n',
            'docs/components/x.md': self.TILDE,
            'docs/x.md': self.BACKTICK,
        })
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn('excludes nothing tracked', result.stderr)
        self.assertIn('remove the line', result.stderr)
        self.assertFalse(result.docker_ran)

    def test_a_glob_is_refused(self):
        """Same shape, and the one a repository is likelier to try.

        A '*' in a git pathspec crosses a '/', so 'docs/*.md' reaches
        further than it reads. Refused rather than honoured, because a
        line whose meaning is not its text is what this file cannot
        afford.
        """
        result = self._run({
            'tools/mermaid-lint-exclude': 'docs/*.md\n',
            'docs/nested/x.md': self.TILDE,
            'docs/x.md': self.BACKTICK,
        })
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn('excludes nothing tracked', result.stderr)
        self.assertIn('remove the line', result.stderr)

    def test_a_hash_inside_a_path_is_not_a_comment(self):
        """git allows '#' in a path, so a comment is a whole line.

        Truncating at the first '#' would turn 'docs#x' into 'docs':
        tracked, so every check passes, and the whole documentation
        tree goes unlinted behind a green run. The tilde fence in the
        excluded tree is what makes the widening visible -- if 'docs'
        were excluded instead, docs#x/y.md would be linted and refused.
        """
        result = self._run({
            'tools/mermaid-lint-exclude': 'docs#x\n',
            'docs#x/y.md': self.TILDE,
            'docs/z.md': self.BACKTICK,
        })
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.rendered, ['docs/z.md'])

    def test_an_exclusion_dropping_no_markdown_fails_the_run(self):
        """Matching the index is not the same as dropping a candidate.

        The list this subtracts from holds markdown alone, so a line
        naming a tree of tracked images excludes nothing from the lane
        while reading, in a green run, exactly like one that excluded
        a tree.
        """
        result = self._run({
            'tools/mermaid-lint-exclude': 'docs/img\n',
            'docs/img/y.png': 'not markdown\n',
            'docs/x.md': self.BACKTICK,
        })
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn('excludes no tracked markdown', result.stderr)
        self.assertIn('remove the line', result.stderr)
        self.assertIn('docs/img', result.stderr)
        self.assertFalse(result.docker_ran)

    def test_a_path_git_refuses_says_so(self):
        """A rejected pathspec is a different fault from an empty match.

        Both stop the run, but one is a typo in a path and the other
        is not a path at all, and the message someone reads in CI
        output is this script's rather than git's.
        """
        result = self._run({
            'tools/mermaid-lint-exclude': '/etc/passwd\n',
            'docs/x.md': self.BACKTICK,
        })
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn('not a usable path', result.stderr)
        # The fix, not just the fault: these fail the pull request of
        # whoever next touched a markdown file, who did not write the
        # line and has to be told what to do about it.
        self.assertIn('remove the line', result.stderr)
        self.assertFalse(result.docker_ran)

    def test_an_untracked_exclude_file_fails_the_run(self):
        """Everything else this script trusts comes from the index.

        Honouring an untracked copy would narrow one developer's run
        while CI, which only ever has tracked content, reads the whole
        tree. Ignoring it silently is the same disagreement the other
        way round, so say which it is.
        """
        result = self._run({'docs/components/x.md': self.BACKTICK}, untracked={
            'tools/mermaid-lint-exclude': 'docs/components\n',
        })
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn('not tracked', result.stderr)
        self.assertFalse(result.docker_ran)

    def test_every_line_of_the_file_takes_effect(self):
        """A repository with two imported trees, not one.

        A loop that honoured only the first or the last line would
        pass every single-line case above, and leave a tree linted
        that the file says is not.
        """
        result = self._run({
            'tools/mermaid-lint-exclude': 'docs/components\nvendor\n',
            'docs/components/x.md': self.TILDE,
            'vendor/y.md': self.TILDE,
            'docs/x.md': self.BACKTICK,
        })
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.rendered, ['docs/x.md'])

    def test_a_wildcard_in_a_real_path_stays_a_character(self):
        """The ',literal' on the exclusion, not only on the check.

        A line naming a tracked directory that happens to contain a
        '*' passes the literal match check either way. Only the
        exclusion pathspec decides what it then drops, and a trailing
        '*' crosses a '/' in a git pathspec: bare, 'docs/x*' takes
        docs/xy with it -- a sibling tree nobody named, unlinted in a
        green run that reported excluding one directory.
        """
        result = self._run({
            'tools/mermaid-lint-exclude': 'docs/x*\n',
            'docs/x*/p.md': self.TILDE,
            'docs/xy/q.md': self.BACKTICK,
        })
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.rendered, ['docs/xy/q.md'])

    def test_a_single_file_can_be_excluded(self):
        """The '!path' case the README documents for the path filter.

        A directory name reaching everything beneath it must not mean
        a file name reaches further than itself.
        """
        result = self._run({
            'tools/mermaid-lint-exclude': 'docs/imported.md\n',
            'docs/imported.md': self.TILDE,
            'docs/imported-notes.md': self.BACKTICK,
        })
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.rendered, ['docs/imported-notes.md'])

    def test_an_unrecognised_scan_record_is_not_dropped(self):
        """A kind the reader does not know is loud, not silent.

        The dispatch had no default branch, so a record that was
        malformed, truncated, or carried a kind from a later version
        of the scan matched nothing and was discarded: the selection
        stayed empty, the run printed "nothing to lint" and exited 0,
        over a repository that does contain a diagram. That is the
        fail-open shape every other decision in this script checks
        for explicitly.
        """
        result = self._run({'docs/x.md': self.BACKTICK},
                           awk_stub=self.AWK_UNKNOWN_KIND)
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn('unparsable scan record', result.stderr)
        self.assertIn('wat:3:docs/x.md', result.stderr)
        self.assertNotIn('nothing to lint', result.stdout)
        self.assertFalse(result.docker_ran)

    def test_a_truncated_scan_is_not_an_empty_tree(self):
        """A scan that stopped early must not read as a clean run.

        read -d '' discards a record carrying no terminator without
        entering the loop, so a scan cut off anywhere -- awk killed,
        the workdir full -- selects nothing and looks exactly like a
        tree with no diagrams in it. The scan's end-of-output marker
        is what separates the two; this removes it and leaves the
        rest of the scan intact.
        """
        result = self._run({'docs/x.md': self.BACKTICK},
                           awk_stub=self.AWK_NO_SENTINEL)
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn('did not complete', result.stderr)
        self.assertNotIn('nothing to lint', result.stdout)
        self.assertFalse(result.docker_ran)

    def test_a_scan_that_emitted_no_nul_fails_loudly(self):
        """The protocol does not quietly collapse on a stranger awk.

        Every awk on the fleet -- gawk 5.2, mawk 1.3.4, busybox 1.37
        -- emits a zero byte for a numeric 0 under %c, so this is not
        a live defect. It is pinned anyway, because the consequence
        if an awk somewhere did not is the whole tree going unlinted
        behind a green run, and the marker check that makes that loud
        is cheap enough to keep honest.
        """
        result = self._run({'docs/x.md': self.BACKTICK},
                           awk_stub=self.AWK_NO_NUL)
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn('did not complete', result.stderr)
        self.assertNotIn('nothing to lint', result.stdout)
        self.assertFalse(result.docker_ran)

    def test_a_file_named_twice_is_rendered_once(self):
        """The dedupe comment has to be true of the argument list too.

        awk opens a repeated operand twice and the scan's own dedupe
        flag resets at FNR == 1, so naming one file twice put it in
        the selection twice, started two renders of the same content
        and reported every refusal in it twice. The named candidates
        are deduped as they are collected instead.
        """
        result = self._run({'docs/x.md': self.BACKTICK},
                           args=('docs/x.md', 'docs/x.md'))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.rendered, ['docs/x.md'])
        self.assertIn('Linting 1 file(s)', result.stdout)

    def test_two_spellings_of_one_path_dedupe_too(self):
        """The key is the resolved path, not the argument.

        './docs/x.md' and 'docs/x.md' name one file, and a dedupe
        keyed on the argument would miss it -- which is the spelling
        a shell completion or a wrapper is most likely to produce.
        """
        result = self._run({'docs/x.md': self.BACKTICK},
                           args=('docs/x.md', './docs/x.md'))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.rendered, ['docs/x.md'])

    def test_a_named_file_resolves_from_a_subdirectory(self):
        """The case realpath --relative-to and the late cd exist for.

        Everything downstream of the scan -- the /src mount, the
        paths in files.txt, the names printed -- is relative to the
        repository root, so a name given relative to the caller's
        directory has to be rewritten before any of it. Run from
        docs/, 'x.md' is docs/x.md; a script that passed the
        argument through would hand the renderer a path matching no
        file and report ok having rendered nothing.
        """
        result = self._run({'docs/x.md': self.BACKTICK},
                           args=('x.md',), subdir='docs')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.rendered, ['docs/x.md'])

    def test_a_refusal_from_a_subdirectory_names_the_repository_path(self):
        """And the message names the file from the root, not the cwd."""
        result = self._run({'docs/x.md': self.TILDE},
                           args=('x.md',), subdir='docs')
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn('docs/x.md', result.stderr)

    def test_a_path_outside_the_repository_is_refused(self):
        """Not silently linted against the wrong root.

        The /src mount is the repository, so a file above it is not
        reachable from inside the container: the name would resolve
        to '../something', the renderer would find nothing there and
        the run would report ok. It is an error instead.
        """
        with tempfile.TemporaryDirectory() as outside:
            stray = os.path.join(outside, 'stray.md')
            with open(stray, 'w') as f:
                f.write(self.BACKTICK)
            result = self._run({'docs/x.md': self.BACKTICK},
                               args=(stray,))
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn('outside the repository', result.stderr)
        self.assertFalse(result.docker_ran)

    def test_a_candidate_staged_for_deletion_is_skipped(self):
        """The index still lists it; there is nothing left to render.

        git ls-files reports a path deleted from the working tree but
        not from the index, and handing that name to the renderer
        would be a FAIL against a file the commit removes. The rest
        of the tree is still linted, which is what distinguishes
        this from the listing failing.
        """
        result = self._run({'docs/x.md': self.BACKTICK,
                            'docs/gone.md': self.BACKTICK},
                           removed=('docs/gone.md',))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.rendered, ['docs/x.md'])

    def test_a_repository_with_no_markdown_at_all_passes(self):
        """The branch where the scan does not run.

        With nothing to scan there is no awk invocation, so the
        end-of-output marker the reader insists on has to be written
        by hand -- and if it is not, a repository carrying no
        markdown fails the lane it is supposed to pass silently.
        This is the one case that separates "no scan was needed"
        from "the scan did not finish".
        """
        result = self._run({'src/main.py': 'x = 1\n'})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('nothing to lint', result.stdout)
        self.assertFalse(result.docker_ran)

    def test_container_output_cannot_open_a_workflow_command(self):
        """Diagram content must not reach the log command parser.

        mmdc quotes the offending diagram source in a parse error --
        the whole block of it when it cannot detect the diagram type
        -- so those lines carry repository content, which is
        attacker-influenced on an approved fork pull request. The
        Actions runner strips leading whitespace before matching a
        workflow command, so indenting with spaces alone let a line
        of diagram text beginning '::error::' be executed as a
        command rather than shown.

        Asserted against the script's text because the sed runs
        inside the container, which the stub cannot reach: this is
        the regression that would silently reopen the hole, and it
        is a revert of one character class. The behaviour itself was
        checked by hand against the pinned image, with a diagram
        whose body is '::error::' and '::notice::' lines.
        """
        script = os.path.join(REPO_ROOT, 'tools', 'mermaid-lint.sh')
        with open(script) as f:
            body = f.read()
        indents = re.findall(r'\| sed "s/\^/([^/]*)/"', body)
        self.assertEqual(len(indents), 1, indents)
        self.assertNotEqual(indents[0].strip(), '',
                            'the container indent is whitespace only, so a '
                            'line of diagram text beginning "::" reaches '
                            'the runner as a workflow command')


if __name__ == '__main__':
    unittest.main()

# Copyright 2026 Michael Still and contributors

"""Tests for tools/probe-await-placement.py.

The probe decides whether a slim CI build can replay a preflight capacity abort
(shakenfist/actions#207). Nothing exercises that before merge -- it takes a real cluster
short of room -- so these tests are the only check on the semantics, which is what the
push audit's finding 1 was about: the detection this replaced asserted that it mentioned
await_placement, never what it concluded, and an inverted membership test passed it.

The three answers are not interchangeable. "no" says the module is there and documents no
such option. "unknown" says the probe could not find out, which is what a missing or
unloadable collection looks like, and is the case the previous expression reported as a
deliberate "no".
"""

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
import unittest.mock

import yaml

from tests import helpers


probe = helpers.load_script('tools/probe-await-placement.py', 'probe_await_placement')
SCRIPT = os.path.join(helpers.REPO_ROOT, 'tools', 'probe-await-placement.py')
MODULE = 'shakenfist.shakenfist.sf_instance'


def document(options):
    """An ansible-doc -j document for the module, with these option names."""
    return json.dumps({MODULE: {'doc': {'options': {name: {'type': 'bool'} for name in options}}}})


class VerdictTestCase(unittest.TestCase):
    """What each shape of ansible-doc output is read to mean."""

    def test_the_option_is_documented(self):
        answer, reason = probe.verdict(0, document(['await', 'await_placement']), '')
        self.assertEqual(probe.YES, answer)
        self.assertIn('await_placement', reason)

    def test_the_module_documents_no_such_option(self):
        answer, reason = probe.verdict(0, document(['await', 'await_timeout']), '')
        self.assertEqual(probe.NO, answer, 'a module that really has no await_placement must answer no')
        self.assertIn('no await_placement', reason)

    def test_a_missing_collection_is_unknown_not_no(self):
        """ansible-doc exits 0 printing {} for a module it cannot find.

        This is the finding: a zero exit and an opening brace do not make the answer
        about our module, and calling it "no" reports a broken collection as a
        deliberate choice, hiding a build that silently lost its replay.
        """
        answer, reason = probe.verdict(0, '{}\n', 'ERROR! module shakenfist.shakenfist.sf_instance not found')
        self.assertEqual(probe.UNKNOWN, answer)
        self.assertIn('missing or fails to load', reason)
        self.assertIn('not found', reason, 'the diagnostic ansible-doc wrote is dropped')

    def test_output_that_opens_like_json_and_is_not(self):
        """The other finding: this used to abort the play from inside a set_fact.

        from_json raises, a set_fact has no failed_when, so a probe whose whole purpose
        was to fail soft took the build down with it.
        """
        answer, reason = probe.verdict(0, '{ this is not json', '')
        self.assertEqual(probe.UNKNOWN, answer)
        self.assertIn('not JSON', reason)

    def test_a_non_zero_exit_is_unknown(self):
        answer, reason = probe.verdict(2, '', 'ERROR! something went wrong')
        self.assertEqual(probe.UNKNOWN, answer)
        self.assertIn('exited 2', reason)
        self.assertIn('something went wrong', reason)

    def test_a_non_zero_exit_with_no_diagnostic_still_explains_itself(self):
        answer, reason = probe.verdict(1, '', '')
        self.assertEqual(probe.UNKNOWN, answer)
        self.assertIn('no diagnostic', reason)

    def test_json_that_is_not_an_object(self):
        answer, reason = probe.verdict(0, '[]', '')
        self.assertEqual(probe.UNKNOWN, answer)
        self.assertIn('not an object', reason)

    def test_a_document_with_no_options_mapping(self):
        for shape in ({MODULE: {}}, {MODULE: {'doc': {}}}, {MODULE: {'doc': {'options': None}}},
                      {MODULE: {'doc': {'options': []}}}, {MODULE: {'doc': 'text'}}):
            with self.subTest(shape=shape):
                answer, reason = probe.verdict(0, json.dumps(shape), '')
                self.assertEqual(probe.UNKNOWN, answer,
                                 'a malformed document is not an answer about the option')
                self.assertIn('no options mapping', reason)

    def test_a_non_object_document_for_the_module(self):
        """A non-empty non-dict under the module key must not raise.

        An "or {}" chain survives None and {} but raises AttributeError on a list, a string
        or a number. That traceback leaves --annotate with a non-zero exit, and the CI step
        runs it under bash -e, so an odd ansible-doc would have failed the whole smoke build
        rather than degrading.
        """
        for shape in ({MODULE: None}, {MODULE: 'text'}, {MODULE: [1]}, {MODULE: 3}):
            with self.subTest(shape=shape):
                answer, reason = probe.verdict(0, json.dumps(shape), '')
                self.assertEqual(probe.UNKNOWN, answer)
                self.assertIn('not an object', reason)

    def test_output_which_is_not_utf8_is_an_answer(self):
        """subprocess.run decodes with errors='replace', so this reaches verdict() as text."""
        answer, reason = probe.verdict(0, '\ufffd\ufffd', '')
        self.assertEqual(probe.UNKNOWN, answer)
        self.assertIn('not JSON', reason)

    def test_another_module_is_not_this_one(self):
        answer, _ = probe.verdict(0, json.dumps({'other.other.thing': {'doc': {'options': {
            'await_placement': {}}}}}), '')
        self.assertEqual(probe.UNKNOWN, answer, 'another module documenting the option says nothing about ours')


class AnnotateTestCase(unittest.TestCase):
    """The workflow-command escaping, which no current caller can exercise.

    tail() collapses whitespace before the text reaches annotate(), so the newline escape is
    unreachable from the CLI today and the end-to-end test passed with it deleted. The
    defence is still worth keeping -- tail() is not obviously the only path and may stop
    being it -- so it is tested here instead of through main().
    """

    def test_it_escapes_the_characters_the_runner_unescapes(self):
        self.assertEqual('a%0Ab%25c', probe.annotate('a\nb%c'))

    def test_a_literal_escape_in_the_text_is_escaped(self):
        self.assertEqual('%250A', probe.annotate('%0A'))

    def test_a_percent_is_escaped_first(self):
        """Otherwise the % of an escape just written is escaped again.

        An input of '%0A' cannot show this -- both orders produce '%250A' -- so the input has
        to be text which the newline rule rewrites: a real newline, whose '%0A' must survive
        intact rather than becoming '%250A'.
        """
        self.assertEqual('a%0A', probe.annotate('a\n'))
        self.assertEqual('a%0Db%0Ac', probe.annotate('a\rb\nc'))

    def test_a_carriage_return_is_escaped(self):
        self.assertEqual('a%0Db', probe.annotate('a\rb'))


class ProbeTestCase(unittest.TestCase):
    """Running ansible-doc, which is only ever reached through a stand-in here."""

    def answer(self, returncode=0, stdout='', stderr=''):
        class Done(object):
            pass
        done = Done()
        done.returncode = returncode
        done.stdout = stdout
        done.stderr = stderr
        self.calls = []

        def run(argv, **kwargs):
            self.calls.append(argv)
            return done

        return run

    def test_it_asks_ansible_doc_for_json(self):
        answer, _ = probe.probe(run=self.answer(0, document(['await_placement'])))
        self.assertEqual(probe.YES, answer)
        self.assertEqual([['ansible-doc', '-t', 'module', '-j', MODULE]], self.calls)

    def test_ansible_doc_missing_is_unknown(self):
        def run(argv, **kwargs):
            raise OSError(2, 'No such file or directory')

        answer, reason = probe.probe(run=run)
        self.assertEqual(probe.UNKNOWN, answer, 'a runner without ansible-doc must not fail the build')
        self.assertIn('could not run ansible-doc', reason)


class MainTestCase(unittest.TestCase):
    """The two output modes, as the include and the CI step use them."""

    def run_script(self, args, path):
        """Run the script with a fake ansible-doc first on PATH."""
        environment = dict(os.environ, PATH=path + os.pathsep + os.environ['PATH'])
        return subprocess.run([sys.executable, SCRIPT] + args, capture_output=True, text=True,
                              check=False, env=environment)

    def fake_ansible_doc(self, stdout='', stderr='', returncode=0):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        directory = tmp.name
        script = os.path.join(directory, 'ansible-doc')
        with open(script, 'w') as f:
            f.write('#!/bin/sh\n')
            f.write('cat <<\'OUT\'\n%s\nOUT\n' % stdout)
            if stderr:
                f.write('cat >&2 <<\'ERR\'\n%s\nERR\n' % stderr)
            f.write('exit %d\n' % returncode)
        os.chmod(script, 0o755)
        return directory

    def test_the_answer_goes_to_stdout_for_ansible(self):
        path = self.fake_ansible_doc(stdout=document(['await_placement']))
        done = self.run_script([], path)
        self.assertEqual(0, done.returncode)
        self.assertEqual('yes', done.stdout.strip(), 'the playbook reads stdout, so it holds the word alone')
        self.assertIn('await_placement', done.stderr)

    def test_a_degraded_answer_still_exits_zero(self):
        path = self.fake_ansible_doc(stdout='{}', stderr='ERROR! not found')
        done = self.run_script([], path)
        self.assertEqual(0, done.returncode, 'refusing to answer is not an error; the build goes on')
        self.assertEqual('unknown', done.stdout.strip())

    def test_annotate_is_quiet_when_the_option_is_there(self):
        path = self.fake_ansible_doc(stdout=document(['await_placement']))
        done = self.run_script(['--annotate'], path)
        self.assertEqual(0, done.returncode)
        self.assertEqual('', done.stdout.strip(), 'a healthy build must raise no annotation')

    # The phrase each answer alone can produce, and the one it must not.
    SAYS = {'no': 'does not document', 'unknown': 'could not tell'}

    def test_annotate_warns_on_each_degraded_answer(self):
        for stdout, expected in ((document(['await']), 'no'), ('{}', 'unknown')):
            with self.subTest(answer=expected):
                path = self.fake_ansible_doc(stdout=stdout)
                done = self.run_script(['--annotate'], path)
                self.assertEqual(0, done.returncode, 'the annotation must not fail the step: a collection '
                                                     'without the option is expected on older branches')
                self.assertIn('::warning title=', done.stdout)
                self.assertIn(self.SAYS[expected], done.stdout)
                other = 'unknown' if expected == 'no' else 'no'
                self.assertNotIn(self.SAYS[other], done.stdout,
                                 'the annotation for %s reads like the one for %s; reporting "unknown" as a '
                                 'statement about the collection is the conflation finding 2 was about'
                                 % (expected, other))
                self.assertIn('#207', done.stdout, 'the annotation does not say where to read about it')
                self.assertEqual(1, len(done.stdout.strip().splitlines()),
                                 'an annotation spanning lines is truncated by the runner')

    def test_the_two_degraded_answers_have_different_titles(self):
        titles = {}
        for answer, stdout in (('no', document(['await'])), ('unknown', '{}')):
            done = self.run_script(['--annotate'], self.fake_ansible_doc(stdout=stdout))
            titles[answer] = done.stdout.split('::')[1]
        self.assertNotEqual(titles['no'], titles['unknown'],
                            'both degraded answers annotate under one title, so a broken collection is '
                            'indistinguishable from an old one in the annotations list')

    def test_a_probe_fault_cannot_fail_the_step(self):
        """A raising probe must still exit 0, because the CI step runs it under bash -e.

        The guards in verdict() are the real fix for the shapes we know about. This covers
        the ones we do not: main() must not let any exception out, or a probe fault becomes
        a failed smoke build, and on a merge that is the fleet rather than one branch.
        """
        def explode(module=None, run=None):
            raise RuntimeError('ansible-doc ate the disk')

        for args in ([], ['--annotate']):
            with self.subTest(args=args):
                with unittest.mock.patch.object(probe, 'probe', explode):
                    out = io.StringIO()
                    err = io.StringIO()
                    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                        status = probe.main(args)
                self.assertEqual(0, status, 'a raising probe exits non-zero and fails the step')
                written = out.getvalue() + err.getvalue()
                self.assertIn('RuntimeError', written, 'the fault is swallowed without saying what it was')
                self.assertIn('ate the disk', written)
                if not args:
                    self.assertEqual(probe.UNKNOWN, out.getvalue().strip().splitlines()[0])

    def test_output_which_is_not_utf8_reads_as_bad_output_not_a_fault(self):
        """errors='replace' keeps a decode failure a statement about ansible-doc's output.

        Without it the decode raises inside subprocess.run; main()'s handler would still
        exit 0, but the reason would blame the probe for what the output did.
        """
        directory = self.fake_ansible_doc(stdout='{}')
        with open(os.path.join(directory, 'ansible-doc'), 'wb') as f:
            f.write(b'#!/bin/sh\nprintf \'{"\\377\\376": 1}\'\n')
        os.chmod(os.path.join(directory, 'ansible-doc'), 0o755)
        done = self.run_script([], directory)
        self.assertEqual(0, done.returncode)
        self.assertEqual('unknown', done.stdout.strip())
        self.assertNotIn('the probe failed', done.stderr,
                         'a non-UTF-8 answer is reported as a probe fault rather than as bad output')

    def test_the_annotation_is_one_line_whatever_the_diagnostic(self):
        """A multi-line diagnostic is collapsed; the runner truncates an annotation at a newline."""
        path = self.fake_ansible_doc(stdout='{}', stderr='first line\nsecond line')
        done = self.run_script(['--annotate'], path)
        self.assertEqual(1, len(done.stdout.strip().splitlines()))
        self.assertIn('second line', done.stdout, 'the tail of the diagnostic is lost, not collapsed')


class BuildStepTestCase(unittest.TestCase):
    """That the CI step still asks, which is finding 3's whole fix.

    The fix is one line in a composite action, and nothing in CI can exercise this action
    before merge, so without this the line can be dropped or renamed silently and the only
    symptom is a degraded build nobody is told about. test_ci_apply_deploy_profile.py and
    test_ci_redeploy_check.py pin steps of this same action the same way.
    """

    ACTION = os.path.join(helpers.REPO_ROOT, 'build-smoke-cluster', 'action.yml')
    STEP = 'Build infrastructure'

    def step(self):
        with open(self.ACTION) as f:
            action = yaml.safe_load(f)
        for step in action['runs']['steps']:
            if step.get('name') == self.STEP:
                return step
        self.fail('%s has no "%s" step; this test is stale' % (self.ACTION, self.STEP))

    def test_the_build_step_raises_the_annotation(self):
        run = self.step()['run']
        self.assertIn('tools/probe-await-placement.py --annotate', run,
                      'the %s step no longer asks for the annotation, so a build which cannot replay a '
                      'preflight capacity abort reports nothing (#207)' % self.STEP)

    def test_it_asks_after_the_collection_is_installed(self):
        """Before the install there is no collection to ask about, so the answer would always degrade."""
        run = self.step()['run']
        self.assertLess(run.index('tools/install-collection.sh'),
                        run.index('tools/probe-await-placement.py'),
                        'the probe runs before the collection is installed, so it would always answer unknown')

    def test_the_annotation_is_not_silenced(self):
        run = self.step()['run']
        line = [ln for ln in run.splitlines() if 'probe-await-placement.py' in ln][0]
        self.assertNotIn('|| true', line, 'the probe cannot fail the step by contract, so silencing it here '
                                          'would only hide a genuinely broken probe')


if __name__ == '__main__':
    unittest.main()

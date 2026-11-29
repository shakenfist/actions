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

import json
import os
import subprocess
import sys
import tempfile
import unittest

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
                      {MODULE: None}, {MODULE: {'doc': {'options': []}}}):
            with self.subTest(shape=shape):
                answer, reason = probe.verdict(0, json.dumps(shape), '')
                self.assertEqual(probe.UNKNOWN, answer,
                                 'a malformed document is not an answer about the option')
                self.assertIn('no options mapping', reason)

    def test_another_module_is_not_this_one(self):
        answer, _ = probe.verdict(0, json.dumps({'other.other.thing': {'doc': {'options': {
            'await_placement': {}}}}}), '')
        self.assertEqual(probe.UNKNOWN, answer, 'another module documenting the option says nothing about ours')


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

    def test_annotate_warns_on_each_degraded_answer(self):
        for stdout, expected in ((document(['await']), 'no'), ('{}', 'unknown')):
            with self.subTest(answer=expected):
                path = self.fake_ansible_doc(stdout=stdout)
                done = self.run_script(['--annotate'], path)
                self.assertEqual(0, done.returncode, 'the annotation must not fail the step: a collection '
                                                     'without the option is expected on older branches')
                self.assertIn('::warning title=', done.stdout)
                self.assertIn(expected, done.stdout)
                self.assertIn('#207', done.stdout, 'the annotation does not say where to read about it')
                self.assertEqual(1, len(done.stdout.strip().splitlines()),
                                 'an annotation spanning lines is truncated by the runner')

    def test_the_annotation_escapes_a_newline_in_a_diagnostic(self):
        path = self.fake_ansible_doc(stdout='{}', stderr='first line\nsecond line')
        done = self.run_script(['--annotate'], path)
        self.assertEqual(1, len(done.stdout.strip().splitlines()))
        self.assertNotIn('second line\n', done.stdout)


if __name__ == '__main__':
    unittest.main()

"""Tests for tools/dnf.sh and dnf-wrapper/action.yml.

The wrapper only does anything while a mirror is failing, which a CI run
does not arrange on purpose, so a retry loop that had stopped retrying
would pass every ordinary run. A fake dnf plays each failure, in the
wording dnf itself uses.
"""

import os
import subprocess
import tempfile
import unittest

import yaml

from tests.helpers import REPO_ROOT


WRAPPER = os.path.join(REPO_ROOT, 'tools', 'dnf.sh')
ACTION_DIR = os.path.join(REPO_ROOT, 'dnf-wrapper')

# Takes one outcome per call from a queue, then DEFAULT for ever. A clean
# is recorded but takes nothing from the queue.
FAKE_DNF = r"""#!/usr/bin/env bash
printf '[%s]' "$@" >>"${FAKE_DIR}/calls"
echo >>"${FAKE_DIR}/calls"
echo "${LC_ALL:-unset}" >>"${FAKE_DIR}/locale"
if [ "$1" = clean ]; then
    exit "${FAKE_CLEAN_STATUS}"
fi
outcome="$(sed -n 1p "${FAKE_DIR}/outcomes")"
sed -i 1d "${FAKE_DIR}/outcomes"
case "${outcome:-${FAKE_DEFAULT}}" in
    ok) echo 'fake dnf: done' ;;
    mirror)
        cat "${FAKE_DIR}/message" >&2
        exit 1 ;;
    scriptlet)
        cat "${FAKE_DIR}/message" >&2
        echo 'Running transaction check'
        echo 'Running transaction'
        echo 'Error: Transaction failed' >&2
        exit 1 ;;
    midline)
        printf 'Failed to download metadata: [skipped] Running transaction\n'
        exit 1 ;;
    package)
        echo 'Error: Unable to find a match: nonesuch' >&2
        exit 42 ;;
esac
"""

FAKE_SUDO = r"""#!/usr/bin/env bash
echo "$*" >>"${FAKE_DIR}/sudo"
exec "$@"
"""

FAKE_ID = r"""#!/usr/bin/env bash
echo "${FAKE_UID}"
"""

# One message for each wording the wrapper matches, chosen so that no other
# wording matches it too. librepo's capitals differ between repomd.xml and
# the rest of the repodata. A payload can fail with no mention of mirrors,
# which is why dnf's own wrapping line is matched.
MIRROR_MESSAGES = {
    'dnf4 metadata': "Error: Failed to download metadata for repo 'appstream': Yum repo downloading error",
    'dnf5 metadata': "Failed to synchronize cache for repo 'appstream'",
    'librepo repodata': 'primary.xml.gz - Cannot download, all mirrors were already tried without success',
    'librepo repomd': 'Cannot download repodata/repomd.xml: All mirrors were tried',
    'dnf4 payload': 'Error downloading packages:\n  a.rpm: Status code: 404 for https://example/',
    'dnf5 payload': 'Failed to download packages\n Librepo error: Status code: 404 for https://example/',
}


class DnfTest(unittest.TestCase):
    def setUp(self):
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.bin = self.path('bin')
        os.mkdir(self.bin)
        for name, text in (('dnf', FAKE_DNF), ('sudo', FAKE_SUDO), ('id', FAKE_ID)):
            fake = os.path.join(self.bin, name)
            with open(fake, 'w') as f:
                f.write(text)
            os.chmod(fake, 0o755)

    def path(self, name):
        return os.path.join(self.dir, name)

    def lines(self, name):
        if not os.path.exists(self.path(name)):
            return []
        with open(self.path(name)) as f:
            return f.read().splitlines()

    def run_wrapper(self, *args, outcomes=(), default='ok', message=None, uid=0, clean_status=0, **env):
        for name in ('calls', 'locale', 'sudo'):
            if os.path.exists(self.path(name)):
                os.unlink(self.path(name))
        with open(self.path('outcomes'), 'w') as f:
            f.write(''.join(outcome + '\n' for outcome in outcomes))
        with open(self.path('message'), 'w') as f:
            f.write((message or MIRROR_MESSAGES['dnf4 metadata']) + '\n')
        environment = {
            'PATH': self.bin + os.pathsep + os.environ['PATH'], 'TMPDIR': self.dir,
            'FAKE_DIR': self.dir, 'FAKE_DEFAULT': default, 'FAKE_UID': str(uid),
            'FAKE_CLEAN_STATUS': str(clean_status), 'DNF_RETRY_INTERVAL': '0', **env}
        # None removes a variable, to reach the script's own default.
        environment = {k: v for k, v in environment.items() if v is not None}
        result = subprocess.run([WRAPPER, *args], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, timeout=30, env=environment)
        return result.returncode, result.stdout

    def test_success_runs_once_with_the_arguments_unchanged(self):
        status, out = self.run_wrapper('install', '-y', '--setopt=install_weak_deps=False', 'two words')
        self.assertEqual(0, status, out)
        self.assertEqual(['[install][-y][--setopt=install_weak_deps=False][two words]'], self.lines('calls'))
        self.assertIn('fake dnf: done', out)

    def test_each_mirror_wording_is_retried_on_fresh_metadata(self):
        for name, message in MIRROR_MESSAGES.items():
            with self.subTest(name):
                status, out = self.run_wrapper('install', 'jq', outcomes=['mirror'], message=message)
                self.assertEqual(0, status, out)
                self.assertEqual(['[install][jq]', '[clean][metadata]', '[install][jq]'], self.lines('calls'))
                self.assertIn('fake dnf: done', out)

    def test_failed_clean_does_not_stop_the_retries(self):
        status, out = self.run_wrapper('install', 'jq', outcomes=['mirror'] * 2, clean_status=1)
        self.assertEqual(0, status, out)
        self.assertEqual(3, self.lines('calls').count('[install][jq]'))

    def test_package_failure_is_returned_at_once(self):
        status, out = self.run_wrapper('install', 'nonesuch', outcomes=['package'])
        self.assertEqual(42, status, out)
        self.assertEqual(['[install][nonesuch]'], self.lines('calls'))

    def test_only_the_last_attempt_decides(self):
        status, out = self.run_wrapper('install', 'nonesuch', outcomes=['mirror', 'package'])
        self.assertEqual(42, status, out)
        self.assertEqual(2, self.lines('calls').count('[install][nonesuch]'))

    def test_failure_inside_the_transaction_is_not_retried(self):
        # midline: stderr written in front of the line, in the merged output.
        for outcome in ('scriptlet', 'midline'):
            with self.subTest(outcome):
                status, out = self.run_wrapper('install', 'jq', outcomes=[outcome])
                self.assertEqual(1, status, out)
                self.assertEqual(['[install][jq]'], self.lines('calls'))

    def test_skipped_repository_warning_costs_the_deadline(self):
        # The price of the broad match: skip_if_unavailable leaves a mirror
        # warning above an unrelated failure, which is then retried.
        message = 'Failed to download metadata for repo "epel": [skipped]\nError: Unable to find a match: jq'
        status, out = self.run_wrapper('install', 'jq', default='mirror', message=message,
                                       DNF_RETRY_TIMEOUT='2', DNF_RETRY_INTERVAL='1')
        self.assertEqual(1, status, out)
        self.assertGreaterEqual(self.lines('calls').count('[install][jq]'), 2)
        self.assertIn('still failing after 2s', out)

    def test_wedged_mirror_fails_at_the_deadline(self):
        status, out = self.run_wrapper('install', 'jq', default='mirror', DNF_RETRY_TIMEOUT='3', DNF_RETRY_INTERVAL='1')
        self.assertEqual(1, status, out)
        attempts = self.lines('calls').count('[install][jq]')
        self.assertGreaterEqual(attempts, 2)
        self.assertLessEqual(attempts, 5)
        self.assertIn('still failing after 3s', out)

    def test_zero_deadline_means_one_attempt(self):
        status, out = self.run_wrapper('install', 'jq', default='mirror', DNF_RETRY_TIMEOUT='0')
        self.assertEqual(1, status, out)
        self.assertEqual(['[install][jq]'], self.lines('calls'))

    def test_defaults(self):
        fake = os.path.join(self.bin, 'sleep')
        with open(fake, 'w') as f:
            f.write('#!/usr/bin/env bash\necho "$*" >>"${FAKE_DIR}/slept"\n')
        os.chmod(fake, 0o755)
        status, out = self.run_wrapper('install', 'jq', outcomes=['mirror'], DNF_RETRY_INTERVAL=None)
        self.assertEqual(0, status, out)
        self.assertEqual(['15'], self.lines('slept'))
        # Read rather than run, because observing it takes five minutes.
        with open(WRAPPER) as f:
            self.assertIn('timeout="${DNF_RETRY_TIMEOUT:-300}"', f.read())

    def test_bad_seconds_are_refused(self):
        for name in ('DNF_RETRY_TIMEOUT', 'DNF_RETRY_INTERVAL'):
            for value in ('5m', '-1', '08', 'a[$(id)]'):
                with self.subTest(name=name, value=value):
                    status, out = self.run_wrapper('install', 'jq', **{name: value})
                    self.assertEqual(2, status, out)
                    self.assertIn('is not a whole number of seconds', out)
                    self.assertEqual([], self.lines('calls'))

    def test_sudo_only_when_not_root(self):
        self.run_wrapper('install', 'jq', outcomes=['mirror'], uid=0)
        self.assertEqual([], self.lines('sudo'))
        self.run_wrapper('install', 'jq', outcomes=['mirror'], uid=1000)
        self.assertEqual(['dnf install jq', 'dnf clean metadata', 'dnf install jq'], self.lines('sudo'))

    def test_command_override_may_have_several_words(self):
        status, out = self.run_wrapper('install', 'two words', uid=1000, DNF='env dnf')
        self.assertEqual(0, status, out)
        self.assertEqual([], self.lines('sudo'))
        self.assertEqual(['[install][two words]'], self.lines('calls'))

    def test_missing_dnf_is_not_retried(self):
        status, out = self.run_wrapper('install', 'jq', DNF=self.path('no-such-dnf'))
        self.assertEqual(127, status, out)
        self.assertNotIn('retrying', out)

    def test_dnf_always_speaks_english(self):
        self.run_wrapper('install', 'jq', outcomes=['mirror'], LC_ALL='de_DE.UTF-8')
        self.assertEqual(['C'] * 3, self.lines('locale'))


class ActionTest(unittest.TestCase):
    def test_output_names_the_wrapper(self):
        with open(os.path.join(ACTION_DIR, 'action.yml')) as f:
            action = yaml.safe_load(f)
        step, = action['runs']['steps']
        self.assertEqual('${{ steps.%s.outputs.dnf }}' % step['id'], action['outputs']['dnf']['value'])
        with tempfile.TemporaryDirectory() as tmp:
            output = os.path.join(tmp, 'output')
            subprocess.run(['bash', '-e', '-o', 'pipefail', '-c', step['run']], check=True, timeout=30,
                           env={'PATH': os.environ['PATH'], 'GITHUB_ACTION_PATH': ACTION_DIR, 'GITHUB_OUTPUT': output})
            with open(output) as f:
                self.assertEqual('dnf=%s\n' % WRAPPER, f.read())
        self.assertTrue(os.access(WRAPPER, os.X_OK))


if __name__ == '__main__':
    unittest.main()

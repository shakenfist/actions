"""Tests for tools/apt-get.sh, tools/apt-install.sh and apt-install/action.yml.

The wrapper only does anything when a lock is held or a mirror is
failing, neither of which a CI run arranges on purpose, so a retry loop
that had stopped retrying would pass every ordinary run. A fake apt-get
plays each failure, in the wording apt itself uses.
"""

import os
import shutil
import subprocess
import tempfile
import unittest

import yaml

from tests.helpers import REPO_ROOT


WRAPPER = os.path.join(REPO_ROOT, 'tools', 'apt-get.sh')
INSTALL = os.path.join(REPO_ROOT, 'tools', 'apt-install.sh')
ACTION = os.path.join(REPO_ROOT, 'apt-install', 'action.yml')

# Takes one outcome per call from a queue, then DEFAULT for ever. A queue,
# because the wrapper also calls apt-get to recover, and a test has to say
# what each call answers.
FAKE_APT_GET = r"""#!/usr/bin/env bash
echo "$*" >>"${FAKE_DIR}/calls"
echo "${DEBIAN_FRONTEND:-unset}" >>"${FAKE_DIR}/frontend"
echo "${LC_ALL:-unset}" >>"${FAKE_DIR}/locale"
outcome="$(sed -n 1p "${FAKE_DIR}/outcomes")"
sed -i 1d "${FAKE_DIR}/outcomes"
case "${outcome:-${FAKE_DEFAULT}}" in
    ok) echo 'fake apt-get: done' ;;
    lock)
        echo 'E: Could not get lock /var/lib/apt/lists/lock. It is held by process 1 (apt-get)' >&2
        exit 100 ;;
    mirror)
        echo 'E: Failed to fetch http://deb.debian.org/debian/dists/trixie/InRelease  Hash Sum mismatch' >&2
        echo 'E: Some index files failed to download. They have been ignored, or old ones used instead.' >&2
        exit 100 ;;
    warning)
        echo "W: Failed to fetch http://deb.debian.org/debian/dists/trixie/InRelease  Could not resolve 'x'" >&2
        echo 'W: Some index files failed to download. They have been ignored, or old ones used instead.' >&2 ;;
    postinst)
        echo 'Connection failed to the local database' >&2
        echo 'E: Sub-process /usr/bin/dpkg returned an error code (1)' >&2
        exit 100 ;;
    line)
        cat "${FAKE_DIR}/line" >&2
        exit 100 ;;
    package)
        echo 'E: Unable to locate package nonesuch' >&2
        exit 42 ;;
esac
"""

# One line apt can print for each wording the wrapper matches, chosen so
# that no other wording matches it too.
MIRROR_LINES = (
    'E: Failed to fetch http://deb.debian.org/debian/pool/main/j/jq/jq_1.deb  404  Not Found',
    'Hash Sum mismatch',
    'E: Unable to fetch some archives, maybe run apt-get update or try with --fix-missing?',
    'E: Some index files failed to download. They have been ignored, or old ones used instead.',
    'Unable to connect to deb.debian.org:80:',
    'Could not connect to 127.0.0.1:9 (127.0.0.1). - connect (111: Connection refused)',
    "Could not resolve 'deb.debian.org'",
    "Temporary failure resolving 'deb.debian.org'",
    'Connection failed [IP: 192.0.2.1 80]',
    'Connection timed out [IP: 192.0.2.1 80]',
    'Undetermined Error [IP: 192.0.2.1 80]',
)

# sudo discards the caller's environment, so a DEBIAN_FRONTEND that was
# merely exported does not reach apt-get through it.
FAKE_SUDO = r"""#!/usr/bin/env bash
echo "$*" >>"${FAKE_DIR}/sudo"
unset DEBIAN_FRONTEND
exec "$@"
"""

FAKE_ID = r"""#!/usr/bin/env bash
echo "${FAKE_UID}"
"""


class AptTestCase(unittest.TestCase):
    def setUp(self):
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.bin = self.path('bin')
        self.partial = self.path('partial')
        self.output = self.path('output')
        os.mkdir(self.bin)
        os.mkdir(self.partial)
        for name, text in (('apt-get', FAKE_APT_GET), ('sudo', FAKE_SUDO), ('id', FAKE_ID)):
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

    def run_script(self, script, *args, outcomes=(), default='ok', deadline=300, uid=1000, **env):
        with open(self.path('outcomes'), 'w') as f:
            f.write(''.join(outcome + '\n' for outcome in outcomes))
        # The partial directory is always redirected: the wrapper removes
        # it, and the default is the real apt state of this machine.
        environment = {
            'PATH': self.bin + os.pathsep + os.environ['PATH'],
            'FAKE_DIR': self.dir, 'FAKE_DEFAULT': default, 'FAKE_UID': str(uid),
            'APT_LOCK_TIMEOUT': str(deadline), 'APT_LOCK_RETRY_INTERVAL': '0',
            'APT_MIRROR_RETRY_INTERVAL': '0', 'APT_LISTS_PARTIAL': self.partial,
            'GITHUB_OUTPUT': self.output, 'TMPDIR': self.dir, **env}
        # None removes a variable, to reach the script's own default.
        environment = {k: v for k, v in environment.items() if v is not None}
        result = subprocess.run([script, *args], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, timeout=30, env=environment)
        return result.returncode, result.stdout

    def lock_timeouts(self):
        return [int(call.split('Timeout=')[1].split()[0]) for call in self.lines('calls') if 'Timeout=' in call]

    def commands(self):
        """The calls apt-get got, less the lock option, whose value varies."""
        calls = []
        for call in self.lines('calls'):
            if call.startswith('-o DPkg::Lock::Timeout='):
                call = call.split(' ', 2)[2]
            calls.append(call)
        return calls


class AptGetTest(AptTestCase):
    def test_success_runs_once(self):
        status, out = self.run_script(WRAPPER, 'install', '-y', 'jq')
        self.assertEqual(0, status, out)
        self.assertEqual(['install -y jq'], self.commands())
        # The clock can tick between the deadline being set and being read.
        self.assertIn(self.lock_timeouts(), ([300], [299]))
        self.assertEqual(['C'], self.lines('locale'))
        self.assertIn('fake apt-get: done', out)

    def test_held_lock_is_retried_without_recovery(self):
        status, out = self.run_script(WRAPPER, 'install', 'jq', outcomes=['lock', 'lock'])
        self.assertEqual(0, status, out)
        self.assertEqual(['install jq'] * 3, self.commands())
        self.assertTrue(os.path.isdir(self.partial))

    def test_wedged_lock_fails_at_the_deadline(self):
        status, out = self.run_script(WRAPPER, 'update', default='lock', deadline=4, APT_LOCK_RETRY_INTERVAL='1')
        self.assertEqual(100, status, out)
        self.assertIn('still held after 4s', out)
        # Each retry is offered what is left of the deadline.
        offered = self.lock_timeouts()
        self.assertGreaterEqual(len(offered), 2)
        self.assertLessEqual(len(offered), 6)
        self.assertLess(offered[-1], offered[0])

    def test_overrun_deadline_never_offers_a_negative_wait(self):
        # apt reads a negative lock timeout as "wait for ever".
        status, out = self.run_script(WRAPPER, 'update', default='lock', deadline=1, APT_LOCK_RETRY_INTERVAL='3')
        self.assertEqual(100, status, out)
        self.assertEqual(0, self.lock_timeouts()[-1])

    def test_defaults(self):
        # A recording rm, because the default path is this machine's own.
        fake = os.path.join(self.bin, 'rm')
        with open(fake, 'w') as f:
            f.write('#!/usr/bin/env bash\necho "$*" >>"${FAKE_DIR}/removed"\n')
        os.chmod(fake, 0o755)
        status, out = self.run_script(WRAPPER, 'update', outcomes=['mirror'],
                                      APT_LOCK_TIMEOUT=None, APT_LISTS_PARTIAL=None)
        self.assertEqual(0, status, out)
        self.assertIn(self.lock_timeouts()[0], (299, 300))
        self.assertIn('-rf -- /var/lib/apt/lists/partial', self.lines('removed'))

    def test_intervals_must_be_numbers(self):
        for name in ('APT_LOCK_TIMEOUT', 'APT_LOCK_RETRY_INTERVAL', 'APT_MIRROR_RETRY_INTERVAL'):
            for value in ('-1', '1.5', 'SECONDS[$(touch ${FAKE_DIR}/ran)]'):
                with self.subTest(name=name, value=value):
                    status, out = self.run_script(WRAPPER, 'update', **{name: value})
                    self.assertEqual(2, status, out)
                    self.assertEqual([], self.lines('calls'))
                    self.assertFalse(os.path.exists(self.path('ran')))

    def test_every_mirror_wording_is_retried(self):
        for line in MIRROR_LINES:
            with self.subTest(line=line):
                with open(self.path('line'), 'w') as f:
                    f.write(line + '\n')
                status, out = self.run_script(WRAPPER, 'update', outcomes=['line'])
                self.assertEqual(0, status, out)

    def test_failing_maintainer_script_is_not_retried(self):
        status, out = self.run_script(WRAPPER, 'install', 'jq', outcomes=['postinst'])
        self.assertEqual(100, status, out)
        self.assertEqual(['install jq'], self.commands())

    def test_answer_about_the_package_is_not_retried(self):
        status, out = self.run_script(WRAPPER, 'install', 'nonesuch', default='package')
        self.assertEqual(42, status, out)
        self.assertEqual(1, len(self.lines('calls')))

    def test_mirror_failure_on_update(self):
        status, out = self.run_script(WRAPPER, 'update', outcomes=['mirror'])
        self.assertEqual(0, status, out)
        self.assertEqual(['update', 'update'], self.commands())
        self.assertFalse(os.path.exists(self.partial))

    def test_mirror_failure_on_install_updates_first(self):
        status, out = self.run_script(WRAPPER, 'install', '-y', 'jq', outcomes=['mirror'])
        self.assertEqual(0, status, out)
        self.assertEqual(['install -y jq', 'update', 'install -y jq'], self.commands())

    def test_failed_recovery_does_not_stop_the_retry(self):
        status, out = self.run_script(WRAPPER, 'install', 'jq', outcomes=['mirror', 'package'])
        self.assertEqual(0, status, out)
        self.assertEqual(['install jq', 'update', 'install jq'], self.commands())

    def test_wedged_mirror_fails_at_the_deadline(self):
        status, out = self.run_script(WRAPPER, 'update', default='mirror', deadline=4, APT_MIRROR_RETRY_INTERVAL='1')
        self.assertEqual(100, status, out)
        self.assertGreaterEqual(len(self.lines('calls')), 2)
        self.assertIn('still failing after 4s', out)

    def test_update_that_only_warned_is_retried(self):
        status, out = self.run_script(WRAPPER, 'update', outcomes=['warning'])
        self.assertEqual(0, status, out)
        self.assertEqual(['update', 'update'], self.commands())

    def test_options_before_update_do_not_hide_it(self):
        for options in (['-qq'], ['-o', 'A=b'], ['--option', 'A=b'], ['-c', 'f'], ['--config-file', 'f'],
                        ['-t', 'x'], ['--target-release', 'x'], ['--default-release', 'x'],
                        ['-a', 'i386'], ['--host-architecture', 'i386']):
            with self.subTest(options=options):
                before = len(self.lines('calls'))
                status, out = self.run_script(WRAPPER, *options, 'update', outcomes=['warning'])
                self.assertEqual(0, status, out)
                self.assertEqual([' '.join(options + ['update'])] * 2, self.commands()[before:])

    def test_update_that_only_ever_warns_succeeds_at_the_deadline(self):
        # Failing here would make this stricter than plain apt-get, and a
        # third-party repository being down would fail unrelated jobs.
        status, out = self.run_script(WRAPPER, 'update', default='warning', deadline=4, APT_MIRROR_RETRY_INTERVAL='1')
        self.assertEqual(0, status, out)
        self.assertGreaterEqual(len(self.lines('calls')), 2)
        self.assertIn('still unavailable after 4s', out)

    def test_successful_install_is_not_retried_for_a_warning(self):
        status, out = self.run_script(WRAPPER, 'install', 'jq', outcomes=['warning'])
        self.assertEqual(0, status, out)
        self.assertEqual(['install jq'], self.commands())

    def test_unprivileged_user_goes_through_sudo(self):
        status, out = self.run_script(WRAPPER, 'update', outcomes=['mirror'])
        self.assertEqual(0, status, out)
        self.assertEqual(3, len(self.lines('sudo')), 'two updates and the discard')
        self.assertEqual({'noninteractive'}, set(self.lines('frontend')))

    def test_caller_chooses_the_frontend_as_one_word(self):
        status, out = self.run_script(WRAPPER, 'update', DEBIAN_FRONTEND='text FOO=bar')
        self.assertEqual(0, status, out)
        self.assertEqual(['text FOO=bar'], self.lines('frontend'))

    def test_root_does_not_need_sudo(self):
        status, out = self.run_script(WRAPPER, 'update', outcomes=['mirror'], uid=0)
        self.assertEqual(0, status, out)
        self.assertEqual([], self.lines('sudo'))
        self.assertFalse(os.path.exists(self.partial))
        self.assertEqual({'noninteractive'}, set(self.lines('frontend')))

    def test_apt_get_override(self):
        status, out = self.run_script(WRAPPER, 'update', APT_GET='apt-get')
        self.assertEqual(0, status, out)
        self.assertEqual([], self.lines('sudo'))

    def test_wrapper_runs_alone(self):
        # Consumers bind mount this one file into a container.
        alone = self.path('alone.sh')
        shutil.copy(WRAPPER, alone)
        status, out = self.run_script(alone, 'install', 'jq', outcomes=['mirror'], uid=0)
        self.assertEqual(0, status, out)


class AptInstallTest(AptTestCase):
    def install(self, packages, **kwargs):
        return self.run_script(INSTALL, APT_INSTALL_PACKAGES=packages, **kwargs)

    def test_updates_then_installs(self):
        status, out = self.install('jq\n  python3-yaml\n')
        self.assertEqual(0, status, out)
        self.assertEqual(
            ['update', 'install -y -o Dpkg::Options::=--force-confold -- jq python3-yaml'], self.commands())

    def test_no_recommends(self):
        status, out = self.install('jq', APT_INSTALL_RECOMMENDS='false')
        self.assertEqual(0, status, out)
        self.assertIn(' --no-install-recommends -- jq', self.commands()[-1])

    def test_bad_recommends_is_refused(self):
        for packages, value in (('jq', 'no'), ('jq', ''), ('', 'no')):
            with self.subTest(packages=packages, value=value):
                status, out = self.install(packages, APT_INSTALL_RECOMMENDS=value)
                self.assertEqual(1, status, out)
                self.assertEqual([], self.commands())

    def test_no_packages_only_publishes_the_wrapper(self):
        for packages in ('', ' \n '):
            with self.subTest(packages=packages):
                status, out = self.install(packages)
                self.assertEqual(0, status, out)
                self.assertEqual([], self.commands())
        self.assertIn('apt-get=' + WRAPPER, self.lines('output'))

    def test_accepted_names(self):
        for package in ('g++', 'libc6:i386', 'jq=1.7.1-3+b1', 'jq/trixie-backports', 'g++:amd64=1:2-3~x',
                        './a_1.0_amd64.deb', '../a.deb', '/tmp/a.deb'):
            with self.subTest(package=package):
                status, out = self.install(package)
                self.assertEqual(0, status, out)
                self.assertTrue(self.commands()[-1].endswith(' -- ' + package))

    def test_refused_names(self):
        for package in ('--allow-unauthenticated', '-y', 'jq-', 'jq:amd64-', 'jq=1.0-', 'jq/stable-',
                        'jq;id', '$(id)', 'Jq', '*'):
            with self.subTest(package=package):
                status, out = self.install(package)
                self.assertEqual(1, status, out)
                self.assertIn('::error::', out)
                self.assertEqual([], self.commands())

    def test_failed_update_stops_before_the_install(self):
        status, out = self.install('jq', outcomes=['package'])
        self.assertEqual(42, status, out)
        self.assertEqual(['update'], self.commands())

    def test_install_failure_reaches_the_caller(self):
        status, out = self.install('nonesuch', outcomes=['ok', 'package'])
        self.assertEqual(42, status, out)


class ActionTest(unittest.TestCase):
    def setUp(self):
        super().setUp()
        with open(ACTION) as f:
            self.action = yaml.safe_load(f)

    def test_inputs_reach_the_script_only_through_env(self):
        step, = self.action['runs']['steps']
        self.assertEqual('"${GITHUB_ACTION_PATH}/../tools/apt-install.sh"', step['run'])
        self.assertEqual({'APT_INSTALL_PACKAGES': '${{ inputs.packages }}',
                          'APT_INSTALL_RECOMMENDS': '${{ inputs.install-recommends }}'}, step['env'])

    def test_output_is_the_one_the_script_writes(self):
        step, = self.action['runs']['steps']
        self.assertEqual('${{ steps.%s.outputs.apt-get }}' % step['id'], self.action['outputs']['apt-get']['value'])


if __name__ == '__main__':
    unittest.main()

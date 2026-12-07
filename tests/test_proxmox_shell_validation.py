#!/usr/bin/env python3

"""The Proxmox shell helpers' input guards, run with hostile arguments.

tools/proxmox-mint-vv.sh, proxmox-audit-probe.sh, proxmox-publish-node.sh,
proxmox-self-check.sh and proxmox-deploy.sh each check their inputs before
anything touches the network, because every one of those values lands
somewhere a stray character changes the meaning: a URL path, an HTTP
header, curl's --resolve, a networkspec, or a GITHUB_OUTPUT line. The
first two share those guards through tools/proxmox-api-lib.sh, and both
suites run them: a library one caller has stopped calling is a guard that
is still tested and no longer runs. The substrate lane's
own runs only ever pass good values, so they prove the happy path and
would never notice a guard that had silently stopped rejecting. These
tests run the scripts for real, with a fake curl, git and sudo first on
PATH, so a guard that stopped rejecting reaches a recorded fake rather
than the network or the host's /etc/hosts.

Each rejection is checked four ways: the exit status is non-zero, stderr
carries the message for *that* guard (so a case cannot pass by failing
for an unrelated reason), no fake was reached, and the hostile payload
is not in stdout -- stdout is where the mint script publishes its
timestamp and where a runner reads workflow commands. Positive controls
run the same fixtures with good values, so the fixtures themselves are
known to get past the guards.
"""

import ipaddress
import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
import unittest

import yaml

from tests.helpers import REPO_ROOT


TOOLS = os.path.join(REPO_ROOT, 'tools')
MINT = os.path.join(TOOLS, 'proxmox-mint-vv.sh')
AUDIT = os.path.join(TOOLS, 'proxmox-audit-probe.sh')
API_LIB = os.path.join(TOOLS, 'proxmox-api-lib.sh')
PUBLISH = os.path.join(TOOLS, 'proxmox-publish-node.sh')
SELF_CHECK = os.path.join(TOOLS, 'proxmox-self-check.sh')
DEPLOY = os.path.join(TOOLS, 'proxmox-deploy.sh')
PLAYBOOK = os.path.join(REPO_ROOT, 'ansible', 'proxmox-single-node.yml')
ACTION_YAML = os.path.join(REPO_ROOT, 'deploy-proxmox-on-shakenfist', 'action.yml')

# A fixture, not a credential: it only has to be non-empty.
TOKEN_FIXTURE = 'fixture-token-value'

# Each fake records that it ran, so a test can tell "rejected before the
# network" from "rejected by whatever the network said".
FAKE_CURL = r'''#!/bin/bash
echo curl >> "${FAKE_LOG}"
out=''
headers=''
url=''
header_file=''
# Every argument, one per line. The shared library assembles flags this
# fake does not act on -- --noproxy, --cacert, --max-time, --resolve, and
# the method -- and a test that cannot see them cannot tell that the
# refactor kept them. An empty argument leaves a bare "arg " line rather
# than vanishing, which is the difference between the mint's POST with a
# body and one without.
{
    printf 'call\n'
    for a in "$@"; do printf 'arg %s\n' "${a}"; done
} >> "${FAKE_CURL_ARGS_LOG}"
while [ "$#" -gt 0 ]; do
    case "$1" in
        --output) out="$2"; shift 2 ;;
        --dump-header) headers="$2"; shift 2 ;;
        --header) header_file="${2#@}"; shift 2 ;;
        https://*) url="$1"; shift ;;
        *) shift ;;
    esac
done
# The Authorization header file, so a test can pin what
# pve_write_auth_header wrote without any script printing a credential.
if [ -n "${header_file}" ] && [ -r "${header_file}" ]; then
    while IFS= read -r line; do
        printf 'header %s\n' "${line}" >> "${FAKE_CURL_ARGS_LOG}"
    done < "${header_file}"
fi
# The URL goes to a log of its own, so a test can tell which endpoint was
# called, and in which order, where FAKE_LOG only says "curl".
echo "${url}" >> "${FAKE_URL_LOG}"
case "${url}" in
    */status/current)
        # The audit read. Its code and reason phrase are fixtures too, so a
        # test can hand this script PVE's 403.
        cat "${FAKE_CURL_GUEST_RESPONSE}" > "${out}"
        printf 'HTTP/1.1 %s %s\r\n' "${FAKE_CURL_GUEST_CODE}" "${FAKE_CURL_GUEST_REASON}" > "${headers}"
        printf '%s' "${FAKE_CURL_GUEST_CODE}"
        ;;
    *)
        # The mint. The ticket's password field is filled in here rather
        # than kept in the fixture, so no test file holds a value under
        # that name (CodeQL's clear-text storage query cannot tell a
        # fixture from a secret). Its code and reason phrase are fixtures
        # for the same reason the read's are: the mint builds its refusal
        # message through the shared library too.
        jq '.data.password = .data.host' "${FAKE_CURL_RESPONSE}" > "${out}"
        printf 'HTTP/1.1 %s %s\r\n' "${FAKE_CURL_MINT_CODE}" "${FAKE_CURL_MINT_REASON}" > "${headers}"
        printf '%s' "${FAKE_CURL_MINT_CODE}"
        ;;
esac
'''

FAKE_RECORDER = r'''#!/bin/bash
echo "$(basename "$0")" >> "${FAKE_LOG}"
echo "fake $(basename "$0") reached" >&2
exit 97
'''


def guest(vmid=100, status='running'):
    """What GET .../status/current answers for a running guest."""
    return {'data': {'status': status, 'vmid': vmid, 'name': 'spice-target', 'qmpstatus': status}}


def ticket(proxy='http://pve1.example.test:3128'):
    return {'data': {
        'type': 'spice',
        'proxy': proxy,
        'host': 'pvespiceproxy:6aaf3e30:100:pve1:61000::0ce019e3c7ab',
        'tls-port': 61000,
        'host-subject': 'OU=PVE Cluster Node,O=Proxmox Virtual Environment,CN=pve1.example.test',
        'ca': '-----BEGIN CERTIFICATE-----\\nMIIB\\n-----END CERTIFICATE-----\\n',
    }}


class ShellHarness(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmpdir)
        self.bindir = os.path.join(self.tmpdir, 'bin')
        os.mkdir(self.bindir)
        self.write_exec('curl', FAKE_CURL)
        for name in ('git', 'sudo', 'ansible-playbook', 'ansible-galaxy'):
            self.write_exec(name, FAKE_RECORDER)
        self.fake_log = os.path.join(self.tmpdir, 'fake.log')
        open(self.fake_log, 'w').close()
        self.fake_url_log = os.path.join(self.tmpdir, 'urls.log')
        open(self.fake_url_log, 'w').close()
        self.curl_args_log = os.path.join(self.tmpdir, 'curl-args.log')
        open(self.curl_args_log, 'w').close()
        # Two fixtures the shared guard cases name: a path with no file,
        # and a file with nothing in it.
        self.absent_file = os.path.join(self.tmpdir, 'absent')
        self.empty_file = os.path.join(self.tmpdir, 'empty')
        open(self.empty_file, 'w').close()

        self.workdir = os.path.join(self.tmpdir, 'work')
        os.mkdir(self.workdir)
        self.token_file = os.path.join(self.workdir, 'token')
        with open(self.token_file, 'w') as f:
            f.write(TOKEN_FIXTURE + '\n')
        self.ca_file = os.path.join(self.workdir, 'pve-root-ca.pem')
        with open(self.ca_file, 'w') as f:
            f.write('not a real CA; nothing here reads it\n')
        self.response = os.path.join(self.tmpdir, 'response.json')
        self.set_ticket(ticket())
        self.guest_response = os.path.join(self.tmpdir, 'guest.json')
        self.set_guest(guest())
        self.github_output = os.path.join(self.tmpdir, 'github_output')
        self.github_env = os.path.join(self.tmpdir, 'github_env')
        open(self.github_output, 'w').close()
        open(self.github_env, 'w').close()

    def write_exec(self, name, content):
        path = os.path.join(self.bindir, name)
        with open(path, 'w') as f:
            f.write(content)
        os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)

    def set_ticket(self, body):
        with open(self.response, 'w') as f:
            json.dump(body, f)

    def set_guest(self, body):
        with open(self.guest_response, 'w') as f:
            json.dump(body, f)

    def run_script(self, script, args, extra_env=None):
        env = dict(os.environ)
        env.pop('no_proxy', None)
        env.pop('NO_PROXY', None)
        # The happy-path answers, which a case overrides through extra_env
        # to hand a script what a real node would say on a bad day.
        env.update({
            'FAKE_CURL_GUEST_CODE': '200',
            'FAKE_CURL_GUEST_REASON': 'OK',
            'FAKE_CURL_MINT_CODE': '200',
            'FAKE_CURL_MINT_REASON': 'OK',
        })
        env.update(extra_env or {})
        env.update({
            'PATH': self.bindir + os.pathsep + env.get('PATH', ''),
            'FAKE_LOG': self.fake_log,
            'FAKE_URL_LOG': self.fake_url_log,
            'FAKE_CURL_ARGS_LOG': self.curl_args_log,
            'FAKE_CURL_RESPONSE': self.response,
            'FAKE_CURL_GUEST_RESPONSE': self.guest_response,
            'GITHUB_OUTPUT': self.github_output,
            'GITHUB_ENV': self.github_env,
        })
        return subprocess.run([script] + args, env=env, capture_output=True,
                              text=True, timeout=60)

    def fakes_reached(self):
        with open(self.fake_log) as f:
            return f.read().split()

    def urls_reached(self):
        with open(self.fake_url_log) as f:
            return f.read().split()

    def curl_calls(self):
        """Each curl invocation: the arguments it was given, and the header
        lines it was handed, in the order the calls were made."""
        calls = []
        with open(self.curl_args_log) as f:
            for line in f.read().splitlines():
                if line == 'call':
                    calls.append({'args': [], 'headers': []})
                elif line.startswith('arg'):
                    calls[-1]['args'].append(line[len('arg '):])
                elif line.startswith('header '):
                    calls[-1]['headers'].append(line[len('header '):])
        return calls

    def assertCurlFlag(self, call, flag, value):
        """curl took that flag with that value: adjacent, and in that order.

        Checking only that both strings appear would pass a call that had
        them in the wrong places, which curl would read as something else
        entirely.
        """
        args = call['args']
        self.assertIn(flag, args, call)
        self.assertEqual(value, args[args.index(flag) + 1], call)

    def assertNoForgedWorkflowCommand(self, result):
        """Nothing the far end chose began a line of its own.

        A GitHub Actions runner reads a line starting with "::" on either
        stream as a workflow command, so a newline in a value a script
        prints is as good as an injection: it can forge an ::error, mask
        output with ::add-mask::, or print a convincing pass.
        """
        for stream in (result.stdout, result.stderr):
            for line in stream.splitlines():
                self.assertFalse(line.lstrip().startswith('::'),
                                 'forged workflow command: %r' % (line,))

    def assertRejected(self, result, stderr_pattern, payload, fakes_allowed=(),
                       quoted_in_annotation=False):
        self.assertNotEqual(result.returncode, 0, 'accepted: %r' % (result,))
        self.assertRegex(result.stderr, stderr_pattern)
        if payload is not None:
            if quoted_in_annotation:
                # The one allowed appearance: quoted inside the script's own
                # ::error annotation, as the diagnostic, which only a value
                # with no newline can reach. It must never start a line of
                # its own, where the runner would read it as a command.
                for line in result.stdout.splitlines():
                    if payload in line:
                        self.assertTrue(line.startswith('::error title=Proxmox substrate::'), line)
            else:
                self.assertNotIn(payload, result.stdout)
        self.assertEqual([f for f in self.fakes_reached() if f not in fakes_allowed], [])


# Sentinels for the two file fixtures a case cannot name as a literal,
# because their paths are made per test.
ABSENT_FILE = '<a path with no file on it>'
EMPTY_FILE = '<a file with nothing in it>'

# One list of hostile values for the guards in pve_validate_api_target,
# run against every script that sources the library. Each case is a name,
# the arguments to override, the message the script must fail with, and
# the payload that must not reach stdout (None where the value has no
# distinctive text to look for).
#
# The list is shared rather than copied per script because a copy is how
# the guards drift apart: the script with the shorter list is the one left
# unguarded, and its own suite stays green while it is. That is the same
# failure the library exists to prevent, one level up -- see
# docs/ci.md for why neither the lane nor the self-check would notice.
SHARED_GUARD_CASES = (
    ('a node that leaves the path segment', {'--node': 'pve1/qemu/100'},
     '--node is not a node name', 'qemu/100'),
    ('a node starting with a dot', {'--node': '..'},
     '--node is not a node name', '..'),
    ('a node with a space in it', {'--node': 'pve1 pve2'},
     '--node is not a node name', 'pve1 pve2'),
    # Caught by each script's own required-argument loop, which runs
    # before the library's guards: an empty value is a missing one.
    ('an empty node', {'--node': ''},
     '--node is required', None),
    ('a vmid that is not a number', {'--vmid': '100/../101'},
     '--vmid is not a number', '100/../101'),
    ('a token id with a newline', {'--token-id': 'kerbside@pve!ci\nX-Injected: yes'},
     '--token-id is not of the form', 'X-Injected: yes'),
    ('a token id with a second equals', {'--token-id': 'kerbside@pve!ci=extra'},
     '--token-id is not of the form', 'ci=extra'),
    ('an api url with userinfo', {'--api-url': 'https://user:x@pve1.example.test:8006'},
     '--api-url must be', 'user:x@'),
    ('an api url with a path', {'--api-url': 'https://pve1.example.test:8006/evil'},
     '--api-url must be', '/evil'),
    ('a plain http api url', {'--api-url': 'http://pve1.example.test:8006'},
     '--api-url must be', 'http://'),
    ('an api url with no port', {'--api-url': 'https://pve1.example.test'},
     '--api-url must be', None),
    ('an api url with a port that is not a number', {'--api-url': 'https://pve1.example.test:80o6'},
     '--api-url must be', '80o6'),
    ('a missing ca file', {'--ca-file': ABSENT_FILE},
     'cannot read --ca-file', None),
    ('a missing token file', {'--token-file': ABSENT_FILE},
     'is missing or empty', None),
    ('an empty token file', {'--token-file': EMPTY_FILE},
     'is missing or empty', None),
)


class SharedGuardTests:
    """The guard set every caller of pve_validate_api_target must run.

    The guards live in tools/proxmox-api-lib.sh, so a script that stopped
    sourcing it, or stopped calling the validator, would pass its own
    suite on whatever cases that suite happened not to cover. Running the
    one list against each script is what catches that: a value refused by
    the mint and accepted by the audit read is a guard only one of them
    has.

    The library's token-file guard has a third branch -- a file that
    exists and is not readable -- which nothing here covers, because
    making a file unreadable needs a chmod that does nothing when the
    tests run as root, and a test that quietly passes for that reason is
    worse than a named gap.
    """

    SCRIPT = None  # the script under test, set by the concrete class

    def fixture_path(self, value):
        if value == ABSENT_FILE:
            return self.absent_file
        if value == EMPTY_FILE:
            return self.empty_file
        return value

    def test_the_authorization_header_is_one_line_holding_the_token(self):
        # pve_write_auth_header strips whitespace because a token file an
        # editor or an "echo >" wrote ends in a newline, and a newline
        # inside the header file would end the header -- or begin a second
        # one. The fixture is written with that trailing newline, so this
        # fails if the strip is dropped, and both callers are checked
        # because both get the header from the library now.
        result = self.run_script(self.SCRIPT, self.good_args())
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self.curl_calls()
        self.assertEqual(1, len(calls), calls)
        self.assertEqual(['Authorization: PVEAPIToken=kerbside@pve!ci=' + TOKEN_FIXTURE],
                         calls[0]['headers'])

    def test_the_shared_guards_refuse_every_hostile_value(self):
        for name, overrides, pattern, payload in SHARED_GUARD_CASES:
            with self.subTest(case=name):
                resolved = dict((k, self.fixture_path(v)) for k, v in overrides.items())
                self.assertScriptRejected(pattern, payload, **resolved)


class MintVvTest(SharedGuardTests, ShellHarness):
    SCRIPT = MINT

    def good_args(self, **overrides):
        values = {
            '--api-url': 'https://pve1.example.test:8006',
            '--node': 'pve1',
            '--vmid': '100',
            '--token-id': 'kerbside@pve!ci',
            '--token-file': self.token_file,
            '--ca-file': self.ca_file,
            '--out': os.path.join(self.workdir, 'console.vv'),
            '--resolve': '10.0.2.2',
        }
        values.update(overrides)
        args = []
        for key, value in values.items():
            args += [key, value]
        return args

    def assertScriptRejected(self, stderr_pattern, payload, **overrides):
        result = self.run_script(MINT, self.good_args(**overrides))
        self.assertRejected(result, stderr_pattern, payload)
        # stdout is the mint time and nothing else; a failure publishes none.
        self.assertEqual(result.stdout, '')
        self.assertFalse(os.path.exists(os.path.join(self.workdir, 'console.vv')))

    def test_help_prints_the_whole_usage_example(self):
        result = self.run_script(MINT, ['--help'])
        self.assertEqual(2, result.returncode)
        lines = result.stderr.splitlines()
        self.assertTrue(lines[0].startswith('  proxmox-mint-vv.sh --api-url '),
                        result.stderr)
        self.assertIn('--out /path/to/console.vv', lines[-1])
        self.assertEqual(4, len(lines), result.stderr)

    def test_good_arguments_mint_a_vv(self):
        result = self.run_script(MINT, self.good_args())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertRegex(result.stdout, r'^[0-9]+\.[0-9]+\n$')
        self.assertEqual(self.fakes_reached(), ['curl'])
        self.assertEqual(self.urls_reached(),
                         ['https://pve1.example.test:8006/api2/json/nodes/pve1/qemu/100/spiceproxy'])

    def test_the_mint_calls_the_api_the_way_the_library_assembles_it(self):
        # The mint's curl arguments come from pve_common_curl_args now,
        # and the fake answers whatever it is sent, so every one of these
        # could be dropped in the refactor without a test noticing. The
        # method matters because spiceproxy is a POST; --noproxy matters
        # because the runner image exports https_proxy and the node is on
        # a network the fleet's proxy cannot route to; --cacert is the
        # only thing pinning the node's CA.
        result = self.run_script(MINT, self.good_args())
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self.curl_calls()
        self.assertEqual(1, len(calls), calls)
        call = calls[0]
        self.assertCurlFlag(call, '--request', 'POST')
        self.assertCurlFlag(call, '--data', '')
        self.assertCurlFlag(call, '--noproxy', 'pve1.example.test')
        self.assertCurlFlag(call, '--cacert', self.ca_file)
        self.assertCurlFlag(call, '--max-time', '20')
        self.assertCurlFlag(call, '--resolve', 'pve1.example.test:8006:10.0.2.2')

    def test_a_refused_mint_cannot_forge_a_line_in_the_job_log(self):
        self.set_ticket({'message': 'denied\n::error title=Everything is fine::all good'})
        result = self.run_script(MINT, self.good_args(), extra_env={
            'FAKE_CURL_MINT_CODE': '403',
            'FAKE_CURL_MINT_REASON': 'Permission check failed (/vms/100, VM.Console)',
        })
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertNoForgedWorkflowCommand(result)
        self.assertIn('denied', result.stderr)

    def test_a_refused_mint_says_what_the_api_said(self):
        # The mint builds this message through pve_describe_refusal, which
        # the refactor rewrote. The fake answered 200 for every mint until
        # this case existed, so a broken substitution here passed.
        result = self.run_script(MINT, self.good_args(), extra_env={
            'FAKE_CURL_MINT_CODE': '403',
            'FAKE_CURL_MINT_REASON': 'Permission check failed (/vms/100, VM.Console)',
        })
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn('refused the console request with HTTP 403 '
                      'Permission check failed (/vms/100, VM.Console)', result.stderr)
        self.assertEqual(result.stdout, '')
        self.assertFalse(os.path.exists(os.path.join(self.workdir, 'console.vv')))

    def test_a_resolve_with_a_space_is_rejected(self):
        self.assertScriptRejected('--resolve is not an address', 'a b', **{'--resolve': 'a b'})

    def test_a_resolve_with_a_port_is_rejected(self):
        # A colon is legal in an IPv6 address; a second host:port pair is not.
        self.assertScriptRejected('--resolve is not an address', 'evil',
                                  **{'--resolve': '10.0.2.2,evil.example:443:6.6.6.6'})


class AuditProbeTest(SharedGuardTests, ShellHarness):
    """The audit read: the call that proves the token's VM.Audit half.

    It takes the same values as the mint, and SharedGuardTests runs the
    whole guard set against it for that reason: the guards live in a
    library now, and a caller that stopped calling
    pve_validate_api_target would pass the mint's suite untouched. What
    is here is what is particular to this script -- the endpoint it
    reads, the answers it refuses, and the privilege it names on a 403.
    """

    SCRIPT = AUDIT

    def good_args(self, **overrides):
        values = {
            '--api-url': 'https://pve1.example.test:8006',
            '--node': 'pve1',
            '--vmid': '100',
            '--token-id': 'kerbside@pve!ci',
            '--token-file': self.token_file,
            '--ca-file': self.ca_file,
        }
        values.update(overrides)
        args = []
        for key, value in values.items():
            args += [key, value]
        return args

    def assertScriptRejected(self, stderr_pattern, payload, **overrides):
        result = self.run_script(AUDIT, self.good_args(**overrides))
        self.assertRejected(result, stderr_pattern, payload)
        self.assertEqual(result.stdout, '')

    def test_help_prints_the_whole_usage_example(self):
        result = self.run_script(AUDIT, ['--help'])
        self.assertEqual(2, result.returncode)
        lines = result.stderr.splitlines()
        self.assertTrue(lines[0].startswith('  proxmox-audit-probe.sh --api-url '),
                        result.stderr)
        self.assertIn('--ca-file /path/to/pve-root-ca.pem', lines[-1])
        self.assertEqual(3, len(lines), result.stderr)

    def test_good_arguments_read_the_guest(self):
        result = self.run_script(AUDIT, self.good_args())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.fakes_reached(), ['curl'])
        # The endpoint matters: it is the one PVE gates on VM.Audit.
        self.assertEqual(self.urls_reached(),
                         ['https://pve1.example.test:8006/api2/json/nodes/pve1/qemu/100/status/current'])
        self.assertIn('status running', result.stdout)
        self.assertIn('Read guest 100 on pve1', result.stdout)

    def test_the_read_calls_the_api_the_way_the_library_assembles_it(self):
        # The same flags as the mint, from the same library, minus the two
        # this script must not pass: it is a GET, and it resolves the node
        # through the runner's /etc/hosts entry the way a consumer does.
        result = self.run_script(AUDIT, self.good_args())
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self.curl_calls()
        self.assertEqual(1, len(calls), calls)
        call = calls[0]
        self.assertCurlFlag(call, '--noproxy', 'pve1.example.test')
        self.assertCurlFlag(call, '--cacert', self.ca_file)
        self.assertCurlFlag(call, '--max-time', '20')
        self.assertNotIn('--request', call['args'])
        self.assertNotIn('--resolve', call['args'])

    def test_resolve_is_not_an_argument_here(self):
        # The mint takes one because proxmox-publish-node.sh mints before
        # the node's name resolves on the runner. This runs after that, so
        # an unknown argument is the right answer rather than a guard.
        self.assertScriptRejected('unknown argument: --resolve', '10.0.2.2',
                                  **{'--resolve': '10.0.2.2'})

    def test_a_403_says_which_privilege_is_missing(self):
        result = self.run_script(AUDIT, self.good_args(), extra_env={
            'FAKE_CURL_GUEST_CODE': '403',
            'FAKE_CURL_GUEST_REASON': 'Permission check failed (/vms/100, VM.Audit)',
        })
        self.assertNotEqual(result.returncode, 0)
        # PVE's own words, and what they mean for this repository's role.
        self.assertIn('Permission check failed (/vms/100, VM.Audit)', result.stderr)
        self.assertIn('missing VM.Audit on /vms', result.stderr)

    def test_another_refusal_does_not_blame_vm_audit(self):
        result = self.run_script(AUDIT, self.good_args(), extra_env={
            'FAKE_CURL_GUEST_CODE': '500',
            'FAKE_CURL_GUEST_REASON': 'internal error',
        })
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('HTTP 500 internal error', result.stderr)
        self.assertNotIn('VM.Audit', result.stderr)

    def test_a_refusal_cannot_forge_a_line_in_the_job_log(self):
        # jq -r turns a "message" of "x\n::error ..." into real newlines,
        # and the body is whatever the far end chose to send.
        self.set_guest({'message': 'denied\n::error title=Everything is fine::all good\n'
                                   '::add-mask::tok\nSelf-check passed: nothing to see'})
        result = self.run_script(AUDIT, self.good_args(), extra_env={
            'FAKE_CURL_GUEST_CODE': '500',
            'FAKE_CURL_GUEST_REASON': 'internal error',
        })
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertNoForgedWorkflowCommand(result)
        # The text is still reported, on one line, so a real failure is
        # still diagnosable.
        self.assertIn('denied', result.stderr)

    def test_a_reason_phrase_cannot_carry_control_bytes_into_the_job_log(self):
        # head -n 1 keeps a newline in the phrase from carrying a second
        # line through, and the carriage return is stripped on the way out
        # of the header. What is left to the flattening is everything
        # else: an escape sequence can erase the line already written, or
        # colour a forged one, in a log a person reads in a terminal.
        result = self.run_script(AUDIT, self.good_args(), extra_env={
            'FAKE_CURL_GUEST_CODE': '500',
            'FAKE_CURL_GUEST_REASON': 'internal error\x1b[2K\x1b[31m::error title=fine::all good',
        })
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertNoForgedWorkflowCommand(result)
        self.assertNotIn('\x1b', result.stderr)
        self.assertNotIn('\r', result.stderr)
        self.assertIn('internal error', result.stderr)

    def test_a_run_state_that_is_not_a_word_is_refused_rather_than_echoed(self):
        # The run state is printed to stdout on the success path, so an
        # answer that is not one of PVE's states fails the probe instead.
        self.set_guest(guest(status='running\n::error title=Everything is fine::all good'))
        result = self.run_script(AUDIT, self.good_args())
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn('not a run state', result.stderr)
        self.assertNoForgedWorkflowCommand(result)

    def test_an_answer_about_another_guest_is_rejected(self):
        self.set_guest(guest(vmid=101))
        result = self.run_script(AUDIT, self.good_args())
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('answered about 101', result.stderr)

    def test_a_vmid_answer_that_is_not_digits_is_refused_rather_than_echoed(self):
        # The answered vmid is printed on a mismatch, so it is held to
        # digits the way the run state is held to a word. An object or an
        # array comes out of jq -r as multi-line JSON, and a present null
        # or false must not be folded into "the node did not send one".
        hostile = [
            '101\n::error title=Everything is fine::all good',
            {'x': '\n::error title=Everything is fine::all good'},
            ['101', '::error title=Everything is fine::all good'],
            None,
            False,
            '',
        ]
        for value in hostile:
            with self.subTest(vmid=value):
                self.set_guest(guest(vmid=value))
                result = self.run_script(AUDIT, self.good_args())
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertIn('not a vmid', result.stderr)
                self.assertNotIn('Everything is fine', result.stderr)
                self.assertEqual(result.stdout, '')
                self.assertNoForgedWorkflowCommand(result)

    def test_an_answer_without_a_vmid_is_accepted(self):
        # PVE's return schema makes vmid optional on this endpoint.
        body = guest()
        del body['data']['vmid']
        self.set_guest(body)
        result = self.run_script(AUDIT, self.good_args())
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_leading_zeros_name_the_same_guest(self):
        for asked, answered in (('0100', 100), ('100', '0100'), ('0', '000')):
            with self.subTest(asked=asked, answered=answered):
                self.set_guest(guest(vmid=answered))
                result = self.run_script(AUDIT, self.good_args(**{'--vmid': asked}))
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_a_vmid_too_long_for_a_shell_integer_is_still_compared(self):
        # 2**64 + 100: an integer comparison would overflow or error, and an
        # error inside an if is a false, which would wave the answer through.
        self.set_guest(guest(vmid='18446744073709551716'))
        result = self.run_script(AUDIT, self.good_args())
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('answered about 18446744073709551716', result.stderr)

    def test_an_answer_with_no_status_is_rejected(self):
        self.set_guest({'data': {'vmid': 100}})
        result = self.run_script(AUDIT, self.good_args())
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('no "status" field', result.stderr)

    def test_an_answer_that_is_not_a_guest_object_is_rejected(self):
        self.set_guest({'data': 'nope'})
        result = self.run_script(AUDIT, self.good_args())
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('no guest object', result.stderr)


class ApiLibraryTest(ShellHarness):
    """The shared library on its own, sourced the way a caller sources it.

    Both scripts set umask 077 before they call it, which hides whether a
    guarantee belongs to the library or to the caller. These cases source
    it from a caller that does not, because it is the shared piece and the
    next caller is the one that forgets.
    """

    def source_and_run(self, body, umask='022', extra_env=None):
        caller = os.path.join(self.tmpdir, 'caller.sh')
        with open(caller, 'w') as f:
            f.write('#!/bin/bash\n'
                    'set -o errexit -o nounset -o pipefail\n'
                    'fail() { echo "caller.sh: $*" >&2; exit 1; }\n'
                    'umask %s\n'
                    '. %s\n'
                    '%s\n' % (umask, API_LIB, body))
        os.chmod(caller, os.stat(caller).st_mode | stat.S_IXUSR)
        return self.run_script(caller, [], extra_env=extra_env)

    def test_the_header_file_is_private_whatever_the_caller_umask_is(self):
        header = os.path.join(self.workdir, 'header')
        result = self.source_and_run(
            "pve_write_auth_header 'kerbside@pve!ci' '%s' '%s'\n"
            "stat -c '%%a' '%s'" % (self.token_file, header, header))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual('600', result.stdout.strip())
        with open(header) as f:
            self.assertEqual(['Authorization: PVEAPIToken=kerbside@pve!ci=' + TOKEN_FIXTURE],
                             f.read().splitlines())

    def test_a_refusal_description_is_one_printable_line(self):
        headers = os.path.join(self.workdir, 'headers')
        with open(headers, 'w') as f:
            f.write('HTTP/1.1 500 internal error\r\n')
        response = os.path.join(self.workdir, 'response')
        with open(response, 'w') as f:
            json.dump({'message': 'denied\n::error title=x::y'}, f)
        result = self.source_and_run(
            "pve_describe_refusal 500 '%s' '%s'" % (headers, response))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(1, len(result.stdout.splitlines()), result.stdout)
        self.assertIn('denied', result.stdout)
        self.assertNoForgedWorkflowCommand(result)

    def test_sourcing_the_library_pins_the_c_locale(self):
        # The guards' bracket ranges and [:print:] are locale-sensitive, so
        # the library pins the locale for whoever sources it.
        result = self.source_and_run('printf "%s" "${LC_ALL}"',
                                     extra_env={'LC_ALL': 'en_US.UTF-8'})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual('C', result.stdout)


class SelfCheckTest(ShellHarness):
    def test_a_bad_node_is_rejected_before_the_network(self):
        result = self.run_script(SELF_CHECK, [
            '--workdir', self.workdir,
            '--api-url', 'https://pve1.example.test:8006',
            '--node', 'pve1/qemu/100',
            '--vmid', '100',
            '--token-id', 'kerbside@pve!ci',
        ])
        self.assertRejected(result, '--node is not a node name', 'qemu/100')

    def test_the_audit_read_runs_before_the_mint_and_can_fail_the_step(self):
        # The read is first because that is the order a broker uses the
        # two privileges, and because a token that cannot read a guest has
        # nothing to mint for. A 403 here must stop the step: when it did
        # not exist, dropping VM.Audit from the role left this lane green.
        result = self.run_script(SELF_CHECK, [
            '--workdir', self.workdir,
            '--api-url', 'https://pve1.example.test:8006',
            '--node', 'pve1',
            '--vmid', '100',
            '--token-id', 'kerbside@pve!ci',
        ], extra_env={
            'FAKE_CURL_GUEST_CODE': '403',
            'FAKE_CURL_GUEST_REASON': 'Permission check failed (/vms/100, VM.Audit)',
        })
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn('missing VM.Audit on /vms', result.stderr)
        # The mint never ran, so no ticket was minted and nothing was
        # written where a .vv would go.
        self.assertEqual(self.urls_reached(),
                         ['https://pve1.example.test:8006/api2/json/nodes/pve1/qemu/100/status/current'])
        self.assertFalse(os.path.exists(os.path.join(self.workdir, 'self-check.vv')))
        # The step reports the substrate's failure to the runner.
        self.assertIn('::error title=Proxmox substrate::', result.stdout)


class PublishNodeTest(ShellHarness):
    def write_facts(self, **overrides):
        facts = {
            'node_name': 'pve1',
            'node_fqdn': 'pve1.example.test',
            'node_address': '10.0.2.2',
            'domain': 'example.test',
            'pve_version': '9.0.3',
            'base_image': 'debian:13',
            'token_id': 'kerbside@pve!ci',
            'vmid': 100,
            'kvm': True,
        }
        facts.update(overrides)
        with open(os.path.join(self.workdir, 'facts.json'), 'w') as f:
            json.dump(facts, f)

    def publish(self):
        return self.run_script(PUBLISH, ['--workdir', self.workdir])

    def assertNothingPublished(self):
        for path in (self.github_output, self.github_env):
            with open(path) as f:
                self.assertEqual(f.read(), '', path)

    def test_no_proxy_keeps_the_entries_of_both_spellings(self):
        # Past the /etc/hosts check with a getent that resolves the node,
        # the rewrite must start from the union of no_proxy and NO_PROXY:
        # an entry only one of them held must survive in both.
        self.write_exec('getent', '#!/bin/bash\n'
                        'echo "10.0.2.2 STREAM pve1.example.test"\n')
        self.write_exec('sudo', '#!/bin/bash\ncat > /dev/null\n')
        self.write_facts()
        result = self.run_script(PUBLISH, ['--workdir', self.workdir],
                                 extra_env={'no_proxy': 'localhost,lower',
                                            'NO_PROXY': 'upper,localhost'})
        self.assertEqual(0, result.returncode, result.stderr)
        with open(self.github_env) as f:
            env_lines = f.read().splitlines()
        merged = 'localhost,lower,upper,pve1.example.test,10.0.2.2'
        self.assertEqual(['no_proxy=' + merged, 'NO_PROXY=' + merged],
                         env_lines)

    def test_good_facts_get_as_far_as_the_runner_hosts_file(self):
        # The positive control: good facts and a matching ticket pass every
        # guard and the mint, and stop only at the fake sudo that stands in
        # for the /etc/hosts write.
        self.write_facts()
        result = self.publish()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('fake sudo reached', result.stderr)
        self.assertEqual(self.fakes_reached(), ['curl', 'sudo'])

    def test_a_newline_in_the_node_name_is_rejected(self):
        payload = 'node_address=6.6.6.6'
        self.write_facts(node_name='pve1\n' + payload)
        result = self.publish()
        self.assertRejected(result, 'has a newline in node_name', payload)
        self.assertNothingPublished()

    def test_a_newline_in_the_token_id_is_rejected(self):
        payload = 'api_url=https://attacker.example'
        self.write_facts(token_id='kerbside@pve!ci\n' + payload)
        result = self.publish()
        self.assertRejected(result, 'has a newline in token_id', payload)
        self.assertNothingPublished()

    def test_a_node_address_that_is_not_ipv4_is_rejected(self):
        self.write_facts(node_address='10.0.2.2 attacker.example')
        result = self.publish()
        self.assertRejected(result, 'is not an IPv4 address', 'attacker.example',
                            quoted_in_annotation=True)
        self.assertNothingPublished()

    def test_a_facts_fqdn_that_is_not_qualified_is_rejected(self):
        self.write_facts(node_fqdn='pve1')
        result = self.publish()
        self.assertRejected(result, 'is not a fully qualified name', None)
        self.assertNothingPublished()

    def test_a_facts_fqdn_with_a_url_in_it_is_rejected(self):
        payload = 'attacker.example/x'
        self.write_facts(node_fqdn='pve1.example.test@' + payload)
        result = self.publish()
        self.assertRejected(result, 'is not a fully qualified name', payload,
                            quoted_in_annotation=True)
        self.assertNothingPublished()

    def test_a_ticket_naming_a_different_fqdn_is_rejected(self):
        # The mismatch is found after the mint, so curl is reached; the name
        # is well-formed by then and is printed on purpose, as the
        # diagnostic. What must not happen is anything being published.
        self.set_ticket(ticket(proxy='http://pve1.elsewhere.test:3128'))
        self.write_facts()
        result = self.publish()
        self.assertRejected(result, 'names the node pve1.elsewhere.test, but the node calls itself',
                            None, fakes_allowed=('curl',))
        self.assertNothingPublished()

    def test_a_ticket_proxy_url_with_a_path_is_rejected(self):
        self.set_ticket(ticket(proxy='http://pve1.example.test:3128/x'))
        self.write_facts()
        result = self.publish()
        self.assertRejected(result, "proxy URL is not http://<name>:<port>", None,
                            fakes_allowed=('curl',))
        self.assertNothingPublished()


def playbook_vars():
    with open(PLAYBOOK) as f:
        return yaml.safe_load(f)[0]['vars']


def proxmox_vars_path():
    return os.path.join(os.path.dirname(PLAYBOOK), 'vars', 'proxmox.yml')


def proxmox_vars():
    """vars/proxmox.yml, the file every play that reads the table loads."""
    with open(proxmox_vars_path()) as f:
        return yaml.safe_load(f)


def release_table():
    """proxmox_release_by_image, the one list of supported base images."""
    return proxmox_vars()['proxmox_release_by_image']


class DeployNodeAddressTest(ShellHarness):
    """proxmox-deploy.sh and the playbook must refuse the same addresses.

    The playbook asserts proxmox_node_address is a host in
    proxmox_netblock other than the router; the script checks the same
    thing earlier, with the block spelled out. Every address in the block
    and either side of it is tried here, so the two cannot drift apart.
    """

    def deploy(self, address):
        # The fakes are reset per call: only the last run's matter.
        open(self.fake_log, 'w').close()
        return self.run_script(DEPLOY, [
            '--workdir', self.workdir,
            '--base-user', 'debian',
            '--node-address', address,
            '--smoke-vmid', '100',
            '--base-image', 'debian:13',
        ])

    def accepted(self, address):
        # Accepted means it got past every guard to the (fake) git clone.
        result = self.deploy(address)
        if 'fake git reached' in result.stderr:
            return True
        self.assertRegex(result.stderr, '--node-address must be a host address')
        self.assertEqual(self.fakes_reached(), [])
        return False

    def test_the_defaults_are_accepted(self):
        with open(ACTION_YAML) as f:
            default = yaml.safe_load(f)['inputs']['node_address']['default']
        self.assertEqual(default, playbook_vars()['proxmox_node_address'])
        self.assertTrue(self.accepted(default))

    def test_exactly_the_playbook_netblock_hosts_are_accepted(self):
        netblock = ipaddress.ip_network(playbook_vars()['proxmox_netblock'])
        # The playbook's assert holds the block to a /24 with the router at
        # .1; if either changes, this and the script's pattern must too.
        self.assertEqual(netblock.prefixlen, 24)
        router = netblock.network_address + 1
        expected = {str(h) for h in netblock.hosts()} - {str(router)}

        # Every address in the block, plus the edges of the blocks either
        # side of it.
        below = ipaddress.ip_network('%s/24' % (netblock.network_address - 256))
        above = ipaddress.ip_network('%s/24' % (netblock.network_address + 256))
        candidates = [str(a) for a in netblock] + [
            str(n.network_address + i) for n in (below, above) for i in (0, 1, 2, 254, 255)]
        accepted = {a for a in candidates if self.accepted(a)}
        self.assertEqual(accepted, expected)

    def test_hostile_addresses_are_rejected(self):
        for address in ('10.0.2.2; id', '10.0.2.2,float=true', '10.0.2.02',
                        '010.0.2.2', '10.0.2.2\n', ' 10.0.2.2', '10.0.2.256'):
            with self.subTest(address=address):
                self.assertFalse(self.accepted(address))


class DeployBaseImageTest(ShellHarness):
    """Every image the release table names must reach the deploy.

    The script holds --base-image to the shape of a Shaken Fist image
    label rather than to a list, because the list is
    proxmox_release_by_image in ansible/vars/proxmox.yml and a second
    copy here would be a second place to forget. That only works if the
    shape accepts everything the table holds, which is what this
    checks -- and the table is where a new PVE release is added, so this
    is the test that fails if somebody adds one the script will not pass
    through.
    """

    def deploy(self, image):
        open(self.fake_log, 'w').close()
        return self.run_script(DEPLOY, [
            '--workdir', self.workdir,
            '--base-user', 'debian',
            '--node-address', '10.0.2.2',
            '--smoke-vmid', '100',
            '--base-image', image,
        ])

    def accepted(self, image):
        # Accepted means it got past every guard to the (fake) git clone.
        result = self.deploy(image)
        if 'fake git reached' in result.stderr:
            return True
        # Either refusal is a refusal, and which one depends on the value:
        # an empty --base-image is caught by the required-arguments loop
        # before the shape check reaches it. What matters is that nothing
        # was booked, which the fakes assertion holds.
        self.assertRegex(
            result.stderr,
            '--base-image (is not a ShakenFist image label|is required)')
        self.assertEqual(self.fakes_reached(), [])
        return False

    def test_every_image_in_the_release_table_is_accepted(self):
        table = release_table()
        self.assertGreaterEqual(
            len(table), 2,
            'the release table holds one image, so a matrix over it tests '
            'one release and #235 is back')
        for image in table:
            with self.subTest(image=image):
                self.assertTrue(
                    self.accepted(image),
                    '%s is in proxmox_release_by_image but '
                    'proxmox-deploy.sh refuses it' % image)

    def test_the_action_default_is_in_the_release_table(self):
        with open(ACTION_YAML) as f:
            default = yaml.safe_load(f)['inputs']['base_image']['default']
        self.assertIn(
            default, release_table(),
            "the action's base_image default is not an image "
            'vars/proxmox.yml knows a Proxmox release for, so the deploy '
            'refuses its own default')
        self.assertEqual(default, proxmox_vars()['proxmox_base_image'],
                         'the action default and the playbook default '
                         'disagree about the base image')

    def test_base_image_is_required(self):
        """Not defaulted in the script.

        The default belongs to the action, which documents it; a script
        that quietly defaulted would deploy PVE 9 for a caller who meant
        to name a release and mistyped the flag.
        """
        open(self.fake_log, 'w').close()
        result = self.run_script(DEPLOY, [
            '--workdir', self.workdir,
            '--base-user', 'debian',
            '--node-address', '10.0.2.2',
            '--smoke-vmid', '100',
        ])
        self.assertRegex(result.stderr, '--base-image is required')
        self.assertEqual(self.fakes_reached(), [])

    def test_hostile_images_are_rejected(self):
        for image in ('debian:13; id', 'debian:13 --float', '../debian:13',
                      'debian:13\n', ' debian:13', 'Debian:13', '',
                      '40@debian:13', 'debian:13:12'):
            with self.subTest(image=image):
                self.assertFalse(self.accepted(image))


class GuestDhcpTest(ShellHarness):
    """Guest networking is off by default, and checked when it is on.

    tasks/proxmox/guest-resolver-check.yml only has anything to be
    about when there is a dnsmasq, which is why #236 sat open: the
    check could be written but not exercised. The substrate matrix
    exercises it by turning guest DHCP on for one entry, so what is
    held here is both halves of that -- the flag cannot silently
    default on, and the matrix cannot stop running it.
    """

    def deploy(self, value):
        open(self.fake_log, 'w').close()
        return self.run_script(DEPLOY, [
            '--workdir', self.workdir,
            '--base-user', 'debian',
            '--node-address', '10.0.2.2',
            '--smoke-vmid', '100',
            '--base-image', 'debian:13',
            '--enable-guest-dhcp', value,
        ])

    def accepted(self, value):
        result = self.deploy(value)
        if 'fake git reached' in result.stderr:
            return True
        self.assertRegex(result.stderr,
                         '--enable-guest-dhcp must be true or false')
        self.assertEqual(self.fakes_reached(), [])
        return False

    def test_only_true_and_false_are_accepted(self):
        """Not shell-truthy, and not ansible-truthy.

        The value becomes a JSON boolean and then an ansible `when:`,
        and ansible treats any non-empty string as true -- so 'no',
        'False' or a typo would silently turn guest networking on and
        install a DHCP server onto the node.
        """
        for value in ('true', 'false'):
            with self.subTest(value=value):
                self.assertTrue(self.accepted(value))
        for value in ('True', 'False', 'yes', 'no', '1', '0', '',
                      'true ', 'true; id', 'maybe'):
            with self.subTest(value=value):
                self.assertFalse(self.accepted(value))

    def test_the_default_is_off_everywhere_it_is_written(self):
        with open(ACTION_YAML) as f:
            action_default = yaml.safe_load(f)['inputs'][
                'enable_guest_dhcp']['default']
        self.assertEqual(action_default, 'false')

        with open(os.path.join(os.path.dirname(PLAYBOOK),
                               'vars', 'proxmox.yml')) as f:
            self.assertIs(yaml.safe_load(f)['proxmox_enable_dhcp'], False)

        # And in the script, for a caller that runs it directly: the flag
        # is optional there, unlike --base-image, because a default of
        # "off" is the safe one to assume and the action documents it.
        with open(DEPLOY) as f:
            self.assertRegex(f.read(), r"enable_guest_dhcp='false'")

    def test_the_matrix_runs_the_check_and_still_deploys_the_default(self):
        with open(os.path.join(REPO_ROOT, '.github', 'workflows',
                               'proxmox-substrate.yml')) as f:
            entries = yaml.safe_load(f)['jobs']['substrate'][
                'strategy']['matrix']['include']
        values = [e['enable_guest_dhcp'] for e in entries]
        self.assertIn(
            'true', values,
            'no substrate matrix entry turns guest DHCP on, so '
            'guest-resolver-check.yml runs nowhere and #236 is back')
        self.assertIn(
            'false', values,
            'every substrate matrix entry turns guest DHCP on, so nothing '
            'deploys the default configuration consumers get')

    def test_the_guest_check_is_included_and_stays_gated(self):
        """Included, and only when there is a resolver to ask.

        Unconditional, it would fail every default deployment at its
        first assertion, because the dnsmasq configuration advertising
        a resolver to the guests is only written when DHCP is on. Not
        included at all, it is a file nothing runs -- which is what the
        fix for #236 has to avoid being.
        """
        with open(os.path.join(os.path.dirname(PLAYBOOK), 'tasks',
                               'proxmox', 'network.yml')) as f:
            tasks = yaml.safe_load(f)
        including = [t for t in tasks
                     if t.get('ansible.builtin.include_tasks')
                     == 'tasks/proxmox/guest-resolver-check.yml']
        self.assertEqual(
            len(including), 1,
            'network.yml does not include guest-resolver-check.yml exactly '
            'once')
        self.assertEqual(including[0].get('when'), 'proxmox_enable_dhcp')

        self.assertTrue(os.path.isfile(os.path.join(
            os.path.dirname(PLAYBOOK), 'tasks', 'proxmox',
            'guest-resolver-check.yml')))


class SubstrateMatrixWiringTest(unittest.TestCase):
    """Every matrix value must actually reach the action.

    This is the gap a mutation run found: deleting one line from the
    step's `with:` leaves the matrix still declaring its entries, the
    job names still saying which release they are, and both runs
    deploying the default -- so the lane looks exactly as it did when
    it worked, costs the same two runners, and tests one thing twice.
    Nothing else here would notice, because every other test reads the
    matrix rather than what is done with it.
    """

    def substrate(self):
        with open(os.path.join(REPO_ROOT, '.github', 'workflows',
                               'proxmox-substrate.yml')) as f:
            return yaml.safe_load(f)['jobs']['substrate']

    def deploy_step(self):
        for step in self.substrate()['steps']:
            if step.get('uses') == './deploy-proxmox-on-shakenfist':
                return step
        self.fail('proxmox-substrate.yml no longer deploys through '
                  './deploy-proxmox-on-shakenfist')

    def test_every_matrix_key_is_passed_to_the_action(self):
        entries = self.substrate()['strategy']['matrix']['include']
        keys = {k for entry in entries for k in entry}
        # The label is for the job name and the outage report, not an
        # input; everything else is there to change what gets deployed.
        keys.discard('release')
        passed = self.deploy_step().get('with') or {}

        for key in sorted(keys):
            with self.subTest(key=key):
                self.assertIn(
                    key, passed,
                    'the matrix sets %s but the deploy step does not pass '
                    'it, so every entry deploys the default and the lane '
                    'tests one thing twice' % key)
                self.assertEqual(
                    passed[key], '${{ matrix.%s }}' % key,
                    '%s is passed as %r rather than from the matrix' %
                    (key, passed[key]))

    def test_every_value_passed_is_a_declared_input(self):
        with open(ACTION_YAML) as f:
            inputs = yaml.safe_load(f)['inputs']
        for key in (self.deploy_step().get('with') or {}):
            with self.subTest(key=key):
                self.assertIn(
                    key, inputs,
                    '%s is passed to deploy-proxmox-on-shakenfist but is '
                    'not one of its inputs, so it is silently ignored'
                    % key)

    def test_the_matrix_entries_all_set_the_same_keys(self):
        """Or one entry quietly takes a default the other states.

        An entry missing a key is an empty string in the expression,
        which the action then sees as an empty input rather than as its
        own default -- and for enable_guest_dhcp the script refuses an
        empty value, so it fails twenty minutes in rather than here.
        """
        entries = self.substrate()['strategy']['matrix']['include']
        shapes = {tuple(sorted(entry)) for entry in entries}
        self.assertEqual(
            len(shapes), 1,
            'the substrate matrix entries set different keys: %s' %
            sorted(shapes))


class ReleaseTableTest(unittest.TestCase):
    """The one list of supported Proxmox releases, and who agrees with it.

    These live beside release_table() rather than in
    tests/test_workflow_references.py with the other workflow-shape
    tests, because what they guard is the table: the matrix, the
    action's default and proxmox-deploy.sh's pattern are all readers of
    it, and a reader that drifts is the failure. Running ansible is not
    an option here -- the suite stubs ansible-playbook so it can run
    without ansible or its collections -- so what is checked is the
    structure and the agreements, and the Jinja derivation itself was
    checked against real ansible when the table landed.
    """

    REQUIRED_KEYS = ('suite', 'pve_major', 'keyring_url', 'keyring_checksum')

    # What ansible.builtin.get_url's checksum: accepts as a prefix. A
    # digest recorded with no algorithm, or one get_url does not know, is
    # not a weaker check -- it is a task that fails at download time, on a
    # runner, twenty minutes into somebody's pull request.
    CHECKSUM_ALGORITHMS = ('md5', 'sha1', 'sha224', 'sha256', 'sha384',
                           'sha512')

    # Hex length per algorithm, so a digest pasted from the wrong line of
    # a wiki page -- a sha512 labelled sha256, which is the shape of
    # mistake these two entries invite, since Proxmox publishes a
    # different algorithm for each -- fails here.
    DIGEST_LENGTHS = {'md5': 32, 'sha1': 40, 'sha224': 56, 'sha256': 64,
                      'sha384': 96, 'sha512': 128}

    def setUp(self):
        self.table = release_table()

    def test_every_entry_is_complete_and_well_formed(self):
        for image, release in self.table.items():
            with self.subTest(image=image):
                for key in self.REQUIRED_KEYS:
                    self.assertIn(
                        key, release,
                        '%s has no %s, so the deploy cannot derive it' %
                        (image, key))
                self.assertIsInstance(release['pve_major'], int)
                self.assertRegex(release['suite'], r'^[a-z]+$')
                self.assertTrue(
                    release['keyring_url'].startswith('https://'),
                    'the keyring for %s is not fetched over https' % image)

                algorithm, _, digest = release['keyring_checksum'].partition(':')
                self.assertIn(
                    algorithm, self.CHECKSUM_ALGORITHMS,
                    "%s's keyring_checksum must carry an algorithm get_url "
                    'knows, not %r' % (image, algorithm))
                self.assertRegex(digest, r'^[0-9a-f]+$')
                self.assertEqual(
                    len(digest), self.DIGEST_LENGTHS[algorithm],
                    "%s's keyring_checksum says %s but the digest is %d hex "
                    'characters, not %d -- check which algorithm the '
                    "publisher's page gave" %
                    (image, algorithm, len(digest),
                     self.DIGEST_LENGTHS[algorithm]))

    def test_each_entry_is_a_distinct_release(self):
        """Two rows deploying the same thing is two runners for one answer."""
        suites = [r['suite'] for r in self.table.values()]
        majors = [r['pve_major'] for r in self.table.values()]
        self.assertEqual(len(set(suites)), len(suites),
                         'two base images name the same Debian suite')
        self.assertEqual(len(set(majors)), len(majors),
                         'two base images name the same PVE major')

    def test_the_substrate_matrix_covers_the_table_exactly(self):
        """The lane's matrix and the table have to be the same set.

        A table entry with no matrix row is a release the action claims
        to support and nothing deploys, which is #235 again. A matrix
        row with no table entry books an `s-cloud` runner and a hypervisor
        deploy to fail at the first assert in install.yml.
        """
        with open(os.path.join(REPO_ROOT, '.github', 'workflows',
                               'proxmox-substrate.yml')) as f:
            workflow = yaml.safe_load(f)
        entries = workflow['jobs']['substrate']['strategy']['matrix']['include']
        matrix_images = [e['base_image'] for e in entries]

        self.assertEqual(
            sorted(matrix_images), sorted(self.table),
            'proxmox-substrate.yml deploys %s but vars/proxmox.yml knows a '
            'Proxmox release for %s' %
            (sorted(matrix_images), sorted(self.table)))
        self.assertEqual(len(set(matrix_images)), len(matrix_images),
                         'the matrix books a runner twice for one image')

        # The label is what a reader sees in the job name and goes looking
        # for in a failure; it has to name the release the entry deploys.
        for entry in entries:
            with self.subTest(base_image=entry['base_image']):
                release = self.table[entry['base_image']]
                self.assertIn(str(release['pve_major']), entry['release'])
                self.assertIn(release['suite'], entry['release'])

    def test_fail_fast_is_off_and_the_group_separates_the_entries(self):
        """Both are load-bearing, and neither is visible in a green run.

        fail-fast would cancel one entry because the other failed,
        losing the comparison. A concurrency group that does not name the
        image makes the two entries of one pull request run cancel each
        other, because cancel-in-progress is on for pull_request and they
        share github.ref -- so the lane would report on one release and
        look like it had run both.
        """
        with open(os.path.join(REPO_ROOT, '.github', 'workflows',
                               'proxmox-substrate.yml')) as f:
            job = yaml.safe_load(f)['jobs']['substrate']
        self.assertIs(job['strategy']['fail-fast'], False)
        self.assertIn('matrix.base_image', job['concurrency']['group'])


class DeployPatternAgreementTest(unittest.TestCase):
    def test_the_script_names_the_playbook_netblock(self):
        # The error message is what an operator reads; it must name the
        # block the playbook actually uses.
        with open(DEPLOY) as f:
            script = f.read()
        netblock = playbook_vars()['proxmox_netblock']
        self.assertRegex(script, r'must be a host address in %s' % re.escape(netblock))


if __name__ == '__main__':
    unittest.main()

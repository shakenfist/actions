#!/usr/bin/env python3

"""The checks and fix-ups the Proxmox install play performs, by shape.

tasks/proxmox/ holds tasks whose whole job is to refuse a state the
deploy would otherwise go green in. Two of them are only as good as
the thing they look at, and both were written against PVE 9 and the
trixie base image alone:

* disable-enterprise-repos.yml has to find a repository definition
  whose FORMAT follows the PVE major, so a search for one format
  silently covers half the matrix.
* guest-resolver-check.yml has to ask for a name the node cannot
  answer out of its own /etc/hosts, or a dnsmasq with no forwarders at
  all passes it.

Running ansible is not an option here -- the suite stubs
ansible-playbook so it can run without ansible or its collections -- so
what is checked is the structure, and the regexes against the real
published lines. The Jinja and the find/replace pair were run against
real ansible when they landed.

These are in their own module rather than beside the other
Proxmox tests in tests/test_proxmox_shell_validation.py, whose subject
is the shell helpers run with hostile arguments: that file was at its
size ratchet, and a task-file-shape test is not a guard test. Its
ReleaseTableTest and GuestDhcpTest stay where they are for the reason
their own docstrings give -- they are about the release table and the
flag that reaches these checks, and their readers live there.
"""

import os
import re
import unittest

import yaml

from tests.helpers import REPO_ROOT


PLAYBOOK = os.path.join(REPO_ROOT, 'ansible', 'proxmox-single-node.yml')
TASKS = os.path.join(REPO_ROOT, 'ansible', 'tasks', 'proxmox')


class EnterpriseRepoTest(unittest.TestCase):
    """Both repository formats, because the matrix deploys both majors.

    The format of the enterprise repository definition follows the PVE
    major, and the task that disables it was written against PVE 9
    alone: it searched "*.sources" with a '^URIs:' regex, which on
    bookworm matched nothing and skipped silently, leaving a 401 in
    place for every later apt run on the node while the deploy went
    green.

    What is held here is the pair of regexes against the real published
    lines rather than the shape of the task, because a regex that
    matches nothing is indistinguishable from one that works -- the
    same hazard the anchoring comment in the task describes.
    ansible.builtin.find's "contains" is applied with re.match, not
    re.search, so that is what is used here too.

    The fixtures are what the packages ship, read out of them:

      pve-manager 8.4.21 (bookworm, pve-no-subscription)
        /etc/apt/sources.list.d/pve-enterprise.list
      pve-manager 9.3.1 (trixie, pve-no-subscription)
        /etc/apt/sources.list.d/pve-enterprise.sources
    """

    REPOS = os.path.join(TASKS, 'disable-enterprise-repos.yml')

    PVE8_LIST = 'deb https://enterprise.proxmox.com/debian/pve bookworm pve-enterprise\n'

    PVE9_SOURCES = (
        'Types: deb\n'
        'URIs: https://enterprise.proxmox.com/debian/pve\n'
        'Suites: trixie\n'
        'Components: pve-enterprise\n'
        'Signed-By: /usr/share/keyrings/proxmox-archive-keyring.gpg\n')

    # What install.yml writes itself, and what a disabled .list looks
    # like after the task has run once. Neither may match, or the task
    # turns off the repository the install needs, or reports a change on
    # every run.
    NO_SUBSCRIPTION_SOURCES = (
        'Types: deb\n'
        'URIs: http://download.proxmox.com/debian/pve\n'
        'Suites: trixie\n'
        'Components: pve-no-subscription\n'
        'Signed-By: /usr/share/keyrings/proxmox-archive-keyring.gpg\n')

    NO_SUBSCRIPTION_LIST = \
        'deb http://download.proxmox.com/debian/pve bookworm pve-no-subscription\n'

    def setUp(self):
        with open(self.REPOS) as f:
            self.tasks = yaml.safe_load(f)

    def finder(self, pattern):
        """The find task searching for one filename pattern."""
        found = [t['ansible.builtin.find'] for t in self.tasks
                 if 'ansible.builtin.find' in t
                 and t['ansible.builtin.find'].get('patterns') == pattern]
        self.assertEqual(
            len(found), 1,
            'disable-enterprise-repos.yml has %d find tasks for %s, so one '
            'of the two formats Proxmox ships is unhandled' %
            (len(found), pattern))
        self.assertEqual(found[0]['paths'], '/etc/apt/sources.list.d')
        return found[0]

    def matches(self, pattern, content):
        """find's "contains", applied the way find applies it."""
        regex = re.compile(self.finder(pattern)['contains'])
        return any(regex.match(line) for line in content.splitlines())

    def test_the_deb822_regex_matches_what_pve_9_ships(self):
        self.assertTrue(self.matches('*.sources', self.PVE9_SOURCES))
        self.assertFalse(
            self.matches('*.sources', self.NO_SUBSCRIPTION_SOURCES),
            'the deb822 regex matches pve-no-subscription, which is the '
            'repository the install needs')

    def test_the_one_line_regex_matches_what_pve_8_ships(self):
        self.assertTrue(
            self.matches('*.list', self.PVE8_LIST),
            "nothing matches PVE 8's one-line enterprise repository, so the "
            'bookworm matrix entry deploys green with a 401 in apt')
        self.assertFalse(
            self.matches('*.list', self.NO_SUBSCRIPTION_LIST),
            'the one-line regex matches pve-no-subscription, which is the '
            'repository the install needs')

    def test_disabling_a_one_line_repository_is_idempotent(self):
        """A commented line must not match on the next run.

        The task is included twice per deploy and the whole play is
        meant to converge on a re-run, so a replace that matched its own
        output would report a change for ever.
        """
        replacing = [t['ansible.builtin.replace'] for t in self.tasks
                     if 'ansible.builtin.replace' in t]
        self.assertEqual(
            len(replacing), 1,
            'expected exactly one replace task, disabling the one-line '
            'enterprise repositories')
        regex = re.compile(replacing[0]['regexp'], re.MULTILINE)
        replacement = replacing[0]['replace'].replace(r'\1', r'\g<1>')

        disabled = regex.sub(replacement, self.PVE8_LIST)
        self.assertEqual(
            disabled,
            '# deb https://enterprise.proxmox.com/debian/pve bookworm '
            'pve-enterprise\n')
        self.assertEqual(regex.sub(replacement, disabled), disabled,
                         'a second run comments the line again')
        self.assertFalse(self.matches('*.list', disabled),
                         'find still reports the disabled file, so the task '
                         'reports a change on every run')

    def test_apt_is_asserted_usable_after_the_repositories_are_disabled(self):
        """The property the whole file exists for, and nothing else checks.

        install.yml runs no further "apt update" after proxmox-ve is
        installed, so without this a repository the task failed to find
        leaves the deploy green and every later apt run on the node
        broken -- which is how the PVE 8 gap would have shipped.
        """
        updates = [t['ansible.builtin.apt'] for t in self.tasks
                   if 'ansible.builtin.apt' in t
                   and t['ansible.builtin.apt'].get('update_cache')]
        self.assertEqual(
            len(updates), 1,
            'disable-enterprise-repos.yml does not update the apt cache, so '
            'an enterprise repository it missed fails nothing')
        self.assertIs(self.tasks[-1].get('ansible.builtin.apt'), updates[0],
                      'the apt update is not the last task, so it does not '
                      'check the state the file leaves behind')


class GuestResolverForwardingTest(unittest.TestCase):
    """The guest resolver check has to prove forwarding, not /etc/hosts.

    dnsmasq reads /etc/hosts unless told not to, and install.yml writes
    the node's own FQDN into it pointing at proxmox_mgmt_address -- so a
    check that only digs that name is answered locally, with precisely
    the expected address, by a dnsmasq with no forwarders at all. That
    is the first of the two states the file was written to catch, and
    the version of it that shipped would have passed.

    So the file must also dig a name the node cannot answer out of
    /etc/hosts. The one it uses is the node's own ShakenFist instance
    name, which the fabric's per-network dnsmasq serves (dns: true) and
    which install.yml removes from /etc/hosts on its way past.
    """

    CHECK = os.path.join(TASKS, 'guest-resolver-check.yml')

    def setUp(self):
        with open(self.CHECK) as f:
            self.tasks = yaml.safe_load(f)
        self.digs = [t for t in self.tasks
                     if 'dig ' in str(t.get('ansible.builtin.command', ''))]

    def test_a_dig_asks_for_a_name_that_is_not_in_etc_hosts(self):
        hosts_names = [d for d in self.digs
                       if 'inventory_hostname' in d['ansible.builtin.command']]
        fabric_names = [d for d in self.digs
                        if 'proxmox_fabric_name' in d['ansible.builtin.command']]
        self.assertTrue(
            hosts_names,
            'nothing digs the node FQDN, which is the name a console client '
            'inside a guest is handed in its ticket')
        self.assertTrue(
            fabric_names,
            'every dig asks for a name in the node\'s /etc/hosts, which '
            'dnsmasq answers locally -- so a dnsmasq with no forwarders at '
            'all passes this check')

        # Both queries go to the guest bridge, not to the node's own
        # resolver: the resolver under test is the dnsmasq a guest uses.
        for task in self.digs:
            with self.subTest(task=task['name']):
                self.assertIn('@{{ proxmox_vm_gateway }}',
                              task['ansible.builtin.command'])

    def test_the_forwarded_name_is_asserted_on(self):
        """A query nothing asserts over is a query that proves nothing."""
        registered = [d['register'] for d in self.digs
                      if 'proxmox_fabric_name' in d['ansible.builtin.command']]
        asserted = ' '.join(
            str(t['ansible.builtin.assert']['that']) for t in self.tasks
            if 'ansible.builtin.assert' in t)
        for name in registered:
            with self.subTest(register=name):
                self.assertIn(name, asserted)

    def test_the_forwarder_read_covers_the_hop_dnsmasq_forwards_to(self):
        """dnsmasq's own files cannot hold the black hole.

        network.yml writes "no-resolv" and "server=127.0.0.53" by
        design, so a grep of /etc/dnsmasq.conf and /etc/dnsmasq.d
        catches only a hand-edited config -- while #3300 arriving one
        hop further out sits in resolved's per-link upstreams, which is
        where that single forwarder sends everything. A read that does
        not follow the chain asserts over output the failure cannot
        appear in.
        """
        reads = [str(t['ansible.builtin.shell']) for t in self.tasks
                 if 'ansible.builtin.shell' in t]
        chain = ' '.join(reads)
        for source in ('resolvectl dns', '/run/dnsmasq/resolv.conf',
                       '/etc/dnsmasq.d/*.conf'):
            with self.subTest(source=source):
                self.assertIn(
                    source, chain,
                    'the forwarder read does not look at %s, so a black hole '
                    'there is invisible to the assertion over it' % source)

    def test_every_read_lets_the_assertion_do_the_reporting(self):
        """grep exits 1 when the line is absent, and absent is the finding.

        Each read here is followed by an assert whose fail_msg says
        what was expected and what was found. A read that dies on a
        bare non-zero status instead -- a plain grep, or one under
        errexit with no `|| true` -- never reaches it, and the
        length-based conditions could only ever see one line or more,
        never none.
        """
        for task in self.tasks:
            if 'ansible.builtin.command' in task:
                with self.subTest(task=task['name']):
                    self.assertIs(
                        task.get('failed_when'), False,
                        '%r can fail on a non-zero status before its '
                        'assertion runs' % task['name'])
            if 'ansible.builtin.shell' in task:
                with self.subTest(task=task['name']):
                    cmd = task['ansible.builtin.shell']['cmd']
                    for line in cmd.splitlines():
                        stripped = line.strip()
                        if (stripped.startswith(('grep', 'cat', 'resolvectl'))
                                and not stripped.endswith('|| true')):
                            self.fail(
                                '%r runs %r under errexit with no "|| true", '
                                'so an absent line kills the task before its '
                                'assertion' % (task['name'], stripped))

    def test_the_playbook_carries_the_fabric_name_into_the_install_play(self):
        """The instance name is only known in the play that creates it.

        proxmox_fabric_name reaches the install play through add_host,
        like proxmox_mgmt_address. Without it the check fails on an
        undefined variable at the dig, on a runner, after the install.
        """
        with open(PLAYBOOK) as f:
            provisioning = yaml.safe_load(f)[0]
        adding = [t['ansible.builtin.add_host'] for t in provisioning['tasks']
                  if 'ansible.builtin.add_host' in t]
        self.assertEqual(len(adding), 1)
        self.assertEqual(adding[0]['proxmox_fabric_name'],
                         '{{ proxmox_instance.meta.name }}')


if __name__ == '__main__':
    unittest.main()

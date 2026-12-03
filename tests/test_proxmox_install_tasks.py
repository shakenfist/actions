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
is the shell helpers run with hostile arguments: a task-file-shape
test is a different subject, and that is the whole of the reason --
that file is under the size ratchet's threshold and this pull request
adds to it, so size is not what moved these out. Its
ReleaseTableTest and GuestDhcpTest stay where they are for the reason
their own docstrings give -- they are about the release table and the
flag that reaches these checks, and their readers live there.

BaseImageScopeTest is here by the same division: it is about where the
playbook defines proxmox_base_image and where it asserts over it,
which is playbook shape rather than a script refusing an argument.
"""

import os
import re
import unittest

import yaml

from tests.helpers import REPO_ROOT


PLAYBOOK = os.path.join(REPO_ROOT, 'ansible', 'proxmox-single-node.yml')
TASKS = os.path.join(REPO_ROOT, 'ansible', 'tasks', 'proxmox')


def plays():
    with open(PLAYBOOK) as f:
        return yaml.safe_load(f)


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
        # And it is a read, not a change. The file is included twice per
        # deploy and this task runs on both, so reported as changed it
        # costs the play its converge-on-rerun signal for good -- on a
        # file whose whole job is to report a state rather than reach one.
        self.assertIs(
            self.tasks[-1].get('changed_when'), False,
            'the verification apt update reports changed on every deploy, so '
            'the play can never converge on a rerun')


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

    def conditions(self):
        """Every assert condition in the file, whitespace normalised."""
        found = []
        for task in self.tasks:
            block = task.get('ansible.builtin.assert')
            if block:
                found.extend(' '.join(str(c).split()) for c in block['that'])
        self.assertTrue(found, 'no assertions found in %s' % self.CHECK)
        return found

    def test_no_assertion_matches_an_address_as_a_substring(self):
        """An address in a string is not the address being answered.

        `proxmox_mgmt_address in _pve_guest_dig.stdout` is satisfied by
        10.0.2.20 when the expected answer is 10.0.2.2 -- a stale fabric
        record on a reused network is exactly that -- and by the address
        appearing anywhere else in dig's output. The assertions here are
        otherwise impossible to pass accidentally, which is the point of
        them, so the comparison has to be against the parsed rdata: the
        last field of each answer line.
        """
        for condition in self.conditions():
            for var in ('proxmox_mgmt_address', 'proxmox_vm_gateway'):
                if not condition.startswith('%s in' % var):
                    continue
                with self.subTest(condition=condition):
                    self.assertNotRegex(
                        condition, r'in \S*\.stdout\b',
                        'this tests %s against the whole output, so a '
                        'wrong answer sharing its prefix passes' % var)
                    self.assertIn(
                        "map('last')", condition,
                        'this does not compare the parsed rdata, so what '
                        'it matches is not necessarily the answer')

    def test_no_assertion_indexes_a_split_by_position(self):
        """Total expressions, not expressions assert's order makes safe.

        `stdout.split(',')[1]` raises when grep found nothing, because
        an empty string splits to a one-element list. It is safe only
        while a length check sits above it in the same `that` list and
        assert stops at the first false condition -- so a reordering, or
        a condition added above it, turns "the line is absent", which
        this file exists to report, into a Jinja index error. A slice is
        total and says the same thing.

        Verified against ansible-core 2.19.11: the slice form here
        yields [] for empty output and ['10.10.0.1'] for a real
        dhcp-option line, and the rdata form yields the answer
        addresses.
        """
        for condition in self.conditions():
            with self.subTest(condition=condition):
                self.assertNotRegex(
                    condition, r'split\([^)]*\)\[\d+\]',
                    'this indexes a split by position, which raises on '
                    'the absent-line case the assertion is meant to '
                    'report; slice instead')

    def test_the_advertised_resolver_is_the_only_one_advertised(self):
        """A second resolver on the line is the leak, not a detail.

        dhcp-option=option:dns-server takes a list, so a line naming
        the bridge and then 192.168.122.1 hands the guest the libvirt
        black hole as its second resolver. Comparing every field after
        the option name against a one-element list refuses that; any
        form that looks at one field cannot.
        """
        advertised = [c for c in self.conditions()
                      if '_pve_guest_dns_option' in c and 'length' not in c]
        self.assertEqual(
            len(advertised), 1,
            'expected exactly one condition over the advertised resolver')
        self.assertIn('== [proxmox_vm_gateway]', advertised[0],
                      'the advertised resolver is not held to being the '
                      'guest bridge and nothing else')

    def test_both_reads_look_at_the_same_dnsmasq_files(self):
        """One file for the advertisement and a directory for the chain
        is a leak one file along.

        dnsmasq honours a dhcp-option in any file in
        /etc/dnsmasq.d, so reading proxmox-guests.conf alone could not
        see a second file advertising a second resolver -- which is
        exactly what the "== [proxmox_vm_gateway]" comparison above
        exists to refuse, and what the forwarder read already globs
        for. Read the same set and the one-line length check reports
        the second file as the second line it is.

        The glob is also why this read is a shell task: command does
        not expand one, so the same argument would reach grep as a
        literal path and match nothing, which is a check passing
        having looked at nothing.
        """
        reads = {}
        for task in self.tasks:
            if 'ansible.builtin.shell' in task:
                reads[task['name']] = str(task['ansible.builtin.shell'])
        advertised = [cmd for cmd in reads.values()
                      if 'dhcp-option=option:dns-server' in cmd]
        self.assertEqual(
            len(advertised), 1,
            'expected exactly one read of what dnsmasq advertises, as a '
            'shell task: %r' % sorted(reads))
        for path in ('/etc/dnsmasq.conf', '/etc/dnsmasq.d/*.conf'):
            with self.subTest(path=path):
                self.assertIn(
                    path, advertised[0],
                    'the advertised-resolver read does not cover %s, so a '
                    'dns-server option there is invisible to the assertion '
                    'that the guests are told the bridge and nothing else'
                    % path)

    def test_the_names_the_digs_need_are_asserted_defined_first(self):
        """An undefined variable inside a dig is a fault with no name.

        proxmox_fabric_name reaches the install play only through the
        add_host in proxmox-single-node.yml, so a run that got here
        another way -- --start-at-task, a --limit, or a caller
        including network.yml directly, which is the case install.yml's
        second copy of its base-image assert was added for -- dies on a
        Jinja undefined inside a dig command line. That reports the
        variable, not the add_host that was skipped.
        """
        names = [t.get('name') for t in self.tasks]
        asserts = [(i, t) for i, t in enumerate(self.tasks)
                   if 'ansible.builtin.assert' in t]
        guards = [(i, t) for i, t in asserts
                  if any('is defined' in str(c)
                         for c in t['ansible.builtin.assert']['that'])]
        self.assertTrue(
            guards,
            'nothing in guest-resolver-check.yml asserts its variables are '
            'defined, so the file fails on a Jinja undefined rather than on '
            'a message naming the add_host that was skipped: %r' % names)
        first, guard = guards[0]
        self.assertEqual(
            first, 0,
            'the definedness guard is not the first task, so a task before '
            'it can still fail on the undefined variable')
        conditions = ' '.join(str(c)
                              for c in guard['ansible.builtin.assert']['that'])
        for variable in ('proxmox_fabric_name', 'proxmox_vm_gateway'):
            with self.subTest(variable=variable):
                self.assertIn(
                    '%s is defined' % variable, conditions,
                    '%s is used by this file and is not guarded' % variable)
        self.assertIn(
            'add_host', guard['ansible.builtin.assert']['fail_msg'],
            'the guard does not say where the missing variable comes from, '
            'which is the whole difference between it and the Jinja error')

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


class BaseImageScopeTest(unittest.TestCase):
    """proxmox_base_image has to be defined in every play that reads it.

    The image is chosen in play 1, against localhost, which creates the
    instance from it; the release table is indexed in play 3, against
    the node. A play var does not cross that boundary, so the default
    cannot live in a play: it did, and a direct `ansible-playbook` run
    -- the invocation the playbook's own header documents -- booked an
    instance and then died in play 3 with "'proxmox_base_image' is
    undefined", which is the opaque error the table-membership assert
    was written to replace. CI never saw it because
    tools/proxmox-deploy.sh always passes the extra-var.

    So the default lives in vars/proxmox.yml, which both plays load, and
    what is held here is that every play that reads the variable can see
    a definition of it -- by its own vars or by a file it loads -- and
    that there is only one such definition to keep in step.
    """

    PLAYBOOK_DIR = os.path.dirname(PLAYBOOK)
    VARIABLE = 'proxmox_base_image'

    def play_text(self, play):
        """The play's own tasks, plus the task files it pulls in.

        One level deep: a variable read in a file included from an
        included file is read in this play just the same, but nothing
        here nests that far and a full walk would be a worse test than
        a plain one.
        """
        chunks = [yaml.safe_dump(play.get('tasks') or [])]
        for key in ('ansible.builtin.import_tasks',
                    'ansible.builtin.include_tasks'):
            for task in play.get('tasks') or []:
                included = task.get(key)
                if not isinstance(included, str):
                    continue
                path = os.path.join(self.PLAYBOOK_DIR, included)
                if os.path.exists(path):
                    with open(path) as f:
                        chunks.append(f.read())
        return '\n'.join(chunks)

    def definitions(self, play):
        """Where this play can see the variable defined."""
        where = []
        if self.VARIABLE in (play.get('vars') or {}):
            where.append('%s: play vars' % play['name'])
        for name in play.get('vars_files') or []:
            path = os.path.join(self.PLAYBOOK_DIR, name)
            with open(path) as f:
                if self.VARIABLE in (yaml.safe_load(f) or {}):
                    where.append(name)
        return where

    def test_every_play_that_reads_the_base_image_can_see_a_definition(self):
        read_by = [p for p in plays() if self.VARIABLE in self.play_text(p)]
        self.assertTrue(read_by, 'nothing reads %s' % self.VARIABLE)
        for play in read_by:
            with self.subTest(play=play['name']):
                self.assertTrue(
                    self.definitions(play),
                    '%r reads %s and defines it nowhere it can see, so a '
                    'run without the extra-var fails there' % (
                        play['name'], self.VARIABLE))

    def test_the_base_image_default_is_defined_once(self):
        """Two defaults are two things to forget, in different plays.

        A play var and a vars-file entry can disagree without any run
        failing: the play with its own copy creates the instance from
        one image while the play reading the table derives the suite,
        the keyring and the asserted PVE major from the other.
        """
        everywhere = [w for p in plays() for w in self.definitions(p)]
        self.assertEqual(
            sorted(set(everywhere)), ['vars/proxmox.yml'],
            '%s is defined in %s; it belongs in vars/proxmox.yml alone, '
            'which every play that reads it loads' % (
                self.VARIABLE, ', '.join(sorted(set(everywhere)))))

    # Everything vars/proxmox.yml derives by indexing the release table on
    # the base image. Resolving any of them for an image the table does not
    # name is the undefined-key error the assert exists to replace.
    DERIVED = re.compile(
        r'proxmox_(?:release|suite|pve_major|keyring_url|keyring_checksum)'
        r'\b(?!_)')

    def membership_asserts(self):
        """Both copies of the base-image assert, playbook and task file."""
        tasks = [t for p in plays() for t in (p.get('tasks') or [])]
        with open(os.path.join(TASKS, 'install.yml')) as f:
            tasks.extend(yaml.safe_load(f))
        found = [t['ansible.builtin.assert'] for t in tasks
                 if 'ansible.builtin.assert' in t
                 and 'proxmox_release_by_image' in str(
                     t['ansible.builtin.assert']['that'])]
        self.assertEqual(
            len(found), 2,
            'expected the base-image assert in the provisioning play and in '
            'install.yml; found %d' % len(found))
        return found

    def test_the_refusal_message_survives_the_image_it_describes(self):
        """A fail_msg that cannot be templated is not a message.

        assert finalizes every argument before it evaluates a condition, so
        an unsupported image resolves success_msg as well -- and a
        success_msg naming the derived suite or PVE major indexes the
        release table on exactly the image that is not in it. Without a
        default the task dies on "object of type 'dict' has no attribute
        'debian:11'", which is the error the fail_msg was written to
        replace, so the whole assert reports nothing it was meant to.

        Checked against ansible-core 2.19.11: undefended, `debian:11` gets
        the attribute error; defaulted, it gets the fail_msg naming the
        supported images, and a supported image still gets the full
        "debian:13 -> PVE 9 on trixie".
        """
        for block in self.membership_asserts():
            for key in ('fail_msg', 'success_msg'):
                message = block.get(key, '')
                for match in self.DERIVED.finditer(message):
                    expression = message[match.start():]
                    expression = expression.split('}}')[0]
                    with self.subTest(key=key, variable=match.group(0)):
                        self.assertIn(
                            '| default(', expression,
                            '%s templates %s, which is derived from the '
                            'release table, with no default -- so this '
                            'message cannot be produced for an image '
                            'outside the table' % (key, match.group(0)))

    def test_the_release_table_is_asserted_before_anything_is_booked(self):
        """What the action's documentation claims, held to.

        The action says an image outside the table is refused before
        anything is booked. install.yml's copy of the assert is play 3,
        after the network, the instance and a 600-second cloud-init
        wait, so the claim is only true if play 1 asserts it too --
        before the first sf_* module books anything on the fabric.
        """
        provisioning = plays()[0]
        asserted = None
        booked = None
        for position, task in enumerate(provisioning['tasks']):
            block = task.get('ansible.builtin.assert')
            if (block and asserted is None
                    and 'proxmox_release_by_image' in str(block['that'])):
                asserted = position
            if booked is None and any(
                    k.startswith('shakenfist.shakenfist.sf_') for k in task):
                booked = position
        self.assertIsNotNone(
            asserted,
            'the provisioning play does not check the base image is in the '
            'release table, so an unsupported image is refused only in the '
            'install play, after an instance has been booked and booted')
        self.assertIsNotNone(booked, 'the provisioning play books nothing')
        self.assertLess(
            asserted, booked,
            'the base image is checked against the release table after the '
            'first sf_* task, so a mistyped --base-image costs a network, '
            'an instance and a cloud-init wait to report')


if __name__ == '__main__':
    unittest.main()

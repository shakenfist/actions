#!/usr/bin/env python3

"""Tests for deploy profiles: tools/ci-apply-deploy-profile.py and its wiring.

A deploy profile is content from another repository that this one renders,
merges into the inventory every CI deploy is driven from, and turns into
credentials on disk and SQL run as root on the primary. The failure worth
pinning is the quiet one: a profile naming a node that is not there, or a
key nobody reads, rendering into a valid deploy that lacks what the caller
asked for. The rest of this file holds the guarantee every consumer at
@main relies on -- that without a profile, nothing about the deploy
changes.
"""

import json
import os
import shutil
import stat
import subprocess
import tempfile
import unittest

import jinja2  # noqa: F401 -- a hard dependency, as PyYAML is; see docs/ci.md
import yaml

from tests.helpers import REPO_ROOT, load_script


profiles = load_script('tools/ci-apply-deploy-profile.py', 'ci_apply_deploy_profile')
inventory_generator = load_script('tools/ci-make-inventory.py', 'ci_make_inventory_for_profiles')

SCRIPT = os.path.join(REPO_ROOT, 'tools', 'ci-apply-deploy-profile.py')
DEPLOY_COLLECTION = os.path.join(REPO_ROOT, 'tools', 'deploy-collection.sh')
ACTION = os.path.join(REPO_ROOT, 'build-smoke-cluster', 'action.yml')
WORKFLOW = os.path.join(REPO_ROOT, '.github', 'workflows', 'smoke-cluster.yml')

# The shape ansible/ci-include-common-localhost.yml writes for slim-tier.
SLIM_TIER_FACTS = {
    'nodes': [
        {'name': 'primary', 'egress_ip': '10.0.0.10', 'mesh_ip': '10.0.1.10',
         'is_hypervisor': True, 'is_network_node': True, 'is_database_node': True},
        {'name': 'sf1', 'egress_ip': '10.0.0.20', 'mesh_ip': '10.0.1.11',
         'is_hypervisor': True, 'is_network_node': False, 'is_database_node': True},
        {'name': 'sf2', 'egress_ip': '10.0.0.21', 'mesh_ip': '10.0.1.12',
         'is_hypervisor': True, 'is_network_node': False, 'is_database_node': False},
    ]
}

KERBSIDE_PROFILE = """\
# A profile shaped like shakenfist's kerbside-slim-tier profile: Kerbside on
# sf2, a hypervisor outside the database tier, scraping the primary's mesh API
# across hosts, with throwaway CI credentials committed in the file.
groups:
  kerbside:
    hosts: [sf2]
    vars:
      api_url: http://{{ nodes.primary.mesh_ip }}:13000
extra_vars:
  kerbside_url: http://{{ nodes.sf2.mesh_ip }}:13002
  kerbside_public_fqdn: '{{ nodes.sf2.mesh_ip }}'
  kerbside_sql_url: mysql://kerbside:ci-password@{{ nodes.primary.mesh_ip }}/kerbside
mariadb_sql: |
  CREATE DATABASE IF NOT EXISTS kerbside;
redeploy_check:
  units: ['sf-*.service', 'kerbside-*.service']
test_env:
  SF_CI_EXPECT_VDI_CONSOLE_PROXY: '1'
  SF_CI_QUOTED: "it's spaced"
collections:
  - name: shakenfist.kerbside
    version: '>=0.8.0,<0.9.0'
  - name: '{{ workspace }}/kerbside/ansible'
    type: dir
"""

OUTPUT_FILES = (profiles.EXTRA_VARS_FILE, profiles.SQL_FILE, profiles.TEST_ENV_FILE,
                profiles.REDEPLOY_UNITS_FILE, profiles.REQUIREMENTS_FILE)


class ProfileTestCase(unittest.TestCase):
    """Each test gets a directory holding a real generated inventory."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        nodes = [inventory_generator.build_node(spec, 'debian', '/tmp/ci_id_key')
                 for spec in SLIM_TIER_FACTS['nodes']]
        self.inventory = os.path.join(self.tmp, 'ci-inventory.yaml')
        with open(self.inventory, 'w') as f:
            f.write(inventory_generator.render_inventory(nodes))
        with open(self.inventory) as f:
            self.original_inventory = f.read()

    def write_profile(self, text):
        path = os.path.join(self.tmp, 'profile.yml.j2')
        with open(path, 'w') as f:
            f.write(text)
        return path

    def apply(self, text, workspace='/srv/ws'):
        return profiles.apply(self.write_profile(text), SLIM_TIER_FACTS, self.inventory, workspace=workspace)

    def output(self, name):
        with open(os.path.join(self.tmp, name)) as f:
            return f.read()

    def assertNothingWritten(self):
        with open(self.inventory) as f:
            self.assertEqual(f.read(), self.original_inventory)
        for name in OUTPUT_FILES:
            self.assertFalse(os.path.exists(os.path.join(self.tmp, name)), '%s was written' % name)

    def assertRefused(self, text, fragment):
        with self.assertRaises(profiles.ProfileError) as cm:
            self.apply(text)
        self.assertIn(fragment, str(cm.exception))
        self.assertNothingWritten()
        return cm.exception


class RenderTest(ProfileTestCase):
    def test_profile_renders_against_the_facts(self):
        profile = self.apply(KERBSIDE_PROFILE)
        self.assertEqual(profile['groups']['kerbside']['vars']['api_url'], 'http://10.0.1.10:13000')
        self.assertEqual(profile['extra_vars']['kerbside_url'], 'http://10.0.1.12:13002')
        self.assertEqual(profile['extra_vars']['kerbside_public_fqdn'], '10.0.1.12')

    def test_workspace_is_available_to_the_template(self):
        profile = self.apply('extra_vars:\n  wheel: "{{ workspace }}/kerbside/dist"\n')
        self.assertEqual(profile['extra_vars']['wheel'], '/srv/ws/kerbside/dist')

    def test_a_null_mesh_ip_falls_back_to_the_egress_ip(self):
        # The single-node topologies may leave mesh_ip null; the inventory
        # generator fills it in from the egress address, and so must this.
        context = profiles.facts_context({'nodes': [
            {'name': 'primary', 'egress_ip': '10.0.0.5', 'mesh_ip': None, 'is_hypervisor': True,
             'is_network_node': True, 'is_database_node': True}]})
        self.assertEqual(context['nodes']['primary']['mesh_ip'], '10.0.0.5')

    def test_the_documented_fields_are_the_fields_the_facts_carry(self):
        # The docstring is the reference a profile is written against.
        node = profiles.facts_context(SLIM_TIER_FACTS)['nodes']['sf2']
        for field in node:
            self.assertIn('  %s ' % field, profiles.__doc__, '%s is not documented' % field)


class StrictUndefinedTest(ProfileTestCase):
    def test_an_unknown_node_fails(self):
        self.assertRefused('extra_vars:\n  x: "{{ nodes.sf9.mesh_ip }}"\n', 'sf9')

    def test_an_unknown_field_fails(self):
        self.assertRefused('extra_vars:\n  x: "{{ nodes.sf2.mesh_address }}"\n', 'mesh_address')

    def test_an_unknown_top_level_name_fails(self):
        self.assertRefused('extra_vars:\n  x: "{{ primary_mesh_ip }}"\n', 'primary_mesh_ip')

    def test_workspace_is_undefined_when_unknown(self):
        with self.assertRaises(profiles.ProfileError):
            self.apply('extra_vars:\n  x: "{{ workspace }}"\n', workspace=None)
        self.assertNothingWritten()

    def test_a_template_syntax_error_fails(self):
        self.assertRefused('extra_vars:\n  x: "{{ nodes.sf2.mesh_ip "\n', 'syntax error')


class MergeTest(ProfileTestCase):
    def test_groups_are_added_and_existing_groups_are_untouched(self):
        self.apply(KERBSIDE_PROFILE)
        original = yaml.safe_load(self.original_inventory)['all']['children']
        merged = yaml.safe_load(self.output('ci-inventory.yaml'))['all']['children']

        self.assertEqual(list(merged)[:len(original)], list(original))
        for name, body in original.items():
            self.assertEqual(merged[name], body, '%s changed' % name)
        self.assertEqual(merged['kerbside'], {
            'hosts': {'sf2': None},
            'vars': {'api_url': 'http://10.0.1.10:13000'},
        })

    def test_a_group_without_vars_carries_no_vars(self):
        self.apply('groups:\n  extra:\n    hosts: [primary, sf1]\n')
        merged = yaml.safe_load(self.output('ci-inventory.yaml'))['all']['children']
        self.assertEqual(merged['extra'], {'hosts': {'primary': None, 'sf1': None}})

    def test_outputs_are_written_private(self):
        self.apply(KERBSIDE_PROFILE)
        for name in OUTPUT_FILES + ('ci-inventory.yaml',):
            with self.subTest(name=name):
                mode = stat.S_IMODE(os.stat(os.path.join(self.tmp, name)).st_mode)
                self.assertEqual(mode, 0o600)

    def test_an_existing_output_file_is_made_private(self):
        path = os.path.join(self.tmp, profiles.EXTRA_VARS_FILE)
        with open(path, 'w') as f:
            f.write('stale')
        os.chmod(path, 0o644)
        self.apply(KERBSIDE_PROFILE)
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)

    def test_output_contents(self):
        self.apply(KERBSIDE_PROFILE)
        extra_vars = json.loads(self.output(profiles.EXTRA_VARS_FILE))
        self.assertEqual(extra_vars['kerbside_sql_url'], 'mysql://kerbside:ci-password@10.0.1.10/kerbside')
        self.assertEqual(self.output(profiles.SQL_FILE), 'CREATE DATABASE IF NOT EXISTS kerbside;\n')
        self.assertEqual(self.output(profiles.REDEPLOY_UNITS_FILE), 'sf-*.service\nkerbside-*.service\n')

    def test_the_normalised_profile_is_returned_rather_than_dumped(self):
        # apply() hands the normalised profile back to its caller. The dump of
        # it that used to be written beside the inventory had no reader (#211),
        # so the return value is the only place it now appears.
        rendered = self.apply(KERBSIDE_PROFILE)
        self.assertEqual(sorted(rendered), sorted(profiles.TOP_LEVEL_KEYS))
        self.assertEqual(rendered['redeploy_check'], {'units': ['sf-*.service', 'kerbside-*.service']})
        self.assertEqual(rendered['test_env']['SF_CI_EXPECT_VDI_CONSOLE_PROXY'], '1')
        self.assertFalse(os.path.exists(os.path.join(self.tmp, 'ci-deploy-profile.json')),
                         'a profile dump was written; nothing reads one, and it carries credentials')

    def test_a_value_that_is_not_plain_data_is_refused_wherever_it_sits(self):
        # The guard serialises the whole profile, not just the extra vars that
        # are written out, so a value validate() does not type -- an unquoted
        # YAML date -- is refused from a group var as well. mariadb_sql,
        # test_env, redeploy_check and collections are typed to strings
        # earlier and refused with their own messages; extra vars and group
        # vars are the two the serialisation is the only guard for. Dropping
        # the profile dump (#211) must not narrow that to extra vars alone.
        for where, body in (
                ('extra vars', 'extra_vars:\n  released: 2026-01-01\n'),
                ('group vars', 'groups:\n  kerbside:\n    hosts: [sf2]\n'
                               '    vars:\n      released: 2026-01-01\n')):
            with self.subTest(where=where):
                with self.assertRaises(profiles.ProfileError) as caught:
                    self.apply(body)
                self.assertIn('not plain data', str(caught.exception))
                self.assertNothingWritten()

    def test_the_requirements_file_lists_the_collections_with_explicit_types(self):
        self.apply(KERBSIDE_PROFILE)
        self.assertTrue(self.output(profiles.REQUIREMENTS_FILE).startswith('---\n'))
        self.assertEqual(yaml.safe_load(self.output(profiles.REQUIREMENTS_FILE)), {'collections': [
            {'name': 'shakenfist.kerbside', 'type': 'galaxy', 'version': '>=0.8.0,<0.9.0'},
            {'name': '/srv/ws/kerbside/ansible', 'type': 'dir'},
        ]})

    def test_the_test_env_file_sources_back_to_the_same_values(self):
        self.apply(KERBSIDE_PROFILE)
        result = subprocess.run(
            ['bash', '-c', '. "$1"; printf "%s\\n%s\\n" "$SF_CI_EXPECT_VDI_CONSOLE_PROXY" "$SF_CI_QUOTED"', '-',
             os.path.join(self.tmp, profiles.TEST_ENV_FILE)],
            check=True, stdout=subprocess.PIPE, text=True)
        self.assertEqual(result.stdout, "1\nit's spaced\n")


class CollectionsTest(ProfileTestCase):
    def collections(self, entries):
        return self.apply(yaml.safe_dump({'collections': entries}))['collections']

    def test_every_type_is_accepted(self):
        entries = [
            {'name': 'shakenfist.kerbside', 'type': 'galaxy', 'version': '0.8.0'},
            {'name': 'git+https://github.com/shakenfist/kerbside.git#/ansible,develop', 'type': 'git'},
            {'name': 'https://github.com/shakenfist/kerbside.git', 'type': 'git', 'version': '0123abcd'},
            {'name': '/srv/ws/kerbside/ansible', 'type': 'dir'},
            {'name': '/srv/ws/dist/shakenfist-kerbside-0.8.0.tar.gz', 'type': 'file'},
        ]
        self.assertEqual(self.collections(entries), entries)

    def test_the_type_defaults_to_galaxy_and_the_version_is_optional(self):
        self.assertEqual(self.collections([{'name': 'shakenfist.kerbside'}]),
                         [{'name': 'shakenfist.kerbside', 'type': 'galaxy'}])

    def test_a_null_collections_key_is_no_collections(self):
        self.assertEqual(self.apply('collections:\n')['collections'], [])
        self.assertFalse(os.path.exists(os.path.join(self.tmp, profiles.REQUIREMENTS_FILE)))

    def test_a_stale_requirements_file_is_removed(self):
        self.apply(KERBSIDE_PROFILE)
        self.apply('extra_vars:\n  a: b\n')
        self.assertFalse(os.path.exists(os.path.join(self.tmp, profiles.REQUIREMENTS_FILE)))

    def test_an_unknown_field_is_refused(self):
        self.assertRefused('collections:\n  - name: shakenfist.kerbside\n    source: https://galaxy.example\n',
                           'collections entry 1 has unknown key(s) source')

    def test_an_unknown_type_is_refused(self):
        for kind in ('url', 'subdirs', 'Galaxy', ''):
            with self.subTest(type=kind):
                self.assertRefused(yaml.safe_dump({'collections': [{'name': 'shakenfist.kerbside', 'type': kind}]}),
                                   'collections entry 1 has unknown type')

    def test_a_missing_name_is_refused(self):
        for entry in ({'type': 'galaxy', 'version': '0.8.0'}, {'name': ''}, {'name': None}, {'name': 7}):
            with self.subTest(entry=entry):
                self.assertRefused(yaml.safe_dump({'collections': [{'name': 'a.b'}, entry]}),
                                   'collections entry 2 needs a name')

    def test_a_relative_dir_path_is_refused(self):
        for name in ('kerbside/ansible', './kerbside/ansible', '~/kerbside/ansible'):
            with self.subTest(name=name):
                error = self.assertRefused(yaml.safe_dump({'collections': [{'name': name, 'type': 'dir'}]}),
                                           'must be absolute')
                self.assertIn('resolves a relative path against the directory it runs in', str(error))
                self.assertIn('{{ workspace }}', str(error))

    def test_a_relative_file_path_is_refused(self):
        self.assertRefused(yaml.safe_dump({'collections': [{'name': 'dist/kerbside.tar.gz', 'type': 'file'}]}),
                           'collections entry 1 is a file source with the relative path dist/kerbside.tar.gz')

    def test_a_path_is_checked_after_rendering(self):
        self.assertRefused("collections:\n  - name: '{{ nodes.primary.name }}/ansible'\n    type: dir\n",
                           'relative path primary/ansible')

    def test_a_non_string_version_is_refused(self):
        self.assertRefused('collections:\n  - name: shakenfist.kerbside\n    version: 0.8\n', 'quote it')

    def test_collections_that_are_not_a_list_are_refused(self):
        self.assertRefused('collections:\n  name: shakenfist.kerbside\n', 'collections must be a list')

    def test_an_entry_that_is_not_a_mapping_is_refused(self):
        self.assertRefused('collections:\n  - shakenfist.kerbside\n', 'collections entry 1 must be a mapping')

    def test_the_summary_leaves_out_a_git_credential(self):
        profile = self.apply(yaml.safe_dump({'collections': [
            {'name': 'git+https://bot:s3cret@github.com/shakenfist/kerbside.git#/ansible', 'type': 'git',
             'version': 'develop'},
            {'name': 'shakenfist.kerbside'}]}))
        line = profiles.summary(profile)[-1]
        self.assertEqual(line, 'collections: git+https://github.com/shakenfist/kerbside.git#/ansible (git develop), '
                               'shakenfist.kerbside (galaxy)')


class RefusalTest(ProfileTestCase):
    def test_an_unknown_top_level_key_is_refused(self):
        self.assertRefused('extra_var:\n  x: 1\n', 'extra_var')

    def test_an_unknown_group_key_is_refused(self):
        self.assertRefused('groups:\n  kerbside:\n    hosts: [sf2]\n    children: {}\n', 'children')

    def test_an_unknown_redeploy_check_key_is_refused(self):
        self.assertRefused('redeploy_check:\n  units: [sf-*.service]\n  hosts: [sf2]\n', 'hosts')

    def test_an_unknown_host_is_refused(self):
        self.assertRefused('groups:\n  kerbside:\n    hosts: [sf3]\n', 'sf3')

    def test_an_unknown_host_beside_a_known_one_is_refused(self):
        self.assertRefused('groups:\n  kerbside:\n    hosts: [sf2, sf-2]\n', 'sf-2')

    def test_an_existing_group_is_refused(self):
        for name in ('hypervisors', 'allsf', 'all'):
            with self.subTest(group=name):
                self.assertRefused('groups:\n  %s:\n    hosts: [sf2]\n' % name, 'already exists')

    def test_a_group_with_no_hosts_is_refused(self):
        self.assertRefused('groups:\n  kerbside:\n    vars: {a: b}\n', 'non-empty list of hosts')

    def test_a_non_string_test_env_value_is_refused(self):
        self.assertRefused('test_env:\n  SF_CI_X: 1\n', 'quote it')

    def test_a_test_env_name_that_is_not_an_identifier_is_refused(self):
        self.assertRefused('test_env:\n  "X; rm -rf /": "1"\n', 'not a shell identifier')

    def test_a_unit_glob_with_shell_syntax_is_refused(self):
        self.assertRefused("redeploy_check:\n  units: ['sf-*.service; reboot']\n", 'not a plain unit glob')

    def test_a_profile_that_is_not_a_mapping_is_refused(self):
        self.assertRefused('- groups\n', 'must be a mapping')

    def test_invalid_yaml_does_not_quote_the_offending_line(self):
        error = self.assertRefused('extra_vars:\n  password: hunter2: oops\n', 'line 2')
        self.assertNotIn('hunter2', str(error))


class EmptyProfileTest(ProfileTestCase):
    def test_an_empty_profile_applies_nothing(self):
        for text in ('', '\n', '{# nothing to add #}\n# nor here\n'):
            with self.subTest(text=text):
                profile = self.apply(text)
                self.assertEqual(profile, {'groups': {}, 'extra_vars': {}, 'mariadb_sql': '',
                                           'redeploy_check': None, 'test_env': {}, 'collections': []})
                with open(self.inventory) as f:
                    self.assertEqual(f.read(), self.original_inventory)
                self.assertEqual(json.loads(self.output(profiles.EXTRA_VARS_FILE)), {})
                self.assertEqual(self.output(profiles.SQL_FILE), '')
                self.assertEqual(self.output(profiles.TEST_ENV_FILE), '')
                self.assertFalse(os.path.exists(os.path.join(self.tmp, profiles.REDEPLOY_UNITS_FILE)))
                self.assertFalse(os.path.exists(os.path.join(self.tmp, profiles.REQUIREMENTS_FILE)))

    def test_a_stale_redeploy_units_file_is_removed(self):
        self.apply(KERBSIDE_PROFILE)
        self.apply('')
        self.assertFalse(os.path.exists(os.path.join(self.tmp, profiles.REDEPLOY_UNITS_FILE)))


class CommandLineTest(ProfileTestCase):
    def run_script(self, profile_argument):
        facts = os.path.join(self.tmp, 'facts.json')
        with open(facts, 'w') as f:
            json.dump(SLIM_TIER_FACTS, f)
        return subprocess.run(
            ['python3', SCRIPT, '--profile', profile_argument, '--facts-file', facts,
             '--inventory', self.inventory, '--workspace', self.tmp],
            check=False, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

    def test_a_relative_profile_is_applied_and_values_are_not_logged(self):
        self.write_profile(KERBSIDE_PROFILE)
        result = self.run_script('profile.yml.j2')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('group kerbside: hosts sf2; vars api_url', result.stderr)
        self.assertIn('kerbside_sql_url', result.stderr)
        self.assertNotIn('ci-password', result.stdout + result.stderr)
        self.assertNotIn('CREATE DATABASE', result.stdout + result.stderr)
        self.assertIn('collections: shakenfist.kerbside (galaxy >=0.8.0,<0.9.0), %s/kerbside/ansible (dir)'
                      % self.tmp, result.stderr)

    def test_an_absolute_profile_path_is_refused(self):
        result = self.run_script(self.write_profile(KERBSIDE_PROFILE))
        self.assertEqual(result.returncode, 1)
        self.assertIn('::error title=Deploy profile rejected::', result.stdout)
        self.assertNothingWritten()

    def test_a_rejected_profile_fails_with_an_annotation(self):
        self.write_profile('groups:\n  kerbside:\n    hosts: [sf3]\n')
        result = self.run_script('profile.yml.j2')
        self.assertEqual(result.returncode, 1)
        self.assertIn('::error title=Deploy profile rejected::', result.stdout)
        self.assertIn('sf3', result.stdout)


class DeployCollectionCommandTest(unittest.TestCase):
    """Run deploy-collection.sh with every external command stubbed out.

    The ansible-galaxy and ansible-playbook stubs record their argv, in
    order, so these tests compare the commands the deploy would really run.
    The script hardcodes its venv path under /tmp, which a test must not
    touch, so a copy is run with that one path redirected.
    """

    POSITIONAL = ['/srv/github/ci-inventory.yaml', 'pw', 'seed', 'key', 'http://10.0.1.10:3100', '10.0.1.10']
    EXTRA_VARS = '/srv/github/ci-deploy-profile-extra-vars.json'
    REQUIREMENTS = '/srv/github/ci-deploy-profile-requirements.yml'
    TARBALL_INSTALL = ['ansible-galaxy', 'collection', 'install', 'dist-collection/*.tar.gz', '--force']

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        os.makedirs(os.path.join(self.tmp, 'workspace', 'shakenfist'))
        stubs = os.path.join(self.tmp, 'stubs')
        os.makedirs(stubs)

        with open(DEPLOY_COLLECTION) as f:
            script = f.read()
        self.assertIn('/tmp/collection-venv', script)
        self.script = os.path.join(self.tmp, 'deploy-collection.sh')
        with open(self.script, 'w') as f:
            f.write(script.replace('/tmp/collection-venv', os.path.join(self.tmp, 'venv')))
        # The script installs through its sibling ansible-galaxy-retry.sh,
        # which runs the ansible-galaxy stub below on PATH, so the recorded
        # argv is ansible-galaxy's own whether or not it went through it.
        shutil.copy(os.path.join(os.path.dirname(DEPLOY_COLLECTION), 'ansible-galaxy-retry.sh'), self.tmp)

        # python3 is a stub here, so the recording stubs are plain bash: each
        # call is its name and argv, NUL separated, ended by a record separator.
        self.record = os.path.join(self.tmp, 'calls')
        self.stub(stubs, 'python3', 'if [ "$1" = "-mvenv" ]; then mkdir -p "$2/bin"; touch "$2/bin/activate"; fi')
        self.stub(stubs, 'pip', 'true')
        for name in ('ansible-galaxy', 'ansible-playbook'):
            self.stub(stubs, name, '{ printf "%%s\\0" %s "$@"; printf "\\036"; } >> %s' % (name, self.record))

        self.environment = dict(os.environ)
        self.environment['PATH'] = '%s:%s' % (stubs, os.environ['PATH'])
        self.environment['GITHUB_WORKSPACE'] = os.path.join(self.tmp, 'workspace')

    def stub(self, directory, name, body):
        path = os.path.join(directory, name)
        with open(path, 'w') as f:
            f.write('#!/bin/bash\n%s\n' % body)
        os.chmod(path, 0o755)

    def run_calls(self, *extra, script=None, cwd=None):
        """Run the deploy and return every recorded command, in order."""
        if os.path.exists(self.record):
            os.unlink(self.record)
        subprocess.run(['bash', script or self.script] + self.POSITIONAL + list(extra), check=True,
                       env=self.environment, cwd=cwd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        with open(self.record) as f:
            return [call.split('\0')[:-1] for call in f.read().split('\036')[:-1]]

    def run_deploy(self, *extra):
        """Run the deploy and return the ansible-playbook argv."""
        calls = self.run_calls(*extra)
        self.assertEqual(calls[-1][0], 'ansible-playbook')
        return calls[-1][1:]

    def test_without_a_profile_the_command_has_one_extra_vars_string(self):
        argv = self.run_deploy()
        self.assertEqual(argv[:4], ['-i', '/srv/github/ci-inventory.yaml', 'examples/_shared/site.yml',
                                    '--extra-vars'])
        self.assertEqual(len(argv), 5)
        self.assertIn('mariadb_host=10.0.1.10', argv[4].split())
        self.assertIn('extra_config=[]', argv[4].split())

    def test_without_a_profile_only_shakenfist_is_installed(self):
        calls = self.run_calls()
        self.assertEqual([call[0] for call in calls], ['ansible-galaxy', 'ansible-playbook'])
        self.assertEqual(calls[0], self.TARBALL_INSTALL)

    def test_a_relative_path_still_finds_the_retry_wrapper(self):
        # The script cds into the workspace before it installs, so the
        # wrapper must be located from where the script was, not from "$0"
        # read against the new working directory.
        calls = self.run_calls(script='deploy-collection.sh', cwd=self.tmp)
        self.assertEqual(calls[0], self.TARBALL_INSTALL)

    def test_an_empty_seventh_argument_changes_nothing(self):
        self.assertEqual(self.run_calls(''), self.run_calls())

    def test_a_profile_appends_its_file_after_the_unchanged_command(self):
        without = self.run_deploy()
        argv = self.run_deploy(self.EXTRA_VARS)
        self.assertEqual(argv[:len(without)], without)
        self.assertEqual(argv[len(without):], ['--extra-vars', '@' + self.EXTRA_VARS])

    def test_a_profile_without_collections_installs_nothing_more(self):
        calls = self.run_calls(self.EXTRA_VARS)
        self.assertEqual([call[0] for call in calls], ['ansible-galaxy', 'ansible-playbook'])
        self.assertEqual(calls[0], self.TARBALL_INSTALL)

    def test_an_empty_eighth_argument_changes_nothing(self):
        self.assertEqual(self.run_calls(self.EXTRA_VARS, ''), self.run_calls(self.EXTRA_VARS))

    def test_collections_are_installed_after_shakenfist_and_before_the_unchanged_deploy(self):
        without = self.run_calls(self.EXTRA_VARS)
        calls = self.run_calls(self.EXTRA_VARS, self.REQUIREMENTS)
        self.assertEqual(calls, [
            self.TARBALL_INSTALL,
            ['ansible-galaxy', 'collection', 'install', '-r', self.REQUIREMENTS, '--force'],
            without[-1],
        ])


class WiringTest(unittest.TestCase):
    """The action and the workflow plumb the input the way the script expects."""

    @classmethod
    def setUpClass(cls):
        with open(ACTION) as f:
            cls.action = yaml.safe_load(f)
        cls.steps = {step['name']: step for step in cls.action['runs']['steps']}
        cls.names = [step['name'] for step in cls.action['runs']['steps']]
        with open(WORKFLOW) as f:
            cls.workflow = yaml.safe_load(f)

    def test_the_input_defaults_to_empty(self):
        self.assertEqual(self.action['inputs']['deploy_profile']['default'], '')
        self.assertEqual(self.workflow[True]['workflow_call']['inputs']['deploy_profile']['default'], '')

    def test_the_workflow_passes_the_input_to_the_action(self):
        steps = self.workflow['jobs']['smoke_cluster']['steps']
        build = [s for s in steps if s.get('uses', '').startswith('shakenfist/actions/build-smoke-cluster@')][0]
        self.assertEqual(build['with']['deploy_profile'], '${{ inputs.deploy_profile }}')

    def test_the_profile_is_applied_between_inventory_and_deploy(self):
        apply_index = self.names.index('Apply the deploy profile')
        self.assertLess(self.names.index('Install BYO MariaDB on primary'), apply_index)
        self.assertLess(self.names.index('Generate the deploy inventory'), apply_index)
        self.assertLess(apply_index, self.names.index('Deploy Shaken Fist via the collection'))

    def test_the_profile_step_only_runs_with_a_profile(self):
        step = self.steps['Apply the deploy profile']
        self.assertEqual(step['if'], "inputs.deploy_profile != ''")
        self.assertEqual(step['env']['DEPLOY_PROFILE'], '${{ inputs.deploy_profile }}')
        self.assertNotIn('${{', step['run'])
        self.assertNotIn('set -x', step['run'])
        # The SQL travels on stdin.
        self.assertIn("'sudo mariadb' < /srv/github/%s" % profiles.SQL_FILE, step['run'])

    def test_the_deploy_passes_the_extra_vars_file_only_with_a_profile(self):
        # The step runs tools/ci-deploy-cluster.sh. Its deploy-collection.sh
        # arguments, with and without a profile, are run with stubs in
        # tests/test_ci_redeploy_check.py.
        step = self.steps['Deploy Shaken Fist via the collection']
        self.assertEqual(step['env']['DEPLOY_PROFILE'], '${{ inputs.deploy_profile }}')
        self.assertIn('tools/ci-deploy-cluster.sh', step['run'])
        with open(os.path.join(REPO_ROOT, 'tools', 'ci-deploy-cluster.sh')) as f:
            wrapper = f.read()
        self.assertIn('EXTRA_VARS_FILE="${STATE_DIR}/%s"' % profiles.EXTRA_VARS_FILE, wrapper)
        self.assertNotIn('set -x', step['run'] + wrapper)


if __name__ == '__main__':
    unittest.main()

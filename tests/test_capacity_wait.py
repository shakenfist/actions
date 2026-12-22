#!/usr/bin/env python3

"""Tests that the playbooks which wait for capacity count it correctly.

Each playbook gives its run one budget, capacity_wait_budget, and every
sf_instance create is handed what is left of it as capacity_wait. What
each create spent comes back as capacity_waited.seconds and is added to
the sf_capacity_waited fact by the task straight after it. The pattern
is copied by hand once per create, and its two easy mistakes are both
silent. A create without capacity_wait just does not wait. A count task
copied from its neighbour and still reading the neighbour's register
adds nothing, because of its default(0), so the run quietly waits past
its budget. Neither shows until the cluster is short of room, and
nothing can exercise these playbooks before merge (see .github/workflows/ci.yml),
so a structural check is the only net there is -- as it is for the
cloud-init gate in test_ansible_readiness.py.
"""

import os
import re
import unittest

import jinja2
import yaml

from tests.helpers import REPO_ROOT


ANSIBLE_DIR = os.path.join(REPO_ROOT, 'ansible')
DOCS = os.path.join(REPO_ROOT, 'docs', 'ansible.md')
MODULE = 'shakenfist.shakenfist.sf_instance'
INCLUDE = 'kerbside-create-instance.yml'
NODE_INCLUDE = 'tasks/create-topology-node.yml'
PROBE = 'tools/probe-await-placement.py'

# The playbooks that set a budget, and the task files that create on
# their behalf. UNBUDGETED below names the rest.
BUDGETED = (
    'ci-topology-localhost.yml',
    'ci-topology-slim-tier.yml',
    'ci-topology-slim-primary.yml',
    'kerbside-single-node.yml',
    'kerbside-multi-node.yml',
    'kerbside-multi-node-2.yml',
    'proxmox-single-node.yml',
)
CREATING = (
    'ci-topology-localhost.yml',
    'proxmox-single-node.yml',
    INCLUDE,
    NODE_INCLUDE,
)
# Playbooks which create an instance and deliberately do not wait, with
# the reason docs/ansible.md gives for each. Named here, as the creating
# set is named in test_ansible_readiness.py, so that a playbook which
# starts creating is a deliberate edit rather than one that silently
# does not wait: proxmox-single-node.yml was outside this net for its
# whole life, and the weekly substrate lane paid for that on 2026-12-20
# (#326).
UNBUDGETED = (
    # Run by no workflow, so a change to them would go untested.
    'ci-topology-localhost-released.yml',
    'ci-topology-localhost-upgrade.yml',
    'ci-topology-slim-primary-released.yml',
    # private-ci's ci-images builder, which holds its own capacity claim,
    # so adopting the wait here is that builder's change.
    'ci-dependencies.yml',
    'ci-image-desktop.yml',
    'ci-image.yml',
    'ci-instar-testdata.yml',
)
# Budgeted playbooks which create only through one of those task files.
CREATES_THROUGH = {
    'ci-topology-slim-primary.yml': NODE_INCLUDE,
    'ci-topology-slim-tier.yml': NODE_INCLUDE,
    'kerbside-single-node.yml': INCLUDE,
    'kerbside-multi-node.yml': INCLUDE,
    'kerbside-multi-node-2.yml': INCLUDE,
}


def load(name):
    with open(os.path.join(ANSIBLE_DIR, name)) as f:
        return yaml.safe_load(f)


def task_lists(container):
    """Yield every list of tasks inside a playbook or task file, in order.

    Order matters here, because the count must be the task straight after
    its create, so this yields whole lists rather than walking tasks.
    """
    if isinstance(container, list):
        if all(isinstance(t, dict) for t in container):
            yield container
        for item in container:
            yield from task_lists(item)
    elif isinstance(container, dict):
        for key in ('tasks', 'pre_tasks', 'post_tasks', 'handlers',
                    'block', 'rescue', 'always'):
            if key in container:
                yield from task_lists(container[key])


def creates(name):
    """(task, the task after it or None) for each present sf_instance."""
    found = []
    for tasks in task_lists(load(name)):
        for index, task in enumerate(tasks):
            args = task.get(MODULE)
            if not isinstance(args, dict):
                continue
            if args.get('state', 'present') != 'present':
                continue
            following = tasks[index + 1] if index + 1 < len(tasks) else None
            found.append((task, following))
    return found


def builtin(task, module):
    """A task's arguments to an ansible.builtin module, under its short or its full name."""
    return task.get(module) or task.get('ansible.builtin.' + module)


BUDGET_TABLE_HEADER = '| Playbook | `capacity_wait_budget` |'


def budgets_from_docs(text):
    """The playbook -> budget table under "Waiting for capacity".

    Anchored on that table's own header row rather than on the whole
    section, because the section holds other tables now: one naming the
    workflows which reach the localhost topology by default, and one
    costing each candidate budget against the build step's timeout. A row
    added to either which happened to have this table's shape -- a
    backticked file name and a bare number -- would otherwise be absorbed
    into the budget map, and the failure would arrive as
    test_each_budget_matches_the_documented_table complaining about a
    playbook that has no budget.
    """
    section = text.split('## Waiting for capacity', 1)[1].split('\n## ', 1)[0]
    table = section.split(BUDGET_TABLE_HEADER, 1)[1].split('\n\n', 1)[0]
    return {m.group(1): int(m.group(2))
            for m in re.finditer(r'^\| `([\w.-]+\.yml)` \| (\d+) \|$', table, re.MULTILINE)}


def documented_budgets():
    """budgets_from_docs() against the checked-in docs."""
    with open(DOCS) as f:
        return budgets_from_docs(f.read())


class CapacityWaitTest(unittest.TestCase):

    def test_every_create_is_given_what_is_left_of_the_budget(self):
        for name in CREATING:
            found = creates(name)
            self.assertTrue(found, '%s has no sf_instance create; the list here is stale' % name)
            for task, _ in found:
                with self.subTest(playbook=name, task=task.get('name')):
                    self.assertIn('capacity_wait', task[MODULE])
                    self.assertIn('capacity_wait_budget', str(task[MODULE]['capacity_wait']))
                    self.assertIn('sf_capacity_waited', str(task[MODULE]['capacity_wait']))
                    self.assertIn('register', task)

    def test_every_create_is_counted_by_the_task_after_it(self):
        for name in CREATING:
            for task, following in creates(name):
                with self.subTest(playbook=name, task=task.get('name')):
                    self.assertIsNotNone(following, 'nothing counts what this create waited')
                    facts = following.get('set_fact') or following.get('ansible.builtin.set_fact')
                    self.assertIsInstance(facts, dict, 'the task after the create is not a set_fact')
                    self.assertIn('sf_capacity_waited', facts)
                    counted = re.findall(r'(\w+)\.capacity_waited\.seconds', str(facts['sf_capacity_waited']))
                    self.assertEqual([task['register']], counted,
                                     'the count reads %s, not this create\'s register' % counted)

    def test_every_topology_node_create_awaits_placement(self):
        """Each create passes await_placement when the collection has it, and omits it otherwise.

        An unawaited create cannot replay a preflight capacity abort, so a slim build refused at
        preflight fails at the SSH banner wait instead (#207). But the collection is built from the
        job's shakenfist checkout, and one without the option rejects it even when it is false, so
        a literal true would fail every slim build on such a branch. The include asks
        tools/probe-await-placement.py first and passes the option only on a definite yes.

        This renders both halves of the decision rather than reading them: what the probe's answer
        is turned into, and what the create does with it.
        """
        found = creates(NODE_INCLUDE)
        self.assertTrue(found, '%s has no sf_instance create; the list here is stale' % NODE_INCLUDE)

        tasks = load(NODE_INCLUDE)
        asks = [t for t in tasks if PROBE in str(builtin(t, 'command'))]
        self.assertEqual(1, len(asks), 'the include does not run %s, so it cannot tell whether passing '
                                       'await_placement is safe' % PROBE)
        answers = [builtin(t, 'set_fact') for t in tasks
                   if 'sf_instance_placement_answer' in (builtin(t, 'set_fact') or {})]
        self.assertEqual(1, len(answers), 'nothing records the probe\'s answer in one place')
        answered = str(answers[0]['sf_instance_placement_answer'])
        self.assertIn(asks[0]['register'], answered, 'the answer is not read from the probe task\'s output')

        records = [builtin(t, 'set_fact') for t in tasks
                   if 'sf_instance_has_await_placement' in (builtin(t, 'set_fact') or {})]
        self.assertEqual(1, len(records), 'nothing sets sf_instance_has_await_placement from the probe\'s answer')
        recorded = str(records[0]['sf_instance_has_await_placement'])
        self.assertIn('sf_instance_placement_answer', recorded,
                      'the boolean is not derived from the recorded answer, so the two can drift apart')

        # Rendered, not grepped. The old test asserted only that the
        # expression mentioned await_placement, which an inverted membership
        # test also does: 2b's mutation run inverted it and all seven tests
        # stayed green. What the detection *computes* is the whole point of
        # it, so both hops are rendered here for every answer the probe can
        # give -- and "unknown" must read as false, because a probe which
        # could not answer is not a collection without the option.
        environment = jinja2.Environment()
        for stdout, answer, expected in (('yes', 'yes', True), ('no', 'no', False),
                                         ('unknown', 'unknown', False), ('', 'unknown', False),
                                         ('  \n', 'unknown', False), ('YES\n', 'yes', True),
                                         ('yes-ish', 'yes-ish', False)):
            with self.subTest(stdout=stdout):
                rendered = environment.from_string(answered.strip()).render(
                    sf_instance_probe={'stdout': stdout}).strip()
                self.assertEqual(answer, rendered,
                                 'stdout of %r is recorded as the answer %r' % (stdout, rendered))
                decided = environment.from_string(recorded.strip()).render(
                    sf_instance_placement_answer=rendered).strip()
                self.assertEqual(str(expected), decided,
                                 'the detection reads a probe answer of %r as %s' % (rendered, decided))

        # Rendered with plain Jinja2 and stand-ins for Ansible's omit
        # sentinel and its bool filter, as below.
        environment = jinja2.Environment()
        environment.filters['bool'] = lambda v: str(v).lower() in ('true', 'yes', 'on', '1')
        omit = '__omit_place_holder__'
        for task, _ in found:
            with self.subTest(task=task.get('name')):
                self.assertLess(tasks.index(asks[0]), tasks.index(task), 'the create runs before the question')
                value = task[MODULE].get('await_placement')
                self.assertIsInstance(value, str,
                                      'await_placement must be passed when the collection has it, or an unawaited '
                                      'create cannot replay a preflight capacity abort (#207), and omitted when it '
                                      'has not, or every slim build against such a collection fails; a literal '
                                      'cannot do both')
                self.assertIn('sf_instance_has_await_placement', value)
                self.assertIn('omit', value)
                template = environment.from_string(value.strip())
                self.assertEqual('True', template.render(omit=omit, sf_instance_has_await_placement=True).strip())
                self.assertEqual(omit, template.render(omit=omit, sf_instance_has_await_placement=False).strip())

    def test_a_budget_shaped_row_in_another_table_is_not_a_budget(self):
        # The parser is anchored on the budget table's header because the
        # section holds three tables. Without the anchor this consumer row
        # would be read as canary.yml having a budget, and the failure
        # would point at the playbooks rather than at the docs.
        text = (
            '## Waiting for capacity\n'
            '\n'
            + BUDGET_TABLE_HEADER + '\n'
            '|---|---|\n'
            '| `ci-topology-localhost.yml` | 2400 |\n'
            '\n'
            '| Consumer | Budget |\n'
            '|---|---|\n'
            '| `canary.yml` | 2400 |\n'
            '\n'
            '## The next section\n')
        self.assertEqual({'ci-topology-localhost.yml': 2400},
                         budgets_from_docs(text))

    def test_each_budget_matches_the_documented_table(self):
        documented = documented_budgets()
        self.assertEqual(sorted(BUDGETED), sorted(documented))
        for name in BUDGETED:
            with self.subTest(playbook=name):
                budgets = [play['vars']['capacity_wait_budget'] for play in load(name)
                           if 'capacity_wait_budget' in (play.get('vars') or {})]
                self.assertEqual([documented[name]], budgets)

    def test_playbooks_create_through_their_counting_include(self):
        self.assertTrue(set(CREATES_THROUGH) <= set(BUDGETED))
        for name, include in CREATES_THROUGH.items():
            with self.subTest(playbook=name):
                self.assertFalse(creates(name), 'creates directly rather than through %s' % include)
                with open(os.path.join(ANSIBLE_DIR, name)) as f:
                    self.assertIn(include, f.read())

    def test_no_other_playbook_passes_the_option(self):
        passing = set()
        for root, _, names in os.walk(ANSIBLE_DIR):
            for n in names:
                if n.endswith(('.yml', '.yaml')):
                    with open(os.path.join(root, n)) as f:
                        if re.search(r'^\s*capacity_wait:', f.read(), re.MULTILINE):
                            passing.add(os.path.relpath(os.path.join(root, n), ANSIBLE_DIR))
        self.assertEqual(set(CREATING), passing)

    def test_every_creating_playbook_either_waits_or_is_named_as_not_waiting(self):
        found = set()
        for root, _, names in os.walk(ANSIBLE_DIR):
            for n in names:
                if n.endswith(('.yml', '.yaml')):
                    rel = os.path.relpath(os.path.join(root, n), ANSIBLE_DIR)
                    if creates(rel):
                        found.add(rel)
        self.assertEqual(
            set(CREATING) | set(UNBUDGETED), found,
            'a playbook creates an instance and is in neither list, so nothing says whether it '
            'should wait for capacity. Give it a budget and add it to BUDGETED and CREATING, or '
            'add it to UNBUDGETED with the reason it is left alone.')

    def test_the_include_omits_the_option_without_a_positive_budget(self):
        # Rendered with plain Jinja2 and a stand-in for Ansible's omit
        # sentinel: int and max are Jinja2 builtins, so the expression
        # means the same thing here as it does under Ansible.
        (task, _), = creates(INCLUDE)
        template = jinja2.Environment().from_string(str(task[MODULE]['capacity_wait']).strip())
        omit = '__omit_place_holder__'
        cases = (
            ({}, omit),
            ({'capacity_wait_budget': 0}, omit),
            ({'capacity_wait_budget': '0'}, omit),
            ({'capacity_wait_budget': 1800}, '1800'),
            ({'capacity_wait_budget': 1800, 'sf_capacity_waited': 300}, '1500'),
            ({'capacity_wait_budget': 600, 'sf_capacity_waited': 900}, '0'),
        )
        for variables, expected in cases:
            with self.subTest(**{k: str(v) for k, v in variables.items()}):
                self.assertEqual(expected, template.render(omit=omit, **variables).strip())


if __name__ == '__main__':
    unittest.main()

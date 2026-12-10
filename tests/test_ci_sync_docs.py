"""Tests for tools/ci_sync_docs.sh.

The script publishes each component's docs/ into shakenfist's
docs/components/ and fills that component's placeholder in
mkdocs.yml.tmpl with a nav section. Its hazard is that the component
list lives here while the template lives in shakenfist, so the two
cannot change at once: for the length of the window between them the
template can name a component this script does not sync, and an
unsubstituted `%%component%%` line is not valid YAML, which takes the
whole site down rather than omitting one section. The script must
refuse to commit that file.

A fake git and gh on PATH record what the script asked for without
touching a repository.
"""

import os
import re
import stat
import subprocess
import tempfile
import unittest

from tests.helpers import REPO_ROOT

SCRIPT = os.path.join(REPO_ROOT, 'tools', 'ci_sync_docs.sh')

# Records its arguments and succeeds. `git status` prints the one word
# the script greps for, so a run which reaches the end tries to commit.
FAKE_GIT = """#!/bin/bash
echo "$*" >> "${CALLS}"
if [ "$1" = "status" ]; then
    echo "	modified:   mkdocs.yml"
fi
exit 0
"""

FAKE_GH = """#!/bin/bash
echo "gh $*" >> "${CALLS}"
exit 0
"""

TEMPLATE = """nav:
    - Introduction: index.md
    - Components:
%s
"""


def components_in_script():
    """The component list the script's loop walks.

    Read from the script rather than restated, so a component added to
    the loop is covered here without the test being edited.
    """
    with open(SCRIPT) as f:
        text = f.read()
    body = re.search(r'for external in \\\n(.*?);\s*do', text, re.DOTALL)
    return [line.strip(' \\') for line in body.group(1).splitlines() if line.strip(' \\')]


class CiSyncDocsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.bin = os.path.join(self.tmp.name, 'bin')
        os.makedirs(self.bin)
        for name, body in (('git', FAKE_GIT), ('gh', FAKE_GH)):
            path = os.path.join(self.bin, name)
            with open(path, 'w') as f:
                f.write(body)
            os.chmod(path, os.stat(path).st_mode | stat.S_IEXEC)
        self.calls = os.path.join(self.tmp.name, 'calls')
        open(self.calls, 'w').close()

        self.workspace = os.path.join(self.tmp.name, 'workspace')
        self.components = components_in_script()

    def build_workspace(self, components, placeholders):
        """Lay out a workspace holding docs/ for each named component."""
        os.makedirs(os.path.join(self.workspace, 'shakenfist', 'docs'))
        os.makedirs(os.path.join(self.workspace, 'actions', 'tools'))
        for component in components:
            docs = os.path.join(self.workspace, component, 'docs')
            os.makedirs(docs)
            with open(os.path.join(docs, 'index.md'), 'w') as f:
                f.write('# %s\n\nHello.\n' % component)
        with open(os.path.join(self.workspace, 'shakenfist', 'mkdocs.yml.tmpl'), 'w') as f:
            f.write(TEMPLATE % '\n'.join('%%' + c + '%%' for c in placeholders))
        # The script calls the sync by its path in the actions checkout.
        os.symlink(os.path.join(REPO_ROOT, 'tools', 'sync_component_docs.py'),
                   os.path.join(self.workspace, 'actions', 'tools', 'sync_component_docs.py'))

    def run_script(self):
        env = dict(os.environ,
                   PATH=self.bin + os.pathsep + os.environ['PATH'],
                   CALLS=self.calls, GITHUB_WORKSPACE=self.workspace)
        result = subprocess.run([SCRIPT], env=env, capture_output=True,
                                text=True, timeout=300)
        with open(self.calls) as f:
            calls = f.read().splitlines()
        return result, calls

    def published_mkdocs(self):
        path = os.path.join(self.workspace, 'shakenfist', 'mkdocs.yml')
        if not os.path.exists(path):
            return None
        with open(path) as f:
            return f.read()

    def test_every_component_in_the_loop_is_published(self):
        self.build_workspace(self.components, self.components)
        result, calls = self.run_script()
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        published = self.published_mkdocs()
        self.assertNotIn('%%', published)
        for component in self.components:
            self.assertIn('components/%s/index.md' % component, published)
        self.assertTrue(any(call.startswith('commit') for call in calls), calls)

    def test_a_placeholder_nothing_substitutes_stops_the_run(self):
        # The template names a component the loop does not sync, which
        # is the state between the two repositories' changes landing.
        self.build_workspace(self.components, self.components + ['newcomponent'])
        result, calls = self.run_script()
        self.assertEqual(1, result.returncode, result.stdout + result.stderr)
        self.assertIn('%%newcomponent%%', result.stdout)
        self.assertFalse(any(call.startswith('commit') for call in calls), calls)
        self.assertFalse(any(call.startswith('push') for call in calls), calls)
        self.assertFalse(any(call.startswith('gh ') for call in calls), calls)
        # The broken file is never put where mkdocs would read it.
        self.assertIsNone(self.published_mkdocs())

    def test_a_component_checked_out_nowhere_stops_the_run(self):
        # Listed in the loop and in the template, but absent from the
        # workspace: the sync has no docs/ to read, so the placeholder
        # survives and the guard catches it.
        missing = self.components[-1]
        self.build_workspace([c for c in self.components if c != missing], self.components)
        result, calls = self.run_script()
        self.assertEqual(1, result.returncode, result.stdout + result.stderr)
        self.assertIn('%%' + missing + '%%', result.stdout)
        self.assertFalse(any(call.startswith('commit') for call in calls), calls)
        self.assertIsNone(self.published_mkdocs())

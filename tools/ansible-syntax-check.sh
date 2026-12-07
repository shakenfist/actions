#!/bin/bash

# Syntax check the ansible playbooks, by hand on a machine with the
# collections; why it is not a pre-commit hook is in "Linting" in
# docs/ansible.md. Some playbooks, the image builds among them, are run only
# by the conductor out of band, so without this the first run of a change to
# one is a nightly image build on the CI cluster. pre-commit's check-yaml
# only parses them as YAML.
#
# This is only a syntax check: it parses what ansible will parse, and says
# nothing about style.
#
# Task files are skipped: --syntax-check wants a playbook. Playbooks are
# found by looking for a play with hosts, not listed here, so a new playbook
# is covered without anybody remembering to add it.
#
#   tools/ansible-syntax-check.sh [file ...]

set -o errexit
set -o nounset
set -o pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

if [ "$#" -gt 0 ]; then
    candidates=("$@")
else
    mapfile -t candidates < <(find "${HERE}/ansible" -maxdepth 1 -name '*.yml' | sort)
fi

playbooks=()
for f in "${candidates[@]}"; do
    # A playbook's top level entries are plays, and a play names the
    # hosts it runs against.
    if grep -qE '^\s*(- )?hosts:' "${f}"; then
        playbooks+=("${f}")
    fi
done

if [ "${#playbooks[@]}" -eq 0 ]; then
    echo "No playbooks to check."
    exit 0
fi

echo "Syntax checking ${#playbooks[@]} playbook(s)."
# No inventory: --syntax-check parses the playbook and does not need
# one. It warns that the host patterns match nothing, which is true and
# not interesting here.
#
# The output is captured rather than piped through the filter, so the
# verdict is ansible-playbook's exit status and nothing else. Under
# errexit and pipefail a pipeline stops the script at a failing check
# before the status line can run, and fails a passing check whenever
# grep -v filters every line, since grep then exits 1.
status=0
output="$(ANSIBLE_LOCALHOST_WARNING=False ansible-playbook --syntax-check "${playbooks[@]}" 2>&1)" \
    || status=$?
grep -v 'Could not match supplied host pattern' <<< "${output}" || true
exit "${status}"

#!/bin/bash
set -e

# Install the shakenfist.shakenfist ansible collection from a shakenfist
# checkout ($1, default ${GITHUB_WORKSPACE}/shakenfist), so that playbooks
# creating instances with its modules (shakenfist.shakenfist.sf_instance and
# friends) resolve on this runner.
#
# Build a tarball and install that: the older ansible-galaxy on some runner
# images refuses a source-directory install with "Invalid collection name".
# The in-tree galaxy.yml's placeholder version (0.0.0) is enough to resolve
# the modules; a collection shipped to a real cluster is built with a proper
# version by shakenfist's tools/build-collection.py instead.

CHECKOUT="${1:-${GITHUB_WORKSPACE}/shakenfist}"

builddir=$(mktemp -d)
trap 'rm -rf ${builddir}' EXIT

ansible-galaxy collection build \
    "${CHECKOUT}/shakenfist/deploy/collection" \
    --output-path "${builddir}"
# The install resolves the collection's dependencies from galaxy.ansible.com,
# so it goes through the retrying wrapper (shakenfist/shakenfist#4632).
"$(dirname "$0")/ansible-galaxy-retry.sh" collection install \
    "${builddir}"/shakenfist-shakenfist-*.tar.gz --force

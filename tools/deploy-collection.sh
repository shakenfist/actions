#!/bin/bash
set -e

# Deploy Shaken Fist with the shakenfist.shakenfist ansible collection: build
# it from the shakenfist checkout, install it, then run the checkout's
# examples/_shared/site.yml against the CI inventory. Play 0 builds the server
# and client wheels once on this controller (the runner), play 1 ships them.
#
#   deploy-collection.sh INVENTORY MARIADB_PW AUTH_SECRET SYSTEM_KEY \
#       LOKI_BASE_URL MARIADB_HOST [EXTRA_VARS_FILE [REQUIREMENTS_FILE]]
#
# LOKI_BASE_URL and MARIADB_HOST are 127.0.0.1 on one node and the primary's
# mesh IP on several: MariaDB is installed only on the primary, so 127.0.0.1
# would point a second database node at an absent MariaDB. The optional files
# are a deploy profile's, from ci-apply-deploy-profile.py; its extra vars
# override the fixed ones below, and without them nothing is added to any
# command. The caller exports the proxy and pip environment.

INVENTORY="${1:?inventory path required}"
MARIADB_PASSWORD="${2:?mariadb password required}"
AUTH_SECRET="${3:?auth secret required}"
SYSTEM_KEY="${4:?system key required}"
LOKI_BASE_URL="${5:?loki base url required}"
MARIADB_HOST="${6:?mariadb host required}"
EXTRA_VARS_FILE="${7:-}"
REQUIREMENTS_FILE="${8:-}"

# The file holds credentials, so it is named on the command line only by
# path, and nothing here traces the command.
extra_vars_file_args=()
if [ -n "${EXTRA_VARS_FILE}" ]; then
    extra_vars_file_args=(--extra-vars "@${EXTRA_VARS_FILE}")
fi

# Resolved before the cd below, so a relative "$0" still finds the sibling
# ansible-galaxy-retry.sh.
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

cd "${GITHUB_WORKSPACE}/shakenfist"

# Build the collection tarball into dist-collection/ using a dedicated venv so
# we control the ansible-core / setuptools_scm / packaging versions.
python3 -mvenv /tmp/collection-venv
. /tmp/collection-venv/bin/activate
pip install -U pip
pip install ansible-core setuptools_scm packaging build

python3 tools/build-collection.py

# Install the freshly built collection tarball (the same artifact release.yml
# publishes), forcing over any previously installed copy. Its dependencies
# come from galaxy.ansible.com, which fails transiently often enough to have
# broken merge CI (shakenfist/shakenfist#4632), so the install retries.
galaxy="${here}/ansible-galaxy-retry.sh"
"${galaxy}" collection install dist-collection/*.tar.gz --force

# Then the profile's collections, into the same default collections path, so
# site.yml finds them as it finds Shaken Fist's. --force because a runner can
# keep an earlier job's copy of a collection, and without it ansible-galaxy
# keeps that copy rather than installing a dir source's working tree.
if [ -n "${REQUIREMENTS_FILE}" ]; then
    "${galaxy}" collection install -r "${REQUIREMENTS_FILE}" --force
fi

# Run the deploy from this controller against the generated inventory. Play 0
# builds both wheels here (sf_build_local_wheels=true), play 1 ships them to
# every node. The cluster-config seeds mirror examples/single-node/group_vars.
#
# Two values are pinned to the CI conventions the shakenfist_ci smoke suite
# expects, matching the old getsf-wrapper:
#   * deploy_name=bonkerslab -> SHAKENFIST_ZONE, which becomes the per-network
#     DNS search domain (<namespace>.bonkerslab); test_provided_dns asserts it.
#   * loki_base_url -> SHAKENFIST_LOKI_BASE_URL, so the daemons ship logs to the
#     Loki installed on the primary; test_logs_reach_loki asserts it. The caller
#     passes http://127.0.0.1:3100 for the single-node smoke cluster and the
#     primary's mesh IP (e.g. http://10.0.1.10:3100) for multi-node clusters,
#     where 127.0.0.1 would only reach each node's own (absent) Loki.
ansible-playbook -i "${INVENTORY}" examples/_shared/site.yml \
    --extra-vars "sf_build_local_wheels=true \
        repo_path=${GITHUB_WORKSPACE}/shakenfist \
        client_repo_path=${GITHUB_WORKSPACE}/client-python \
        mariadb_host=${MARIADB_HOST} \
        mariadb_port=3306 \
        mariadb_user=shakenfist \
        mariadb_password=${MARIADB_PASSWORD} \
        mariadb_database=shakenfist \
        auth_secret=${AUTH_SECRET} \
        system_key=${SYSTEM_KEY} \
        deploy_name=bonkerslab \
        loki_base_url=${LOKI_BASE_URL} \
        dns_server=8.8.8.8 \
        floating_network_ipblock=192.168.230.0/24 \
        http_proxy= \
        extra_config=[]" \
    "${extra_vars_file_args[@]}"

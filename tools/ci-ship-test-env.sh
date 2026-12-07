#!/bin/bash
set -euo pipefail

# Copy a deploy profile's test environment to the node a suite runs on, and
# print the shell fragment that loads it there.
#
#   ci-ship-test-env.sh USER HOST   (DEPLOY_PROFILE in the environment)
#
# USER is the base_image_user login, HOST the primary, and DEPLOY_PROFILE the
# deploy_profile input, empty for none. When it is set and the test_env file
# ci-apply-deploy-profile.py writes is not empty, the file is copied to the
# node's home, keeping its 0600 mode, and stdout is the fragment alone, for the
# caller to append after sfrc so the profile's variables win. Otherwise this
# prints and copies nothing: /srv/github outlives a job on a static runner, so
# a file an earlier run left there is never trusted. Only variable names are
# logged, on stderr.

USER_NAME="${1:?user required}"
HOST="${2:?host required}"
DEPLOY_PROFILE="${DEPLOY_PROFILE:-}"

TEST_ENV_FILE=/srv/github/ci-deploy-profile-test-env.sh
REMOTE_NAME=ci-deploy-profile-test-env.sh

if [ -z "${DEPLOY_PROFILE}" ] || [ ! -s "${TEST_ENV_FILE}" ]; then
    exit 0
fi

names=$(sed -n 's/^export \([A-Za-z_][A-Za-z0-9_]*\)=.*/\1/p' "${TEST_ENV_FILE}" | tr '\n' ' ')
echo "Exporting the deploy profile's test environment on ${HOST}: ${names}" >&2

scp -p -i /srv/github/id_ci -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null \
    "${TEST_ENV_FILE}" "${USER_NAME}@${HOST}:${REMOTE_NAME}" >&2

# The tilde is for the remote shell to expand.
# shellcheck disable=SC2088
echo ". ~/${REMOTE_NAME};"

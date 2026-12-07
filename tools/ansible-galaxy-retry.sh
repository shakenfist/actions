#!/bin/bash

# Run ansible-galaxy, retrying when galaxy.ansible.com fails transiently.
#
# Usage: ansible-galaxy-retry.sh <ansible-galaxy arguments...>
#
# Only output that looks like the network or the server failing is retried; a
# bad requirements file, a missing tarball or an unknown collection fails at
# once, as ansible-galaxy alone would. The whole output of a failed attempt is
# matched, so a real failure after a logged transient error is still retried,
# at most GALAXY_RETRY_ATTEMPTS times, and still exits with its own status.
# docs/ansible.md, "Installing the collection reaches galaxy.ansible.com", says
# why every smoke cluster deploy needs this.
#
# ansible-galaxy's stderr is merged into its stdout, so a caller that captures
# stdout gets any error text too. GALAXY_RETRY_ATTEMPTS (default 4) and
# GALAXY_RETRY_DELAY (default 15, doubled after each attempt) tune it.

set -o pipefail

attempts="${GALAXY_RETRY_ATTEMPTS:-4}"
delay="${GALAXY_RETRY_DELAY:-15}"

# Checked, because a non-integer makes the attempt test below fail
# rather than stop the loop, which would retry forever.
if ! [[ "${attempts}" =~ ^[1-9][0-9]*$ ]]; then
    echo "GALAXY_RETRY_ATTEMPTS must be a positive integer, not '${attempts}'" >&2
    exit 2
fi
if ! [[ "${delay}" =~ ^[0-9]+$ ]]; then
    echo "GALAXY_RETRY_DELAY must be a whole number of seconds, not '${delay}'" >&2
    exit 2
fi

# What a transient failure looks like in ansible-galaxy's output: a 5xx
# or a 429 from Galaxy or the proxy in front of it, a timeout, a
# dropped connection, or a name that briefly would not resolve. A
# collection tarball download fails as urllib's "HTTP Error 500"; a
# Galaxy API call as "(HTTP Code: 500, ...)", once ansible-galaxy's own
# retries of those have run out.
transient='HTTP Error (5[0-9][0-9]|429)|HTTP Code: (5[0-9][0-9]|429)|returned error: 5[0-9][0-9]|timed out|TimeoutError|Connection reset|Connection refused|Remote end closed|Temporary failure in name resolution|Name or service not known'

output=$(mktemp)
trap 'rm -f "${output}"' EXIT

attempt=1
while true; do
    rc=0
    ansible-galaxy "$@" 2>&1 | tee "${output}" || rc=$?
    if [ "${rc}" -eq 0 ]; then
        exit 0
    fi
    if ! grep -qE "${transient}" "${output}"; then
        exit "${rc}"
    fi
    if [ "${attempt}" -ge "${attempts}" ]; then
        echo "::warning::ansible-galaxy $1 failed transiently ${attempts} times; giving up" >&2
        exit "${rc}"
    fi
    echo "ansible-galaxy $1 failed transiently (attempt ${attempt} of ${attempts}); retrying in ${delay}s" >&2
    sleep "${delay}"
    attempt=$((attempt + 1))
    delay=$((delay * 2))
done

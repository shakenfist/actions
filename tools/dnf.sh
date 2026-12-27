#!/usr/bin/env bash
#
# Run dnf, retrying a distro mirror that is mid-push or unreachable
# rather than failing a CI job on it.
#
#   tools/dnf.sh install -y qemu-img
#
# Self-contained on purpose: consumers bind mount this one file into a
# distro container and run it there, so it must not source or call a
# sibling. docs/actions.md, "dnf-wrapper", has the whole contract.

set -uo pipefail

# dnf translates its errors, and a translated message would match none of
# the wordings below. sudo keeps LC_ALL by default.
export LC_ALL=C

# A container is already root and usually has no sudo.
if [ -n "${DNF:-}" ]; then
    read -ra dnf <<<"${DNF}"
elif [ "$(id -u)" -eq 0 ]; then
    dnf=(dnf)
else
    dnf=(sudo dnf)
fi
timeout="${DNF_RETRY_TIMEOUT:-300}"
interval="${DNF_RETRY_INTERVAL:-15}"

# Bash evaluates a variable used in arithmetic as an expression, which can
# run a command, so nothing but a plain number may reach it.
for seconds in "${timeout}" "${interval}"; do
    if ! [[ "${seconds}" =~ ^(0|[1-9][0-9]*)$ ]]; then
        printf 'dnf.sh: %q is not a whole number of seconds\n' "${seconds}" >&2
        exit 2
    fi
done

# dnf4, dnf5 and librepo each word a download failure differently, and
# librepo varies its capitals. Matching too much costs at most one deadline
# on a command that had already failed; matching too little silently turns
# this back into plain dnf.
mirror_failure='Failed to download metadata'
mirror_failure="${mirror_failure}|Failed to synchronize cache"
mirror_failure="${mirror_failure}|all mirrors were (already )?tried"
mirror_failure="${mirror_failure}|Error downloading packages"
mirror_failure="${mirror_failure}|Failed to download packages"

log="$(mktemp)"
trap 'rm -f -- "${log}"' EXIT

deadline=$((SECONDS + timeout))
while true; do
    "${dnf[@]}" "$@" 2>&1 | tee "${log}"
    status="${PIPESTATUS[0]}"

    if [ "${status}" -eq 0 ]; then
        exit 0
    elif grep -q 'Running transaction' "${log}"; then
        # Not anchored, because stderr can land mid-line in the merged log.
        # dnf downloads everything before it starts the transaction, so
        # anything resembling a mirror failure is a warning from earlier or
        # a scriptlet's own output, and a retry would re-run the scriptlet.
        exit "${status}"
    elif ! grep -qiE "${mirror_failure}" "${log}"; then
        # An answer about the package, which a retry would only delay.
        exit "${status}"
    fi

    if [ "${SECONDS}" -ge "${deadline}" ]; then
        # The match is broad, so this does not claim to know the cause.
        echo "dnf.sh: dnf was still failing after ${timeout}s of retries;" \
            "its own error above says why" >&2
        exit "${status}"
    fi

    echo "dnf.sh: dnf reported a download failure; discarding the" \
        "metadata and retrying in ${interval}s" >&2
    sleep "${interval}"
    # The copy that just failed must not answer the retry. A failed clean
    # is not a reason to stop: the next mirror may still have the files.
    "${dnf[@]}" clean metadata >/dev/null 2>&1 || true
done

#!/usr/bin/env bash
#
# Run apt-get, waiting for apt's locks and retrying a distro mirror that
# is mid-push or unreachable, rather than failing a CI job on either.
#
#   tools/apt-get.sh update
#   tools/apt-get.sh install -y jq
#
# Self-contained on purpose: consumers bind mount this one file into a
# distro container and run it there, so it must not source or call a
# sibling. docs/actions.md, "apt-install", has the whole contract.

set -uo pipefail

# apt translates its errors, and a translated message would match none of
# the wordings below. sudo keeps LC_ALL by default but not
# DEBIAN_FRONTEND, which is why the default command sets that again.
export LC_ALL=C
export DEBIAN_FRONTEND="${DEBIAN_FRONTEND:-noninteractive}"

# A container is already root and usually has no sudo.
if [ -n "${APT_GET:-}" ]; then
    read -ra apt_get <<<"${APT_GET}"
elif [ "$(id -u)" -eq 0 ]; then
    apt_get=(apt-get)
else
    apt_get=(sudo env "DEBIAN_FRONTEND=${DEBIAN_FRONTEND}" apt-get)
fi
timeout="${APT_LOCK_TIMEOUT:-300}"
interval="${APT_LOCK_RETRY_INTERVAL:-5}"
mirror_interval="${APT_MIRROR_RETRY_INTERVAL:-15}"
lists_partial="${APT_LISTS_PARTIAL:-/var/lib/apt/lists/partial}"

# Bash evaluates a variable used in arithmetic as an expression, which can
# run a command, so nothing but a plain number may reach it.
for seconds in "${timeout}" "${interval}" "${mirror_interval}"; do
    if ! [[ "${seconds}" =~ ^(0|[1-9][0-9]*)$ ]]; then
        printf 'apt-get.sh: %q is not a whole number of seconds\n' "${seconds}" >&2
        exit 2
    fi
done

# Whatever precedes apt-get is the privilege prefix, which discarding the
# partial downloads needs as well.
privileged=("${apt_get[@]:0:$((${#apt_get[@]} - 1))}")

# The subcommand is the first argument that is neither an option nor the
# value of one, so `-o X=y update` is recognised as an update.
subcommand=''
skip=''
for arg in "$@"; do
    if [ -n "${skip}" ]; then
        skip=''
        continue
    fi
    case "${arg}" in
        -o | -c | -t | -a | --option | --config-file | --target-release | \
            --default-release | --host-architecture) skip='yes' ;;
        -*) ;;
        *)
            subcommand="${arg}"
            break
            ;;
    esac
done

# apt words a transport failure differently at each stage. Matching too
# much costs at most one deadline on a command that had already failed;
# matching too little silently turns this back into plain apt-get.
mirror_failure='Hash Sum mismatch'
mirror_failure="${mirror_failure}|Failed to fetch"
mirror_failure="${mirror_failure}|Unable to fetch some archives"
mirror_failure="${mirror_failure}|Some index files failed to download"
mirror_failure="${mirror_failure}|(Unable|Could not) (to )?connect to"
mirror_failure="${mirror_failure}|Could not resolve"
mirror_failure="${mirror_failure}|Temporary failure resolving"
mirror_failure="${mirror_failure}|Connection (failed|timed out)"
mirror_failure="${mirror_failure}|Undetermined Error"

log="$(mktemp)"
trap 'rm -f -- "${log}"' EXIT

deadline=$((SECONDS + timeout))
while true; do
    # DPkg::Lock::Timeout covers only the dpkg frontend lock, not the
    # lists or archives locks apt-daily holds, so the command is retried
    # as well. The option gets what is left of the
    # one deadline, never a negative: that means wait for ever.
    remaining=$((deadline - SECONDS))
    [ "${remaining}" -lt 0 ] && remaining=0
    "${apt_get[@]}" -o DPkg::Lock::Timeout="${remaining}" "$@" 2>&1 | tee "${log}"
    status="${PIPESTATUS[0]}"

    # `update` exits 0 when a mirror could not be reached, with only a
    # warning, and the next install then fails on a package the missing
    # index would have named. So its success is not taken at its word.
    if [ "${status}" -eq 0 ]; then
        if [ "${subcommand}" != 'update' ] \
            || ! grep -q 'Some index files failed to download' "${log}"; then
            exit 0
        fi
        reason='mirror'
    elif grep -q 'Sub-process /usr/bin/dpkg returned an error code' "${log}"; then
        # Unpacking had begun, so anything resembling a mirror failure is
        # a maintainer script's own output, and a retry would re-run it.
        exit "${status}"
    elif grep -q 'Could not get lock' "${log}"; then
        reason='lock'
    elif grep -qiE "${mirror_failure}" "${log}"; then
        reason='mirror'
    else
        # An answer about the package, which a retry would only delay.
        exit "${status}"
    fi

    if [ "${SECONDS}" -ge "${deadline}" ]; then
        if [ "${reason}" = 'lock' ]; then
            echo "apt-get.sh: an apt lock was still held after ${timeout}s" >&2
        elif [ "${status}" -eq 0 ]; then
            # apt's verdict stands, so that an unrelated third-party
            # repository being down cannot fail a job apt would not have.
            echo "apt-get.sh: some indexes were still unavailable after" \
                "${timeout}s of retries; continuing, as apt-get does" >&2
        else
            echo "apt-get.sh: apt-get was still failing after ${timeout}s of" \
                "retries; its own error above says why" >&2
        fi
        exit "${status}"
    fi

    if [ "${reason}" = 'lock' ]; then
        echo "apt-get.sh: an apt lock is held, retrying in ${interval}s" >&2
        sleep "${interval}"
        continue
    fi

    echo "apt-get.sh: apt-get reported a download failure; discarding the" \
        "partial downloads and retrying in ${mirror_interval}s" >&2
    sleep "${mirror_interval}"
    # A half-fetched index must not be reused, and a payload the mirror
    # has rotated away stays missing for as long as the local index names
    # it. Neither recovery failing is a reason to stop retrying.
    "${privileged[@]}" rm -rf -- "${lists_partial}" >/dev/null 2>&1 || true
    if [ "${subcommand}" != 'update' ]; then
        "${apt_get[@]}" update >/dev/null 2>&1 || true
    fi
done

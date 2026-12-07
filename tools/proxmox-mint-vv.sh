#!/bin/bash

# Mint a SPICE console .vv for one Proxmox VE guest through its node's API
# with an API token, the way a console broker does.
#
#   proxmox-mint-vv.sh --api-url https://pve1.example:8006 --node pve1 \
#       --vmid 100 --token-id 'kerbside@pve!console' \
#       --token-file /path/to/token --ca-file /path/to/pve-root-ca.pem \
#       --out /path/to/console.vv [--resolve 10.0.2.2]
#
# It writes --out, mode 0600, and prints only the epoch time taken just before
# the request, which bounds the ticket's age; a ticket lasts about 30 seconds.
# This runs in public CI logs, so the token and the ticket (a SPICE password
# and a CONNECT pseudo-hostname) are never printed: never add set -x, or curl's
# --verbose or --trace. The API host bypasses any proxy, which cannot reach the
# node. Without a "proxy" parameter PVE advertises "http://<hostname -f>:3128",
# as a real .vv does. More in docs/actions.md, "deploy-proxmox-on-shakenfist".

set +o xtrace
set -o errexit
set -o nounset
set -o pipefail

# EPOCHREALTIME's fractional part is formatted with the shell's own
# LC_NUMERIC decimal separator, not always ".". This script publishes that
# value as its stdout contract, and proxmox-self-check.sh parses it back
# with awk, so pin the locale here rather than let a runner's locale choose
# the separator silently.
export LC_ALL=C

usage() {
    # The usage example in the header, found by content so that editing the
    # comment above it cannot shift what --help prints.
    sed -n '/^#   proxmox-mint-vv.sh /,/^#$/{/^#$/d;p}' "${BASH_SOURCE[0]}" |
        sed 's/^# \{0,1\}//' >&2
    exit 2
}

fail() {
    echo "proxmox-mint-vv.sh: $*" >&2
    exit 1
}

# The input guards, the Authorization header and the common curl arguments
# are shared with proxmox-audit-probe.sh. Sourced after fail(), because that
# is how the library reports.
# shellcheck source=tools/proxmox-api-lib.sh
. "$(dirname "${BASH_SOURCE[0]}")/proxmox-api-lib.sh"

api_url=''
node=''
vmid=''
token_id=''
token_file=''
ca_file=''
out=''
resolve=''

while [ "$#" -gt 0 ]; do
    case "$1" in
        --api-url|--node|--vmid|--token-id|--token-file|--ca-file|--out|--resolve)
            [ "$#" -ge 2 ] || fail "$1 needs a value"
            case "$1" in
                --api-url) api_url="$2" ;;
                --node) node="$2" ;;
                --vmid) vmid="$2" ;;
                --token-id) token_id="$2" ;;
                --token-file) token_file="$2" ;;
                --ca-file) ca_file="$2" ;;
                --out) out="$2" ;;
                --resolve) resolve="$2" ;;
            esac
            shift 2
            ;;
        -h|--help)
            usage
            ;;
        *)
            fail "unknown argument: $1"
            ;;
    esac
done

for required in api_url node vmid token_id token_file ca_file out; do
    [ -n "${!required}" ] || fail "--${required//_/-} is required"
done

# Everything that identifies the API target lands in a URL path, a header
# or curl's --resolve, so refuse anything that could step outside the value
# it is meant to be. The guards are in tools/proxmox-api-lib.sh, shared
# with proxmox-audit-probe.sh, which calls the same API with the same
# credential; it normalises api_url and sets api_host and api_port.
pve_validate_api_target

out_dir="$(dirname "${out}")"
[ -d "${out_dir}" ] || fail "the directory for --out does not exist: ${out_dir}"

# Everything this script creates is private to the runner's user.
umask 077
scratch="$(mktemp -d)"
# See the probe's note: the signals matter because the scratch directory
# holds the Authorization header file.
trap 'rm -rf "${scratch}"' EXIT INT TERM HUP
header="${scratch}/header"
response="${scratch}/response"
headers="${scratch}/headers"

pve_write_auth_header "${token_id}" "${token_file}" "${header}"

pve_common_curl_args "${header}" "${response}" "${headers}"
curl_args=("${pve_curl_args[@]}" --request POST --data '')

minted="${EPOCHREALTIME}"
if ! status="$(curl "${curl_args[@]}" \
        "${api_url}/api2/json/nodes/${node}/qemu/${vmid}/spiceproxy")"; then
    fail "could not reach the Proxmox API at ${api_url} (curl failed; its error is above)"
fi

if [ "${status}" != '200' ]; then
    fail "the Proxmox API refused the console request with $(pve_describe_refusal \
        "${status}" "${headers}" "${response}")"
fi

# From here the response holds a live ticket, so nothing below may echo it:
# every check fails with a fixed message.
jq -e '.data | type == "object"' "${response}" > /dev/null 2>&1 \
    || fail 'the Proxmox API answered 200 but with no console object in "data"'
for key in proxy host tls-port password host-subject ca; do
    jq -e --arg k "${key}" '.data | has($k)' "${response}" > /dev/null \
        || fail "the console ticket has no \"${key}\" field"
done
# One field per line is the whole format, so a value with a raw newline in
# it would forge extra keys. The "ca" PEM arrives with its newlines already
# escaped as the two characters \n, which is what a .vv expects.
jq -e '[.data[] | tostring | test("[\r\n]")] | any | not' "${response}" > /dev/null \
    || fail 'a console ticket field contains a raw newline; refusing to write it as a .vv'

partial="${scratch}/console.vv"
{
    printf '[virt-viewer]\n'
    jq -r '.data | to_entries[] | "\(.key)=\(.value | tostring)"' "${response}"
} > "${partial}"
chmod 0600 "${partial}"
mv -f "${partial}" "${out}"

echo "${minted}"

#!/bin/bash
# Patch the oVirt host-deploy OVN Ansible role (oVirt/ovirt-engine#949), on
# the oVirt target node. From oVirt 4.5 its OVN configuration task runs even
# when OVN is not configured on the cluster, because "ovn_central is defined"
# is true when ovn_central is None or empty; the fix adds None and length
# checks.
#
# Probe rather than assume, since two things vary by release: the role's path
# (4.4 and 4.5 ship the ansible-runner-service-project layout, 4.3
# /usr/share/ovirt-engine/playbooks), and whether the bug is there at all
# (4.3 already guards the condition). Patch only when the bare pattern is
# present, so an unaffected release is a clean no-op rather than a failure.

set -xe
export PS4='=======================\n+ '

# Candidate locations across oVirt releases (newest layout first).
CANDIDATES=(
    /usr/share/ovirt-engine/ansible-runner-service-project/project/roles/ovirt-provider-ovn-driver/tasks/configure.yml
    /usr/share/ovirt-engine/playbooks/roles/ovirt-provider-ovn-driver/tasks/configure.yml
)

OVN_CFG=
for c in "${CANDIDATES[@]}"; do
    if [ -f "$c" ]; then
        OVN_CFG="$c"
        break
    fi
done

if [ -z "${OVN_CFG}" ]; then
    echo 'No ovirt-provider-ovn-driver configure.yml found; nothing to patch.'
    exit 0
fi

if ! grep -q 'ovn_central is defined$' "${OVN_CFG}"; then
    echo "OVN configure.yml (${OVN_CFG}) has no bare 'ovn_central is defined'"
    echo 'condition; this oVirt version is unaffected by #949. Skipping.'
    exit 0
fi

sudo sed -i \
    's/ovn_central is defined$/ovn_central is defined and ovn_central != None and ovn_central | length != 0/' \
    "${OVN_CFG}"

echo '--- Patched OVN configure.yml ---'
grep -n 'ovn_central' "${OVN_CFG}"

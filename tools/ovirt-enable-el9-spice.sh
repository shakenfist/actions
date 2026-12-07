#!/bin/bash
# Restore SPICE on an EL9 oVirt host from the ligenix/enterprise-qemu-spice
# COPR. EL9 removed SPICE and the qxl video model from qemu-kvm, so on a stock
# host a SPICE VM fails to start with "domain configuration does not support
# video model 'qxl'". Swapping qemu is enough: stock libvirt still accepts
# <graphics type='spice'>, and the engine emits qxl from the VM's display
# setting without checking the host, so oVirt needs no change.
#
# Run this BEFORE the host is registered. Registration pulls in VDSM and
# qemu-kvm, and the COPR qemu must be in place from the start rather than
# swapped in underneath a running stack.

set -xe
export PS4='=======================\n+ '

# Write the repo file rather than "dnf copr enable": the copr plugin maps
# Rocky 9 to a "rhel-9" chroot this project does not build, while "epel-9"
# exists.
#
# includepkgs stops a later "dnf update" during host-deploy pulling the
# COPR's unrelated rebuilds (glib2, glusterfs, avahi, ...).
#
# priority=1 is essential. The COPR's seabios-bin and seavgabios-bin have no
# epoch bump and a lower release than stock, so on version alone dnf keeps
# the stock seavgabios-bin, which lacks vgabios-qxl.bin, and a qxl VM dies at
# start with "failed to find romfile vgabios-qxl.bin".
#
# skip_if_unavailable lets a build fall back to the local RPM mirror, which
# captures these RPMs, if the COPR goes away.
sudo tee /etc/yum.repos.d/ligenix-enterprise-qemu-spice.repo > /dev/null <<'EOF'
[copr:copr.fedorainfracloud.org:ligenix:enterprise-qemu-spice]
name=Copr repo for enterprise-qemu-spice owned by ligenix
baseurl=https://download.copr.fedorainfracloud.org/results/ligenix/enterprise-qemu-spice/epel-9-$basearch/
type=rpm-md
skip_if_unavailable=True
gpgcheck=1
gpgkey=https://download.copr.fedorainfracloud.org/results/ligenix/enterprise-qemu-spice/pubkey.gpg
repo_gpgcheck=0
enabled=1
priority=1
includepkgs=qemu-* spice-* libcacard* usbredir* seabios* seavgabios* virglrenderer*
EOF

# Pull the SPICE-enabled qemu now. The COPR qemu-kvm carries epoch 18,
# which supersedes RHEL's epoch-17 qemu-kvm regardless of version, so dnf
# selects the COPR build automatically. qemu-kvm-ui-spice provides the
# SPICE display backend el9 ships nothing for. Installing both before
# host-deploy means VDSM's qemu-kvm dependency is already satisfied by the
# COPR build.
sudo dnf install -y qemu-kvm qemu-kvm-ui-spice

# Force the COPR seabios/seavgabios builds even if a stock (higher-release)
# one was already installed: "dnf install" above will not downgrade an
# already-present package, but distro-sync honours the repo priority and
# switches them to the COPR builds. This is what brings in vgabios-qxl.bin.
sudo dnf distro-sync -y seabios-bin seavgabios-bin

# Self-verify: without vgabios-qxl.bin a SPICE VM fails to start. Catch it
# here, where the message is actionable, rather than later at VM boot.
if ! rpm -ql seavgabios-bin | grep -q vgabios-qxl.bin; then
    echo 'ERROR: seavgabios-bin has no vgabios-qxl.bin -- SPICE VMs will' \
         'not start. The COPR seavgabios-bin did not win; check priority=1.' >&2
    exit 1
fi

echo '--- SPICE qemu in place (provenance should be the *_spice COPR build) ---'
rpm -q --qf '%{NAME} %{EPOCH}:%{VERSION}-%{RELEASE} (%{VENDOR})\n' \
    qemu-kvm qemu-kvm-ui-spice seavgabios-bin seabios-bin
echo "vgabios-qxl.bin: $(rpm -ql seavgabios-bin | grep vgabios-qxl.bin)"

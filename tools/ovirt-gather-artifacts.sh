#!/bin/bash
# Gather diagnostic artifacts from an oVirt host for CI.
#
# This script runs on the oVirt target node. It collects RPM lists,
# download URLs, engine logs, VDSM logs, and SSH config into a zip
# bundle at /tmp/bundle.zip for upload as a CI artifact.
#
# Environment variables:
#   MIRROR_RPMS=1   Also download every RPM listed in /tmp/rpms.urls
#                   into /tmp/rpms.cache/ and bundle the files. Off by
#                   default; turning this on bloats the bundle from
#                   tens of MB to 1-2 GB on a typical oVirt install, so
#                   it is unsuitable for CI artifact storage but useful
#                   when reproducing ancient releases whose upstream
#                   mirrors may disappear.

set -xe
export PS4='=======================\n+ '

sudo rpm -qa --qf "%{NAME}-%{VERSION}-%{RELEASE}.%{ARCH}\n" \
    | grep -v '^gpg-pubkey' > /tmp/rpms.list

# Record where every installed package came from, as one batched,
# metadata-only query: provenance, kept even when MIRROR_RPMS is off. Pass
# every name at once; a dnf call per package reloads repo metadata each time,
# which dominates runtime on a full oVirt install. "dnf download --url"
# prints the URLs without downloading anything.
#
# --setopt=strict=0 is essential. EL9's dnf defaults to strict=1, so one
# requested NVRA that is no longer in any enabled repo -- almost certain on a
# full oVirt install -- aborts the whole batch with "Exiting due to strict
# setting" and prints nothing, leaving rpms.urls (and the RPM cache below)
# empty. strict=0 takes what is available and warns about the rest.
sudo dnf download --url --setopt=strict=0 $(cat /tmp/rpms.list) 2>/dev/null \
    | egrep -v '(metadata expiration|Waiting for)' \
    > /tmp/rpms.urls || true

# Optional RPM mirroring: fetch every installed package into a local
# cache directory and createrepo_c the result so it doubles as a usable
# local dnf repo. "dnf download" skips files already present in the
# download dir, so when a caller seeded /tmp/rpms.cache from a prior run
# this becomes near-instant — the warm-cache fast path. Fetching by
# package name (one batched call) rather than wget-ing a URL list keeps
# this to a single metadata load.
extra_zip_paths=()
if [ "${MIRROR_RPMS:-0}" = "1" ]; then
    sudo dnf -y install createrepo_c
    sudo mkdir -p /tmp/rpms.cache
    # --setopt=strict=0 for the same reason as the --url query above:
    # without it one un-downloadable installed package aborts the whole
    # batch on el9 and the cache silently comes out empty.
    sudo dnf download --downloaddir=/tmp/rpms.cache --setopt=strict=0 \
        $(cat /tmp/rpms.list) 2>/dev/null || true
    sudo createrepo_c /tmp/rpms.cache
    extra_zip_paths+=("/tmp/rpms.cache")
    # Fail loudly rather than shipping an empty mirror. An empty cache
    # here means every dnf download failed (the el9 strict-mode trap, a
    # missing download plugin, etc.) — exactly the silent failure that
    # produced an empty mirror before. Surface it instead of hiding it.
    rpm_count=$(find /tmp/rpms.cache -name '*.rpm' | wc -l)
    echo "Mirrored ${rpm_count} RPMs into /tmp/rpms.cache"
    if [ "${rpm_count}" -eq 0 ]; then
        echo 'ERROR: MIRROR_RPMS=1 but no RPMs were downloaded.' >&2
        exit 1
    fi
fi

# The diagnostic bundle is a convenience: CI uploads it as an artifact, but
# the RPM mirror above is the part that actually matters, and on a persistent
# host the logs are read in place. zip is not guaranteed to be installed --
# notably not on an el7 mirror-only install, where it is in neither the base
# image nor the local mirror -- so make the bundle best-effort: try to install
# zip, and if it is still unavailable, skip the bundle rather than fail the
# whole gather. (Previously a missing zip left no bundle.zip, and the
# unguarded chmod that followed then aborted the script under "set -e".)
sudo dnf -y install zip >/dev/null 2>&1 || true
if command -v zip >/dev/null 2>&1; then
    sudo zip -r /tmp/bundle.zip \
        /etc/yum.repos.d \
        /tmp/rpms.list \
        /tmp/rpms.urls \
        /var/lib/ovirt-engine/setup \
        /var/log/ovirt-engine/ \
        /var/log/vdsm/ \
        /etc/ssh/sshd_config.d/ \
        "${extra_zip_paths[@]}" \
        || true
    sudo chmod ugo+r /tmp/bundle.zip || true
    ls -lrth /tmp/bundle.zip || true
else
    echo 'zip unavailable; skipping diagnostic bundle (logs remain on the node).'
fi

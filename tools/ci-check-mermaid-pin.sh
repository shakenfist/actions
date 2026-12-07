#!/bin/bash
#
# Check that the tag and the digest pinning the mermaid-cli image in
# tools/mermaid-lint.sh still name the same image. The digest is what pins; the
# tag is for a human and for Renovate, which moves both together, so a hand
# edit or a loosened Renovate config can part them and nothing else notices,
# since the lint goes on rendering through the digest. Resolving the tag needs
# the registry, so this is a mermaid-lint.yml step, not a unit test;
# docs/ci.md, "Dependency lane", says why and how the digest is read back.
#
# Usage:
#   tools/ci-check-mermaid-pin.sh          # parse, then ask the registry
#   tools/ci-check-mermaid-pin.sh --print  # parse only, print "tag digest"

set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
script="${here}/mermaid-lint.sh"

print_only=''
if [ "${1:-}" = '--print' ]; then
    print_only=1
elif [ "$#" -ne 0 ]; then
    echo "ci-check-mermaid-pin: unknown argument: $1" >&2
    exit 2
fi

# The two lines renovate.json's custom manager matches, read one at a
# time here rather than as one pattern: this is a different consumer of
# the same shape, and when it stops finding what it expects it should
# say which of the two lines moved. A missing value is an error rather
# than an empty string, because comparing two empty strings is the
# shape of a check that passes having looked at nothing.
tag=$(sed -n 's/^IMAGE_TAG="\(.*\)"$/\1/p' "${script}")
digest=$(sed -n 's/^IMAGE="${IMAGE_TAG}@\(sha256:[0-9a-f]\{64\}\)"$/\1/p' "${script}")

if [ -z "${tag}" ]; then
    echo "ci-check-mermaid-pin: no IMAGE_TAG line in ${script};" \
        "the pin moved, so renovate.json's custom manager and" \
        "this check both need updating" >&2
    exit 1
fi
if [ -z "${digest}" ]; then
    echo "ci-check-mermaid-pin: no IMAGE=\"\${IMAGE_TAG}@sha256:...\"" \
        "line in ${script}; the pin moved, so renovate.json's custom" \
        "manager and this check both need updating" >&2
    exit 1
fi
# One of each, not the first of several. Two IMAGE_TAG lines would mean
# the script pinned two images and this checked whichever sed printed
# first.
if [ "$(printf '%s\n' "${tag}" | wc -l)" -ne 1 ] \
        || [ "$(printf '%s\n' "${digest}" | wc -l)" -ne 1 ]; then
    echo "ci-check-mermaid-pin: ${script} holds more than one pin;" \
        "this check reads exactly one" >&2
    exit 1
fi

if [ -n "${print_only}" ]; then
    echo "${tag} ${digest}"
    exit 0
fi

echo "ci-check-mermaid-pin: ${tag} should be ${digest}"

# Pulled by tag and read back from RepoDigests, the index digest the pin uses:
# `docker buildx imagetools inspect` is a plugin a runner image need not carry,
# and `docker manifest inspect` reports the per-platform manifests, none of
# them the pinned one. The tag is mutable, so this pulls whatever its publisher
# last pushed; it is only ever inspected, never run. The lane runs this step
# after the lint, so a moved upstream tag cannot suppress the lint's own report
# (docs/ci.md, "Path-filtered lane -- mermaid-lint.yml").
docker pull -q "${tag}" > /dev/null

resolved=$(docker image inspect "${tag}" \
    --format '{{range .RepoDigests}}{{println .}}{{end}}' \
    | sed -n 's/.*@\(sha256:[0-9a-f]\{64\}\)$/\1/p' | sort -u)

if [ -z "${resolved}" ]; then
    echo "ci-check-mermaid-pin: ${tag} pulled but reported no" \
        "repository digest, so the pin could not be checked" >&2
    exit 1
fi
# Membership, not uniqueness. One image can legitimately carry more than
# one RepoDigest for the same repository -- the index digest this pin
# uses, plus a platform-manifest digest some earlier job on a shared
# self-hosted runner pulled the same content by -- and refusing that
# would be a red lane for a reason unrelated to the pin. A moved tag
# does not hide here: `docker image inspect` resolves the tag to the
# image it names NOW, so a digest left behind by an earlier pull belongs
# to a different image object and is not in this list.
#
# More than one is still printed, because the one case membership waves
# through is a tag re-pushed with content identical for this platform:
# same image, so both digests hang off it, and the list is the only
# thing that shows the pin is no longer what the tag resolves to.
if [ "$(printf '%s\n' "${resolved}" | wc -l)" -ne 1 ]; then
    echo "ci-check-mermaid-pin: ${tag} reports more than one digest," \
        "which is not itself a mismatch -- the pinned one has only to" \
        "be among them:" >&2
    printf '%s\n' "${resolved}" | sed 's/^/  /' >&2
fi

if ! printf '%s\n' "${resolved}" | grep -qxF "${digest}"; then
    echo "ci-check-mermaid-pin: ${tag} now resolves to ${resolved}," \
        "but tools/mermaid-lint.sh pins ${digest}." >&2
    echo "  Either the tag was moved by its publisher -- which is why" \
        "the digest is the thing that pins -- or the tag was bumped" \
        "here without its digest. Take the digest from the pull." >&2
    exit 1
fi

echo "ci-check-mermaid-pin: the tag and the digest name the same image"

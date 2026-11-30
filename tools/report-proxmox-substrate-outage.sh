#!/bin/bash

# Report, or retract, the weekly proxmox-substrate.yml outage issue.
#
# Usage: report-proxmox-substrate-outage.sh <failed|recovered>
#
# Only the weekly schedule calls this: a pull request or a manual
# dispatch failure is the author's problem and shows up as a red check
# on their own run, but a scheduled failure has no author to notify, and
# a broken deploy-proxmox-on-shakenfist would otherwise first be noticed
# as a red lane in a client repository (ryll's proxmox-functional.yml,
# for one).
#
# tools/report-ci-outage.sh holds the mechanism, including why the
# retraction matters as much as the report; this file is the lane's
# prose and nothing else.
#
# Expects GH_TOKEN, RUN_URL, SHA and GITHUB_REPOSITORY in the
# environment.

set -o errexit
set -o nounset
set -o pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

OUTAGE_LABEL='proxmox-substrate'
OUTAGE_LABEL_DESCRIPTION='Weekly proxmox-substrate.yml drift-detection failure'
OUTAGE_TITLE='Weekly proxmox-substrate.yml failing'
OUTAGE_SUBJECT='The weekly proxmox-substrate.yml run'
OUTAGE_BODY="$(printf '%s\n' \
    "The weekly proxmox-substrate.yml run failed for ${SHA}." \
    "" \
    "Run: ${RUN_URL}" \
    "" \
    "This lane exists to catch upstream Proxmox VE drift -- a rotated" \
    "keyring checksum, a moved pve-no-subscription package, a changed" \
    "API shape -- before it first shows up as a red lane in a client" \
    "repository's own proxmox lane. Diagnose from the run log; a" \
    "failure here is usually a substrate problem, not a client one." \
    "" \
    "One thing to rule out first: proxmox-deploy.sh clones" \
    "shakenfist/shakenfist unpinned, deliberately, so this lane also" \
    "runs against whatever shakenfist's default branch holds at mint" \
    "time. Check the run log's \"shakenfist checkout: <sha>\" line" \
    "before assuming Proxmox drifted.")"
export OUTAGE_LABEL OUTAGE_LABEL_DESCRIPTION OUTAGE_TITLE OUTAGE_SUBJECT OUTAGE_BODY

exec "${here}/report-ci-outage.sh" "${1:?mode required: failed or recovered}"

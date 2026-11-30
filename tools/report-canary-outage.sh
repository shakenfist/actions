#!/bin/bash

# Report, or retract, the post-merge canary's outage issue.
#
# Usage: report-canary-outage.sh <failed|recovered>
#
# A canary nobody looks at is not a canary. A failed run on main emails
# whoever pushed, which is easy to miss when the push was a merge; the
# issue puts it somewhere the whole fleet can see, because a broken
# actions@main is everyone's problem rather than the author's.
#
# tools/report-ci-outage.sh holds the mechanism, including why the
# retraction matters as much as the report; this file is the canary's
# prose and nothing else. It lives here rather than inline in
# canary.yml because the two reporters had drifted into two copies of
# the same gh commands, and because a step this size belongs in a
# script the tests can run.
#
# Expects GH_TOKEN, RUN_URL, SHA and GITHUB_REPOSITORY in the
# environment.

set -o errexit
set -o nounset
set -o pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

OUTAGE_LABEL='canary'
OUTAGE_LABEL_DESCRIPTION='Post-merge canary failure on main'
OUTAGE_TITLE='Post-merge canary failing on main'
OUTAGE_SUBJECT='The post-merge canary'
OUTAGE_BODY="$(printf '%s\n' \
    "The post-merge canary failed for ${SHA}." \
    "" \
    "Run: ${RUN_URL}" \
    "" \
    "actions@main is what every downstream project resolves" \
    "at runtime, so their CI is likely to be failing too" \
    "until this is fixed or reverted.")"
export OUTAGE_LABEL OUTAGE_LABEL_DESCRIPTION OUTAGE_TITLE OUTAGE_SUBJECT OUTAGE_BODY

exec "${here}/report-ci-outage.sh" "${1:?mode required: failed or recovered}"

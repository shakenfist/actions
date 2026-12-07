#!/bin/bash

# File, update, or retract a tracking issue for a CI lane's outage.
#
# Usage: report-ci-outage.sh <failed|recovered>
#
# Both halves must exist: an open issue carrying the label is the dedupe key,
# so a report never retracted turns the next outage into a comment on a title
# that already looks handled. The lane supplies its prose and label through
# OUTAGE_LABEL, OUTAGE_LABEL_DESCRIPTION (used only to create the label),
# OUTAGE_TITLE, OUTAGE_SUBJECT (a noun phrase for the retraction, such as "The
# post-merge canary") and OUTAGE_BODY; the workflow supplies GH_TOKEN,
# GITHUB_REPOSITORY, RUN_URL and SHA. Retraction closes every open issue with
# the label, matching on the label alone: a fix-tracking issue closes when the
# lane goes green, as a revert would make it, and can be reopened. docs/ci.md,
# "Post-merge lane -- canary.yml", has the rest.

set -o errexit
set -o nounset
set -o pipefail

mode="${1:?mode required: failed or recovered}"

: "${GITHUB_REPOSITORY:?GITHUB_REPOSITORY required}"
: "${RUN_URL:?RUN_URL required}"
: "${SHA:?SHA required}"
: "${OUTAGE_LABEL:?OUTAGE_LABEL required}"
: "${OUTAGE_TITLE:?OUTAGE_TITLE required}"
: "${OUTAGE_SUBJECT:?OUTAGE_SUBJECT required}"

open_reports() {
    # --limit 100 rather than 1: the failure path only ever needs the
    # first, but the retraction has to clear every one, including any
    # left over from before this script existed.
    #
    # A label that does not exist yet is not an error here -- gh issue
    # list exits 0 with no output, because the API filters on a label it
    # does not know and finds nothing -- so nothing below swallows a
    # failure to ask the question. It must not: a bad token or a rate
    # limit answering "no open reports" would leave a stale report
    # standing and the step green, which is the failure this whole
    # script exists to stop. errexit takes any real failure.
    gh issue list --repo "${GITHUB_REPOSITORY}" \
        --label "${OUTAGE_LABEL}" --state open --limit 100 --json number \
        --jq '.[].number'
}

case "${mode}" in
failed)
    : "${OUTAGE_BODY:?OUTAGE_BODY required}"

    # gh issue create fails outright if the label does not exist, so the
    # report would be lost at exactly the moment it is wanted. --force
    # makes this idempotent.
    gh label create "${OUTAGE_LABEL}" \
        --repo "${GITHUB_REPOSITORY}" \
        --description "${OUTAGE_LABEL_DESCRIPTION:-${OUTAGE_TITLE}}" \
        --color d73a4a --force

    # sed rather than head: head exits after the first line, and under
    # pipefail a gh still writing would make the pipeline 141 and
    # errexit abort the report. sed -n 1p reads to the end.
    existing="$(open_reports | sed -n 1p)"
    if [ -n "${existing}" ]; then
        echo "Commenting on existing ${OUTAGE_LABEL} issue #${existing}."
        gh issue comment "${existing}" --repo "${GITHUB_REPOSITORY}" \
            --body "${OUTAGE_BODY}"
    else
        echo "Filing a new ${OUTAGE_LABEL} issue."
        gh issue create --repo "${GITHUB_REPOSITORY}" \
            --title "${OUTAGE_TITLE}" \
            --label "${OUTAGE_LABEL}" \
            --body "${OUTAGE_BODY}"
    fi
    ;;
recovered)
    reports="$(open_reports)"
    if [ -z "${reports}" ]; then
        echo "No open ${OUTAGE_LABEL} issue to retract."
        exit 0
    fi

    # printf rather than a multi-line double-quoted string, for the
    # reason the failure bodies give: this file's indentation would
    # otherwise reach every continuation line, and four leading spaces
    # make GitHub-flavoured Markdown render the whole body as a code
    # block, so the run URL stops being a link.
    body="$(printf '%s\n' \
        "${OUTAGE_SUBJECT} passed for ${SHA}, so this report is out of date." \
        "" \
        "Run: ${RUN_URL}" \
        "" \
        "Closing it. An open report is also the dedupe key for the next" \
        "one, so leaving this here would file the next outage as a comment" \
        "on a title that already looks handled. If the lane breaks again a" \
        "fresh issue is filed; if this one was closed in error, reopen it.")"

    for number in ${reports}; do
        echo "Retracting ${OUTAGE_LABEL} issue #${number}."
        gh issue comment "${number}" --repo "${GITHUB_REPOSITORY}" --body "${body}"
        gh issue close "${number}" --repo "${GITHUB_REPOSITORY}"
    done
    ;;
*)
    echo "unknown mode '${mode}': expected failed or recovered" >&2
    exit 2
    ;;
esac

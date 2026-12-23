#!/bin/bash

# Post a review bundle that review-pr-with-claude staged in place of
# posting it, from a job holding a token that may write. Run by the
# publish-pr-review action, which sets:
#   $1 or BUNDLE_DIR   the downloaded bundle directory
#   EVENT_HEAD_SHA     the head sha the producing run carried; empty or
#                      unset is "unknown", exactly as an empty manifest
#                      head_sha is, so the two read the same way
#   GITHUB_REPOSITORY  the repository the bundle must name
#   GH_TOKEN           a token that may comment and review
#
# Exits 0 when the bundle was posted, when there was no bundle at all,
# and when the pull request already carries the comment this one
# repeats. Everything else exits non-zero having posted nothing, with
# the reason in the job summary: the bundle outlives the run as an
# artifact, so a refusal loses nothing but a post.

set -o errexit
set -o nounset
set -o pipefail

# GitHub refuses a comment body past 65,536 characters. This counts
# bytes, which is never fewer, so the bound holds for any encoding and
# errs towards refusing a body of mostly multi-byte characters that
# would have fitted. Nothing the reviewer renders comes close.
MAX_BODY_BYTES=65536

script_dir="$(cd "$(dirname "$0")" && pwd)"
mention_guard="${script_dir}/../review-pr-with-claude/live-mention.py"

bundle_dir="${1:-${BUNDLE_DIR:-}}"
repository="${GITHUB_REPOSITORY:-}"
event_head_sha="${EVENT_HEAD_SHA:-}"

# Write lines to the job's check summary, when running in Actions. The
# publisher's whole point is that the job which posts is not the job
# which produced, so every path it takes -- including the two silent
# ones -- says here which it was. A green run that posted nothing is
# the failure this replaces, and the summary is what tells them apart.
step_summary() {
    if [ -n "${GITHUB_STEP_SUMMARY:-}" ]; then
        printf '%s\n' "$@" >> "${GITHUB_STEP_SUMMARY}"
    fi
}

# Nothing to publish, which is the common case: most runs stage no
# bundle at all. Finishing green is deliberate -- a red run per bot
# commit, per already-reviewed pull request and per repository still
# posting inline is a list nobody can act on.
nothing_to_publish() {
    local detail="$*"

    echo "Nothing to publish: ${detail}"
    step_summary '### :robot: No review to publish' '' "${detail}"
    exit 0
}

# The bundle will not be posted, and nobody has been told anything.
refuse() {
    local detail="$*"

    echo "Refusing to publish: ${detail}" >&2
    step_summary '### :robot: Review bundle refused' '' "${detail}" '' \
        'Nothing was posted to the pull request. The bundle is still' \
        'attached to the run that produced it.'
    exit 1
}

manifest_field() {
    jq -r --arg field "$1" '.[$field] // "" | tostring' "${manifest}"
}

if [ -z "${bundle_dir}" ]; then
    nothing_to_publish 'No bundle directory was named, so no review was staged for this run.'
fi
if [ ! -d "${bundle_dir}" ]; then
    nothing_to_publish "No bundle was downloaded to ${bundle_dir}, so this run staged no review."
fi

manifest="${bundle_dir}/bundle.json"
if [ ! -f "${manifest}" ]; then
    nothing_to_publish "The bundle directory ${bundle_dir} holds no" \
        'bundle.json, so there is nothing to post.'
fi

if [ -z "${repository}" ]; then
    refuse 'GITHUB_REPOSITORY is not set, so there is no way to tell' \
        'which repository this bundle belongs to.'
fi
if ! jq -e . "${manifest}" > /dev/null 2>&1; then
    refuse "${manifest} is not readable JSON."
fi
# Every field below is read into a plain assignment, and this script
# runs under errexit: an array or a string here kills it on jq's own
# 'cannot index' error, with nothing in the summary saying which path
# the run took.
if ! jq -e 'type == "object"' "${manifest}" > /dev/null 2>&1; then
    refuse "${manifest} is JSON, but not an object, so it names no fields."
fi

schema=$(manifest_field schema)
kind=$(manifest_field kind)
manifest_repository=$(manifest_field repository)
pr_number=$(manifest_field pr_number)
head_sha=$(manifest_field head_sha)
body_file=$(manifest_field body_file)
marker=$(manifest_field marker)

if [ "${schema}" != "1" ]; then
    refuse "The bundle declares schema '${schema}', which this publisher does not know how to read."
fi
if [ "${kind}" != "review" ] && [ "${kind}" != "comment" ]; then
    refuse "The bundle declares kind '${kind}', which is neither 'review' nor 'comment'."
fi
if [ "${manifest_repository}" != "${repository}" ]; then
    refuse "The bundle names repository '${manifest_repository}'," \
        "but this run publishes to ${repository}."
fi
if ! [[ "${pr_number}" =~ ^[1-9][0-9]*$ ]]; then
    refuse "The bundle names pull request '${pr_number}'," \
        'which is not a pull request number.'
fi
# Both of these reach grep as a pattern, and grep -F reads a newline as
# a separator rather than as text: one value carrying a newline is
# several patterns, any one of which matching answers for the whole. A
# head sha of "<junk>\n<a real commit>" would otherwise satisfy the
# membership test below, and a marker likewise suppresses a comment it
# does not match. Constraining them here is what makes those two checks
# mean what they read as.
if [ -n "${head_sha}" ] && [[ ! "${head_sha}" =~ ^[0-9a-fA-F]{7,40}$ ]]; then
    refuse "The bundle names head sha '${head_sha}'," \
        'which is not the hexadecimal of a commit.'
fi
case "${marker}" in
    *$'\n'*)
        refuse 'The bundle names a marker carrying a newline,' \
            'which no single comment can hold.'
        ;;
esac

# The manifest names the body by a path, so the path is checked rather
# than trusted: a bundle is written by a workflow definition that comes
# from the contributor's branch on a fork pull request, and this job
# holds a token that may write. Resolving both ends and comparing them
# catches a symlink out of the bundle as well as a ../ in the name.
if [ -z "${body_file}" ]; then
    refuse 'The bundle names no body file.'
fi
bundle_root=$(realpath "${bundle_dir}")
body_path=$(realpath -m "${bundle_dir}/${body_file}")
case "${body_path}" in
    "${bundle_root}"/*) ;;
    *)
        refuse "The bundle's body file '${body_file}' resolves outside the bundle directory."
        ;;
esac
if [ ! -f "${body_path}" ]; then
    refuse "The bundle's body file '${body_file}' is not a file in the bundle."
fi

body_bytes=$(wc -c < "${body_path}")
if [ "${body_bytes}" -eq 0 ]; then
    refuse "The bundle's body file '${body_file}' is empty, so there is nothing to post."
fi
if [ "${body_bytes}" -gt "${MAX_BODY_BYTES}" ]; then
    refuse "The bundle's body is ${body_bytes} bytes, past the" \
        "${MAX_BODY_BYTES} GitHub accepts in a comment."
fi

# Every call below addresses the pull request by the repository this
# run publishes to, which the manifest has just been made to agree
# with. gh's own {owner}/{repo} placeholder is not used: this job
# checks nothing out, so there is no remote for gh to resolve it from.
pr_api="repos/${repository}/pulls/${pr_number}"
if ! current_head=$(gh api "${pr_api}" --jq '.head.sha'); then
    refuse "Pull request ${repository}#${pr_number} could not be read," \
        'so the bundle names nothing verifiable.'
fi

# Bind the bundle to the run that produced it. A head the pull request
# has never carried says the bundle was not written by a review of this
# pull request; a head that has merely moved on since is normal, because
# the review names the commit it read and that commit is still in the
# pull request. A bundle recording no head at all is bound by neither
# test, so it is only accepted when the producing run had no head
# either: a run triggered for a commit whose bundle names none did not
# write that bundle from a review of this pull request.
head_note=''
if [ -z "${head_sha}" ] && [ -n "${event_head_sha}" ]; then
    refuse 'The bundle records no head sha, but this run was triggered' \
        "for ${event_head_sha}, so nothing ties the bundle to" \
        "${repository}#${pr_number}."
elif [ -z "${head_sha}" ]; then
    echo 'The bundle records no head sha, so it is published without one.'
elif [ -n "${event_head_sha}" ] && [ "${head_sha}" != "${event_head_sha}" ]; then
    refuse "The bundle reviewed ${head_sha}, but this run was triggered for ${event_head_sha}."
else
    if ! pr_commits=$(gh api --paginate "${pr_api}/commits" --jq '.[].sha'); then
        refuse "The commits of ${repository}#${pr_number} could not be" \
            "read, so ${head_sha} cannot be placed in it."
    fi
    if ! grep -qxF -- "${head_sha}" <<< "${pr_commits}"; then
        refuse "The bundle reviewed ${head_sha}, which is not a commit" \
            "of ${repository}#${pr_number}."
    fi
    if [ "${head_sha}" != "${current_head}" ]; then
        echo "Warning: ${head_sha} is no longer the head of" \
            "${repository}#${pr_number} (now ${current_head})"
        head_note="This review reads ${head_sha}, which is in the pull \
request but is no longer its head (now ${current_head}). It is posted \
against the commit it read."
    fi
fi

# A guard on a property the renderer owns rather than a repair: every
# body path either breaks its mentions or fences the text carrying
# them, so a live mention here means a rendering path changed and wants
# a human. Posting it would notify whoever the mention names, from a
# body this job did not write.
guard_rc=0
guard_output=$(python3 -I "${mention_guard}" "${body_path}" 2>&1) || guard_rc=$?
if [ "${guard_rc}" -eq 1 ]; then
    refuse 'The body carries a mention GitHub would linkify,' \
        "so it was not posted: ${guard_output}"
elif [ "${guard_rc}" -ne 0 ]; then
    # Exit 2 is the guard failing to run -- an unreadable file, a
    # missing renderer, a python3 that is not there. Reporting that as
    # a live mention sends a maintainer looking for one that is not
    # there, in the path the comment above says wants a human.
    refuse "The mention guard could not run (exit ${guard_rc})," \
        "so the body was not checked: ${guard_output}"
fi

if [ "${kind}" = "review" ]; then
    # Publishing one run twice posts two reviews. The producing run's
    # already-reviewed gate cannot see this one, and the concurrency
    # group only serialises two publishes of the same run id: a
    # re-dispatch of the stub, a re-run of the publishing workflow and a
    # redelivered event each arrive as another run of it. Without a head
    # there is nothing to recognise a duplicate by, and the bindings
    # above have already refused that case unless the run had no head
    # either.
    #
    # The REST login carries a [bot] suffix that gh pr view's
    # author.login does not, so the two halves of this script spell the
    # same account differently on purpose.
    if [ -n "${head_sha}" ]; then
        if ! earlier_reviews=$(gh api "${pr_api}/reviews" --paginate \
                --jq '.[] | "\(.user.login) \(.commit_id)"'); then
            refuse "The reviews of ${repository}#${pr_number} could not be" \
                'read to check for an earlier copy.'
        fi
        # The logins are matched here rather than in the jq filter so
        # that each gh call stays one line, which is what the tests read
        # to tell a query from a post. A human's review of the same head
        # is not a duplicate of this one.
        if grep -qxF -- "github-actions[bot] ${head_sha}" \
                <<< "${earlier_reviews}" \
            || grep -qxF -- "shakenfist-bot ${head_sha}" \
                <<< "${earlier_reviews}"; then
            echo "Note: ${repository}#${pr_number} already carries a review of ${head_sha}"
            step_summary '### :robot: Review already published' '' \
                "${repository}#${pr_number} already carries a bot review of" \
                "${head_sha}, so the staged copy was not posted again."
            exit 0
        fi
    fi

    # The reviews endpoint rather than gh pr review, which stamps the
    # head as it is when the call runs. The already-reviewed gate in
    # review-pr-with-claude.sh selects bot reviews whose commit_id is
    # the head the next run reads, so a review stamped with a head
    # nothing has reviewed suppresses the review of that head. An
    # unknown head omits the field and lets GitHub default.
    if ! jq -n --arg commit_id "${head_sha}" --rawfile body "${body_path}" \
            '{event: "COMMENT", body: $body}
             + (if $commit_id == "" then {} else {commit_id: $commit_id} end)' \
            | gh api "${pr_api}/reviews" --method POST --input - --silent; then
        refuse "The review could not be posted to ${repository}#${pr_number}."
    fi
    echo "Posted the review to ${repository}#${pr_number}"
    step_summary '### :robot: Review published' '' \
        "The staged review was posted to ${repository}#${pr_number}," \
        "naming ${head_sha:-the current head}."
    if [ -n "${head_note}" ]; then
        step_summary '' "${head_note}"
    fi
    exit 0
fi

# A marker is how the producer's handler posts at most one copy of each
# explanation per pull request, and the reading half of that check has
# to happen here now that the job which reads is not the job which
# posts. A bundle carrying no marker is posted unconditionally, which
# is what the unparsed-review path has always done.
if [ -n "${marker}" ]; then
    # Best effort in the same way the producer's own check is: --json
    # comments returns a bounded page, so an old copy can fall out of
    # view on a long pull request and be posted twice. A query that
    # fails is not "no earlier copy", though -- it posts nothing and
    # exits non-zero, because treating a failure as absence posts the
    # explanation again on every retry.
    if ! earlier_comments=$(gh pr view "${pr_number}" --repo "${repository}" \
            --json comments --jq '.comments[] |
                select(
                    .author.login == "github-actions" or
                    .author.login == "shakenfist-bot"
                ) | .body'); then
        refuse "The comments of ${repository}#${pr_number} could not be" \
            'read to check for an earlier copy.'
    fi
    if grep -qF -- "${marker}" <<< "${earlier_comments}"; then
        echo "Note: ${repository}#${pr_number} already carries this comment, not posting it again"
        step_summary '### :robot: Review comment already posted' '' \
            "${repository}#${pr_number} already carries this explanation," \
            'so the staged copy was not posted again.'
        exit 0
    fi
fi

if ! gh pr comment "${pr_number}" --repo "${repository}" --body-file "${body_path}"; then
    refuse "The comment could not be posted to ${repository}#${pr_number}."
fi
echo "Posted the comment to ${repository}#${pr_number}"
step_summary '### :robot: Review comment published' '' \
    "The staged explanation was posted to ${repository}#${pr_number}."
if [ -n "${head_note}" ]; then
    step_summary '' "${head_note}"
fi

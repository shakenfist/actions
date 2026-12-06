#!/bin/bash

# Copyright 2019 Michael Still and contributors
#
# Run on the CI runner: stop the headroom probe on the primary, take the
# refusal census from Loki there (the only node with Loki), copy those and the
# suite's capacity waits back and print the summary. The label is free text,
# written verbatim, so a harvest reads the whole label file.
#
# NOTHING here may fail the job: an instrument that can fail the job changes
# what it measures. The one exception is the band verdict, a statement about
# the cloud, which tools/ci_headroom_verdict.sh owns and this execs at its foot.
#
# Keep all five census filter alternatives: the scheduler's refusal form lacks
# "schedule at stage", and the capacity guard's three messages sit below the
# stage layer, so dropping one undercounts silently. docs/consuming.md, "What
# the headroom summary measures", says why, and why the census is its own query.

primary="${1:-}"
ssh_user="${2:-debian}"
label="${3:-}"

# Loki refuses a query_range asking for more entries than its
# max_entries_limit_per_query, whose default is 5000. It gives no signal when
# it cuts a response off at that limit, so the number is handed to the report
# as well: a census holding exactly this many entries is reported as possibly
# truncated rather than as a complete count of the run's refusals.
census_limit=5000

# There is deliberately no `|= "Added event"` line filter on the census query
# below. That is the message eventlog.add_event_multi logs under, but pylogrus'
# JsonFormatter merges the caller's fields over the record last and one of them
# is `message`, so the shipped JSON's `message` is the event's own message and
# the string `Added event` never appears in the line. Such a filter matches
# nothing at all, and the empty census which results is reported honestly as
# "no schedule stage events at all" -- which reads like an idle cluster rather
# than a broken query. See tools/queue-wait-report.py's docstring in the
# shakenfist repository, which learned this the same way.

if [ -z "${primary}" ]; then
    echo "usage: $0 <primary> <ssh-user> [label]"
    echo "SKIPPING: no headroom series, census or capacity waits collected."
    exit 0
fi

ssh_opts=(-i /srv/github/id_ci -o StrictHostKeyChecking=no
          -o UserKnownHostsFile=/dev/null)

echo "=== Stopping the headroom probe and taking the refusal census ==="

# ssh does not preserve argv boundaries: it joins its command arguments with
# spaces into a single string and the remote login shell re-parses that. The
# label smoke-cluster.yml passes contains a space, so sent as-is only the
# topology would bind to "label" on the far side, and a label carrying $(...),
# a backtick or a semicolon would run on the primary instead of being written
# down. base64 output has nothing the second parse can act on, and unlike
# printf '%q' it does not assume the remote login shell is bash. Any argument
# added to this call needs the same treatment.
label_b64=$(printf '%s' "${label}" | base64 -w0 2>/dev/null || true)
if [ -n "${label}" ] && [ -z "${label_b64}" ]; then
    echo "WARNING: could not base64 the label, so it will not reach the"
    echo "bundle. The summary below still has it."
fi

ssh "${ssh_opts[@]}" "${ssh_user}@${primary}" \
    bash -s -- "${census_limit}" "${label_b64}" <<'REMOTE_EOF' || true
census_limit="$1"
label=$(printf '%s' "${2:-}" | base64 -d 2>/dev/null || true)

# Stop the poller. It may have already exited on its own --max-seconds cap, or
# never have started at all; both are fine and neither is an error here.
pid=$(cat /srv/ci/traces/headroom-probe.pid 2>/dev/null || true)
if [ -n "${pid}" ]; then
    kill "${pid}" 2>/dev/null || true
fi
pkill -f ci_headroom_probe.py 2>/dev/null || true

# Bound the census to the test window. headroom-start is written by
# ci_headroom_launch.sh; if it is missing or not a number, fall back to the
# same six hour window the bundle dump uses, which comfortably covers a run.
start=$(cat /srv/ci/traces/headroom-start 2>/dev/null || true)
case "${start}" in
    ''|*[!0-9]*) start=$(( $(date +%s) - 21600 )) ;;
esac
start_ns=$(( start * 1000000000 ))
end_ns=$(( $(date +%s) * 1000000000 ))

# The scheduler's two stage forms, then the capacity guard's three audit
# messages, as top-level alternatives. See the header for why each is here.
census_match='schedule (at stage|has no candidates at stage)'
census_match="${census_match}|instance placement denied"
census_match="${census_match}|placement admitted over namespace capacity claim"
census_match="${census_match}|placement recorded despite exceeding capacity guard"

# A census Loki refused is removed rather than kept. Without --fail-with-body
# a 4xx or 5xx body -- most likely the 400 for exceeding
# max_entries_limit_per_query, which census_limit is chosen to stay under --
# would be written here as if it were a census, pass the runner's non-empty
# test and reach the report, which could only call it unparseable. Removed,
# it is "no census was collected", which the runner side and the report
# already describe accurately. curl's stderr and Loki's body are printed
# first, because the reason Loki gave is the one thing a reader of the
# bundle cannot reconstruct afterwards.
#
# Text this script did not write goes through quote() on its way to the log.
# Everything printed here reaches the runner step's stdout, where GitHub reads
# any line beginning with "::" as a workflow command -- after trimming leading
# whitespace, so an indent alone would not stop it. A "| " in front of each
# line does, and also tells the forwarded text apart from this script's prose.
quote() {
    sed 's/^/    | /'
}
census=/srv/ci/traces/headroom-census.json
census_err=/srv/ci/traces/headroom-census.err
if ! curl -sS --fail-with-body -G http://localhost:3100/loki/api/v1/query_range \
        --data-urlencode "query={job=\"shakenfist\"} |~ \"${census_match}\"" \
        --data-urlencode "start=${start_ns}" \
        --data-urlencode "end=${end_ns}" \
        --data-urlencode "limit=${census_limit}" \
        --data-urlencode "direction=forward" \
        > "${census}" 2> "${census_err}"; then
    echo "The refusal census query failed, so no census is being kept."
    echo "curl said:"
    quote 2>/dev/null < "${census_err}" || true
    if [ -s "${census}" ]; then
        echo "Loki said:"
        head -c 4096 "${census}" 2>/dev/null | quote || true
        echo
    fi
    rm -f "${census}" 2>/dev/null || true
fi
rm -f "${census_err}" 2>/dev/null || true

# The label the runner passed us (topology plus stestr config) is not written
# anywhere on the primary today, so a later harvest over the bundle has to
# guess the topology from the artifact name -- and the "guests" bundle's name
# does not encode it, so the guess needs a lookup table that silently rots
# whenever the job matrix changes. Write it beside the series and census so it
# lands in the same "Gather logs" scp and the guess is no longer needed.
# Written only when there is something to write, so an absent file means
# unambiguously that no label was supplied rather than that one was empty.
if [ -n "${label}" ]; then
    printf '%s\n' "${label}" > /srv/ci/traces/headroom-label 2>/dev/null || true
fi

echo "Contents of /srv/ci/traces:"
ls -l /srv/ci/traces 2>/dev/null || true
if [ -f /srv/ci/traces/headroom.jsonl ]; then
    echo "Samples in the series: $(wc -l < /srv/ci/traces/headroom.jsonl)"
fi
if [ -s /srv/ci/traces/headroom-probe.log ]; then
    echo "Last lines of the probe log:"
    tail -n 20 /srv/ci/traces/headroom-probe.log 2>/dev/null | quote || true
fi
REMOTE_EOF

# All three files stay in /srv/ci/traces on the primary as well, because the
# workflow's "Gather logs" step already scp's that whole directory into the
# 90 day artifact bundle. These local copies exist only so the report can run
# here, on the runner, under stock python3.
workdir="${TMPDIR:-/tmp}/ci-headroom"
mkdir -p "${workdir}" || true
series="${workdir}/headroom.jsonl"
census="${workdir}/headroom-census.json"
waits="${workdir}/instance-waits.jsonl"
rm -f "${series}" "${census}" "${waits}" || true

scp "${ssh_opts[@]}" \
    "${ssh_user}@${primary}:/srv/ci/traces/headroom.jsonl" "${series}" || true
scp "${ssh_opts[@]}" \
    "${ssh_user}@${primary}:/srv/ci/traces/headroom-census.json" "${census}" \
    || true
# The suite writes this one only on its first wait, so on a run where nothing
# was refused there is no such file and this scp fails. That is the expected
# case, not an error -- as everywhere else here, it is tolerated, and unlike
# the two above its stderr is dropped rather than printed. A "No such file or
# directory" above a line saying everything is fine is worse than useless in a
# log this script exists to make readable. The cost is that a genuine ssh
# failure is silent on this file alone; the two scps above would still say so.
scp "${ssh_opts[@]}" \
    "${ssh_user}@${primary}:/srv/ci/traces/instance-waits.jsonl" "${waits}" \
    2>/dev/null || true

# A warning annotation for the paths where the instrument itself failed,
# as distinct from the cluster being healthy. These print prose to the log
# like every other path and still exit 0 -- nothing here may fail the job --
# but prose alone leaves a run that measured nothing indistinguishable from a
# healthy one anywhere outside this step's log, and the datasets fitted to
# this instrument would thin without anyone noticing. Kept to those paths on
# purpose: annotating outcomes that are usually fine, such as no capacity
# waits, would teach readers to ignore the annotation.
# tools/ci_headroom_verdict.sh carries the same title for the report's own
# failures.
withheld() {
    echo "::warning title=Headroom verdict withheld::$1"
}

# Say what is known about the waits file without the report's help. Used on
# every path where the report will not print the wait summary itself: it is
# an independent instrument, but ci_headroom_report.py requires --series, so
# it cannot be asked to summarise waits alone.
describe_waits() {
    if [ ! -s "${waits}" ]; then
        # Same reasoning as the census below, one step weaker. An absent file
        # is usually "the suite waited for nothing", which is the good
        # outcome -- but it is also what a component ref predating the wrapper
        # looks like, and what a run whose writes all failed looks like, since
        # the wrapper swallows every write error rather than failing the test
        # it is measuring. The three are not distinguishable from here, so
        # this says what is known and nothing more.
        echo "No capacity waits were recorded; either nothing was refused"
        echo "or the suite on this component ref does not write them."
    else
        # Never silence: a run that waited and says nothing reads exactly like
        # a run that never waited, which is the misleading direction.
        echo "Capacity waits recorded: $(wc -l < "${waits}"), but they are"
        echo "not summarised here. The raw trace is in the bundle as"
        echo "traces/instance-waits.jsonl."
    fi
}

report="${GITHUB_WORKSPACE:-}/shakenfist/tools/ci_headroom_report.py"
if [ ! -f "${report}" ]; then
    # The probe and the report arrived in shakenfist in the same commit, so a
    # checkout with neither is a component ref predating the instrument: a
    # known absence, which ci_headroom_launch.sh also treats as an expected
    # skip, and which an annotation on every run could not make actionable.
    # A checkout with the probe but not the report is the instrument broken
    # -- a rename, say, or a partial revert -- and is withheld like any other
    # failure.
    if [ -f "$(dirname "${report}")/ci_headroom_probe.py" ]; then
        withheld "ci_headroom_report.py is not in the shakenfist checkout, although the probe is, so this run has no headroom summary or verdict."
        echo "${report} is not in this checkout, although the probe beside"
        echo "it is, so there is nothing to report with on a ref that should"
        echo "have it."
    else
        echo "Neither ${report} nor the probe is in this checkout, so there is"
        echo "nothing to report with. That is expected on a component ref"
        echo "predating the headroom probe."
    fi
    echo "The raw series and census are still in the bundle."
    describe_waits
    exit 0
fi

if [ ! -s "${series}" ]; then
    withheld "No headroom series was collected from the primary, so this run measured nothing. The probe did not start or did not write. On a run that failed before its tests, that is a consequence of the failure rather than a cause."
    echo "No headroom series was collected from ${primary}, so there is"
    echo "nothing to summarise."
    # A run whose probe never started can still have waited out refusals, and
    # is arguably the run those waits matter most on, so do not leave without
    # saying so.
    describe_waits
    exit 0
fi

report_args=(--series "${series}")

# The report is taken from the triggering component ref, which may predate
# --census-limit even where it is new enough to have the tool at all. The
# report treats an unknown argument as a usage error and exits 0 without
# printing anything, so an unconditional flag would silently cost the whole
# summary on those refs.
if grep -q -- '--census-limit' "${report}" 2>/dev/null; then
    report_args+=(--census-limit "${census_limit}")
fi
if [ -s "${census}" ]; then
    report_args+=(--census "${census}")
else
    # Deliberately not passed as an empty census: a report that printed zero
    # refusals when log shipping was simply broken is the dangerous reading.
    # The query returns JSON whenever Loki answers at all, even with no
    # matches, so an absent census is always the census failing.
    # Not withheld(): the verdict is computed from the series and still
    # stands, so this is titled for what is actually missing.
    echo "::warning title=Refusal census not collected::The summary has no refusal counts. The census query or its copy back to the runner failed, and the log above says which."
    echo "No refusal census was collected; the summary will say so."
fi
# Guarded like --census-limit above, and for the same reason: the report
# comes from the triggering component ref and may predate --waits. The else
# covers both remaining cases -- no waits, and waits this report cannot read
# -- because a waits file that produces no output at all is indistinguishable
# from a run where nothing was ever refused. The flag is spelled --waits in
# ci_headroom_report.py as of shakenfist a7217a7f2, and a future rename would
# land in the else and be reported rather than silently doing nothing.
if [ -s "${waits}" ] && grep -q -- '--waits' "${report}" 2>/dev/null; then
    report_args+=(--waits "${waits}")
else
    describe_waits
fi
if [ -n "${label}" ]; then
    report_args+=(--label "${label}")
fi

echo
echo "=== Headroom summary ==="

# The contract for what may fail this job lives in ci_headroom_verdict.sh,
# beside the code that implements it, so there is one place to read rather
# than a rule here and a mechanism there. exec, so its status is this
# script's status with nothing in between to get it wrong.
#
# The guard is defence in depth rather than a case that can arise: the two
# files ship in the same checkout at the same ref, unlike the report, which
# comes from shakenfist's. But a script whose whole promise is that it cannot
# fail a job for instrument reasons should not fail one because it could not
# find itself.
verdict="$(dirname "$0")/ci_headroom_verdict.sh"
if [ ! -f "${verdict}" ]; then
    withheld "ci_headroom_verdict.sh is not beside ci_headroom_collect.sh, so the summary is printed without a verdict."
    echo "${verdict} is not in this checkout, so the headroom summary is"
    echo "being printed without a verdict. Nothing can fail this job."
    python3 "${report}" "${report_args[@]}" || true
    exit 0
fi

exec bash "${verdict}" "${report}" "${report_args[@]}"

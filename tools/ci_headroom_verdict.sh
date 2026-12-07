#!/bin/bash

# Copyright 2019 Michael Still and contributors
#
# Run the headroom report and decide whether its verdict may fail the job. It
# is the one part of the instrument that can, so it is kept free of ssh, scp
# and Loki for tests/test_ci_headroom_verdict.py to drive.
#
# Only status 3, a band violation, may fail the job. Any other non-zero status
# is the instrument failing, not the cloud, and is logged and let go: an
# instrument which can fail the job changes what it measures. Both guards fail
# towards not gating. The report must name BAND_VIOLATION_EXIT in its source
# before its 3 is believed, since a report from an older component ref need
# not mean a band violation by it; a rename on either side stops the gate
# loudly. CI_HEADROOM_GATE arms the gate: unset, empty or a negative is off,
# and anything else, a typo included, gates. docs/consuming.md, "The headroom
# gate can fail a Mode 1 job", has the rest.

report="${1:-}"
if [ -z "${report}" ]; then
    echo "usage: $0 <path to ci_headroom_report.py> [report arguments...]" >&2
    exit 64
fi
shift

band_violation_status=3
band_violation_sentinel='BAND_VIOLATION_EXIT'

status=0
python3 "${report}" "$@" || status=$?

if [ "${status}" -eq 0 ]; then
    exit 0
fi

# Every path below that declines to gate because the report failed is the
# instrument failing rather than the cloud being healthy, so it gets a
# warning annotation as well as the log prose. Without one, a run whose
# verdict was withheld renders exactly like a run whose verdict was clean,
# and a gate that has quietly stopped gating -- the version-skew guard below
# firing on every run after a rename, say -- has nowhere to show up but
# inside step logs nobody opens on a green job. The off switch further down
# deliberately has no annotation of its own: the report already annotates
# every band violation, armed or not, and an unarmed gate is the normal state
# for most callers rather than anything having gone wrong.
not_the_cloud() {
    echo "::warning title=Headroom verdict withheld::$1 The instrument failed rather than measured, so this run has no headroom verdict. See this step's log."
    echo
    echo "$1"
    echo "It is being read as the report failing rather than as a statement"
    echo "about the cloud, so it is not failing this job. The raw series and"
    echo "census are still in the bundle."
}

if [ "${status}" -ne "${band_violation_status}" ]; then
    not_the_cloud "The headroom report exited ${status}, which is not the band violation status (${band_violation_status})."
    exit 0
fi

if ! grep -q -- "${band_violation_sentinel}" "${report}" 2>/dev/null; then
    not_the_cloud "The headroom report exited ${band_violation_status}, but its source does not mention ${band_violation_sentinel}, so it does not implement the band violation contract."
    exit 0
fi

case "${CI_HEADROOM_GATE:-false}" in
    0|false|False|FALSE|no|No|NO|off|Off|OFF)
        echo
        echo "The headroom verdict above is a band violation, but the gate is"
        echo "switched off for this run (CI_HEADROOM_GATE=${CI_HEADROOM_GATE})."
        echo "The verdict stands and is worth acting on; it is simply not"
        echo "failing this job."
        exit 0
        ;;
esac

# The annotation renders at the top of the run summary. Without it a reader
# sees only a failed step whose name is entirely about collection, and has to
# open it and scroll past the series, the census and the whole report to find
# out that this is a sizing verdict -- which is the opposite of the point.
echo "::error title=Cluster headroom outside the CI sizing band::Not a test failure. The cluster this suite ran on was the wrong size. See the headroom summary in this step's log."
echo
echo "The headroom verdict above has failed this job. This is not a test"
echo "failure: the tests are whatever the log above says they are. It says"
echo "the cluster they ran on sat outside the band CI sizing is held to,"
echo "which is a sizing question rather than a change under review. The"
echo "verdict says which bound was crossed and by how much."
exit "${band_violation_status}"

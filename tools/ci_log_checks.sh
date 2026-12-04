#!/bin/bash

# The syslog files to inspect. Overridable only so the checks can be run
# against a captured fixture off a cluster primary -- see
# tests/test_ci_log_checks.py, which is the only exercise this script gets
# before a canary run. CI sets neither and gets the real paths.
#
# The override names are prefixed because a bare SYSLOG is generic enough
# to be exported by a wrapper, a profile or a runner environment for its
# own reasons, and this gate would then read whatever file that chose
# while still reporting a length and a clean run. Nothing in this
# repository exports either name; the prefix is what keeps it that way.
SYSLOG="${CI_LOG_CHECKS_SYSLOG:-/var/log/syslog}"
SYSLOG_PREV="${CI_LOG_CHECKS_SYSLOG_PREV:-/var/log/syslog.1}"

failures=0

echo
echo "Running log checks for branch ${1} and job ${2}."
echo
for target in "${SYSLOG}" "${SYSLOG_PREV}"; do
    if [ ! -e "${target}" ]; then
        echo "MISSING: ${target} does not exist."
    else
        echo "LENGTH: ${target} is $(wc -l < "${target}") lines long."
    fi
done

if [ -e "${SYSLOG}" ]; then
    etcd_conns_a=$(grep -c "Building new etcd connection" "${SYSLOG}" || true)
    sigterms_a=$(grep -c "Sent SIGTERM to " "${SYSLOG}" || true)
else
    etcd_conns_a=0
    sigterms_a=0
fi

if [ -e "${SYSLOG_PREV}" ]; then
    etcd_conns_b=$(grep -c "Building new etcd connection" "${SYSLOG_PREV}" || true)
    sigterms_b=$(grep -c "Sent SIGTERM to " "${SYSLOG_PREV}" || true)
else
    etcd_conns_b=0
    sigterms_b=0
fi

echo
echo "etcd connections: ${etcd_conns_a} from syslog, ${etcd_conns_b} from syslog.1"
etcd_conns=$(( ${etcd_conns_a} + ${etcd_conns_b} ))
echo "This CI run created ${etcd_conns} etcd connections."
if [ ${etcd_conns} -gt 5000 ]; then
    echo "FAILURE: Too many etcd clients!"
    failures=$(( ${failures} + 1 ))
fi

echo
echo "sigterms: ${sigterms_a} from syslog, ${sigterms_b} from syslog.1"
sigterms=$(( ${sigterms_a} + ${sigterms_b} ))
echo "This CI run sent ${sigterms} SIGTERM signals while shutting down."
if [ ${sigterms} -gt 50 ]; then
    echo "FAILURE: Too many SIGTERMs sent!"
    failures=$(( ${failures} + 1 ))
fi

# NOTE(mikal): online upgrades are forbidden in these fresh install
# tests.
echo
FORBIDDEN=("Traceback (most recent call last):"
           "ERROR gunicorn"
           "Extra vxlan present"
           "Fork support is only compatible with the epoll1 and poll polling strategies"
           "not using configured address"
           "Dumping thread traces"
           "because it is leased to"
           "Received a GOAWAY with error code ENHANCE_YOUR_CALM"
           "ConnectionFailedError"
           "invalid JWT in Authorization header"
           "Libvirt Error: XML error"
           "cluster wide cleanup daemon is deleting this IPAM as leaked"
           "Cleaning up leaked vxlan"
           "invalid salt"
           "unable to execute QEMU command"
           "bad argument type for built-in operation"
           "libvirt: QEMU Driver error : unsupported configuration"
           "unsupported configuration: disk type of 'vdc' does not support ejectable media"
           "architectural violation"
           "unhandled instance definition error")

if [ $(echo "${1}" | grep -c "v0.7" || true) -lt 1 ]; then
    echo "INFO: Including forbidden strings for v0.8 onwards."
    FORBIDDEN+=('apparmor="DENIED"')
    FORBIDDEN+=("Ignoring malformed cache entry")
    FORBIDDEN+=("WORKER TIMEOUT")
    FORBIDDEN+=("Repeated failures to add address to device")
    FORBIDDEN+=("Lock held by missing process on this node")
    FORBIDDEN+=("Cannot record event, no configured server")
    FORBIDDEN+=("Cannot communicate with etcd, no configured server")
    FORBIDDEN+=("Recreating not okay network on hypervisor")
    FORBIDDEN+=("Failed to change thread name")

    # grpc specific
    FORBIDDEN+=("segfault")
    FORBIDDEN+=("*** Check failure stack trace: ***")
    FORBIDDEN+=("Unhandled gRPC call failure")

    # systemd errors
    FORBIDDEN+=("State 'stop-sigterm' timed out. Killing.")
    FORBIDDEN+=("Main process exited, code=exited")
fi

if [ $(echo "${2}" | grep -c "upgrade" || true) -lt 1 ]; then
    echo "INFO: Including forbidden strings for non-upgrade jobs."
    FORBIDDEN+=("online upgrade")
fi

IFS=""
for forbid in ${FORBIDDEN[*]}
do
    echo "    Check for >>${forbid}<< in logs."

    for target in "${SYSLOG}" "${SYSLOG_PREV}"; do
        if [ ! -e "${target}" ]; then
            continue
        fi

        count=$(grep -c -i "$forbid" "${target}" || true)
        if [ ${count} -gt 0 ]
        then
            echo "FAILURE: Forbidden string found in ${target} ${count} times."
            grep -nH -i "$forbid" "${target}" | head -20
            failures=$(( $failures + 1))
        fi
    done
done

# Forbidden once stable, which we currently define as after the first 1,000
# lines of the syslog file.
#
# NOT_READY_MSG is hoisted because the carve-out below has to compare
# against it: a second literal copy would silently stop matching the moment
# either copy was edited, leaving a red check with a non-obvious cause.
NOT_READY_MSG="API query for node told node not ready"
FORBIDDEN_ONCE_STABLE=("ERROR sf"
                       "Failed to send event with gRPC"
                       "Unknown server error while sending multi event with gRPC"
                       "not committing online upgrade"
                       "Cluster not yet stable"
                       "StatusCode.UNAVAILABLE"
                       "Failed with result 'exit-code'."
                       "${NOT_READY_MSG}"
                       "Not processing queues as dependencies are unhealthy")
# Some once-stable strings are expected in one narrow context. The node
# resource health tests (issue 5089) deliberately drive a node into the
# 'error' state and assert placement on it is refused, which logs "API query
# for node told node not ready" with node_state "error". Entries for that
# message whose node_state is error are dropped; any other node_state, or no
# node_state, still counts. Keep in step with ci_log_checks_loki.sh.
#
# The rendering the regex relies on was checked rather than assumed, by
# emitting the real record through shakenfist_utilities.logs.JsonFormatter
# (the formatter the daemons' SysLogHandler carries, so syslog gets the same
# bytes Loki does). A line reads:
#
#     {..., "level": "INFO", "message": "API query for node told node not
#      ready", ..., "extra": {"node_state": "error", "degraded_daemons":
#      ["sf-queues"]}, ...}
#
# so the key and value are JSON double-quoted and json.dumps' ": " separator
# is what the optional space in the pattern allows for. Two consequences
# worth knowing.
#
# First, no other once-stable pattern can re-flag the exempted line and
# defeat the carve-out. The one that could in principle is "ERROR sf", and
# it cannot for a structural reason rather than a contingent one: it is a
# flat-text pattern from the days of "LEVEL message" syslog lines, and in a
# JSON-rendered line the level and the logger name are never adjacent
# (`"level": "ERROR", "logger_name": "sf/..."` holds no literal "ERROR sf").
# So the level this event is logged at does not matter here, and nothing in
# this repository pins it -- that is eventlog.add_event_multi's choice, in
# the shakenfist repository. test_error_level_line_is_still_exempt pins the
# property that matters: the exempted line stays clean even rendered at
# ERROR. If "ERROR sf" is ever restructured to match parsed fields the way
# the Loki script's level_msg_query does, that test is what fails.
#
# That structural argument is this script's alone, and does not carry over
# to ci_log_checks_loki.sh: there the same pattern is already field-parsed
# (level == "ERROR" and message containing "sf"), so what keeps it off the
# exempted entry is only that this message holds no "sf" substring.
# NotReadySiblingPatternTest in tests/test_ci_log_checks_loki.py pins that,
# because it is a property of a string chosen in the shakenfist repository.
#
# Second, the filter is line-wide where the Loki one tests the parsed field,
# so a line that ever carried two nodes' states would be exempted here and
# counted there; no caller does that today -- the extras come from a single
# Node.
once_stable_matches() {
    local forbid="${1}"
    local matches
    matches=$(tail -n +1000 "${SYSLOG}" | grep -n -i "${forbid}" || true)
    if [ "${forbid}" = "${NOT_READY_MSG}" ]; then
        matches=$(printf '%s\n' "${matches}" \
                  | grep -v -E '"node_state": ?"error"' || true)
    fi
    printf '%s' "${matches}"
}

IFS=""
for forbid in ${FORBIDDEN_ONCE_STABLE[*]}
do
    echo "    Check for >>${forbid}<< in stable logs."

    matches=$(once_stable_matches "${forbid}")
    count=0
    if [ -n "${matches}" ]; then
        count=$(printf '%s\n' "${matches}" | wc -l)
    fi
    if [ ${count} -gt 0 ]
    then
        echo "FAILURE: Forbidden once stable string found ${count} times."
        printf '%s\n' "${matches}" | head -20
        failures=$(( $failures + 1))
    fi
done

echo
if [ $failures -gt 0 ]; then
    echo "...${failures} failures detected."
    exit 1
fi

# Just a warning for now, likely to get promoted to a failure later...
failures=0
WARNING=("Waiting to acquire lock"
         "Transaction failure"
         "Lock refreshers should not be used under gunicorn")

IFS=""
for forbid in ${WARNING[*]}
do
    echo "    Check for >>${forbid}<< in logs."
    count=$(grep -c -i "$forbid" "${SYSLOG}" || true)
    if [ ${count} -gt 0 ]
    then
        echo "WARNING: Undesirable string found in logs ${count} times."
        grep -nH -i "$forbid" "${SYSLOG}" | head -20
        failures=$(( $failures + 1))
    fi
done

echo
if [ $failures -gt 0 ]; then
    echo "...${failures} warnings detected."
fi

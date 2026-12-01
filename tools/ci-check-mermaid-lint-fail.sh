#!/bin/bash
#
# Prove that tools/mermaid-lint.sh still reports a diagram that does
# not parse, and still reports it usefully.
#
# tests/test_mermaid_lint.py stubs docker, because a suite with no
# docker cannot do otherwise. That leaves everything downstream of the
# `docker run` unverified by the suite: the --entrypoint override, the
# hardcoded mmdc path, -p /puppeteer-config.json, chromium under
# -u $(id -u):$(id -g) with no matching passwd entry inside the image,
# --network none, the files.txt loop, the per-file timeout and the sed
# that trims the stack trace. The lane's first step reaches all of it
# on a diagram that renders. This reaches it on one that does not,
# which is the half that cannot be inferred from a green run
# (shakenfist/actions#281).
#
# The fixture is named on the command line rather than found by the
# tree walk, which skips it (tools/mermaid-lint-exclude); a named file
# is linted whatever that file says.
#
# Usage: tools/ci-check-mermaid-lint-fail.sh [fixture]

set -uo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
repo_root="$(cd "${here}/.." && pwd)"
fixture="${1:-tests/fixtures/mermaid/broken.md}"

cd "${repo_root}"

if [ ! -f "${fixture}" ]; then
    echo "ci-check-mermaid-lint-fail: no such fixture: ${fixture}" >&2
    exit 1
fi

output=$(mktemp)
trap 'rm -f "${output}"' EXIT

# set -e is off around this on purpose: a non-zero status is the
# expected result, and the whole check is about which non-zero.
rc=0
"${here}/mermaid-lint.sh" "${fixture}" > "${output}" 2>&1 || rc=$?

echo "--- mermaid-lint.sh ${fixture} (exit ${rc}) ---"
cat "${output}"
echo "--- end ---"

# "FAIL: <what>", which is the shape the fleet's hand-rolled shell
# runners use (instar's tools/ci/test-*.sh share the same helper) and
# which $HOME/bin/mutation-check reads a failing case name out of. So a
# mutant that breaks one of these checks can name the check it expects
# to be caught by.
failures=0
fail() {
    echo "FAIL: $1" >&2
    failures=$((failures + 1))
}

# 1 is the lint saying "this diagram does not parse". Anything else is
# a different event wearing the same red: 125 is a docker that could
# not pull or start the image, 126/127 a missing binary, 2 a usage
# error from the script itself. A check that accepted any non-zero
# would pass on a day the image had been deleted from the registry,
# which is the day it most needs to fail.
if [ "${rc}" -ne 1 ]; then
    fail "expected exit 1 from the renderer, got ${rc};" \
        "a 125 is docker failing to start the image, not a diagram failing to parse"
fi

# The file is named, and named as FAILed. The script's characteristic
# regression is reporting "ok" for a file the renderer never read, so
# the positive form is asserted rather than the absence of "ok".
if ! grep -qF "FAIL  ${fixture}" "${output}"; then
    fail "the output does not contain 'FAIL  ${fixture}'"
fi
if grep -qF "ok    ${fixture}" "${output}"; then
    fail "the broken fixture was reported ok"
fi

# mmdc's own verdict reached the log. Without this the check would
# pass on a container that failed for any reason at all before mmdc
# ran -- the per-file timeout firing, for instance, which the script
# reports with its own line.
if ! grep -q 'Parse error' "${output}"; then
    fail "mmdc's parse error is not in the output"
fi

# The trim worked. sed cuts from the first line mentioning
# mermaidcli/node_modules to the end, so the puppeteer stack trace
# through mermaid.js -- which says nothing about the diagram -- is
# gone and the parse error and its caret are what is left.
if grep -q 'mermaidcli/node_modules' "${output}"; then
    fail "the puppeteer stack trace was not trimmed"
fi
if ! grep -q '^      | -*\^' "${output}"; then
    fail "the caret line under the parse error is missing or no longer aligned"
fi

# Every line carrying container output begins with a non-blank
# character. These lines hold repository content -- mmdc quotes the
# offending diagram source -- and the Actions runner strips leading
# whitespace before matching a workflow command, so a diagram line
# reading "::error::" or "::stop-commands::" would be executed rather
# than shown. The "      | " prefix is what makes that unreachable,
# so it is checked here rather than trusted.
if grep -qE '^[[:space:]]*::' "${output}"; then
    fail "a line in the output could be read as a workflow command"
fi

if [ "${failures}" -ne 0 ]; then
    echo "ci-check-mermaid-lint-fail: ${failures} check(s) failed" >&2
    exit 1
fi

echo "ci-check-mermaid-lint-fail: the renderer reported the broken diagram, trimmed"

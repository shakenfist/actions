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

# "FAIL: <what>", which is the shape the fleet's hand-rolled shell
# runners use (instar's tools/ci/test-*.sh share the same helper) and
# which $HOME/bin/mutation-check reads a failing case name out of. So a
# mutant that breaks one of these checks can name the check it expects
# to be caught by.
#
# "$*", not "$1": the calls below pass an explanation as a second
# argument, and that explanation is the part a reader needs.
failures=0
fail() {
    echo "FAIL: $*" >&2
    failures=$((failures + 1))
}

# The workflow-command check comes BEFORE the output is echoed, because
# echoing is what would execute an injected line. These lines hold
# repository content -- mmdc quotes the offending diagram source -- and
# the Actions runner strips leading whitespace before matching a
# workflow command, so a diagram line reading "::error::" or
# "::stop-commands::" would be acted on rather than shown. The
# "      | " prefix mermaid-lint.sh writes is what makes that
# unreachable; checked here rather than trusted, and checked first so
# the check prevents what it tests for rather than merely reporting it
# afterwards.
if grep -qE '^[[:space:]]*::' "${output}"; then
    fail "a line in the output could be read as a workflow command"
fi

# And the echo itself is fenced, so that it is safe even on the run
# where the check above has just failed -- which is the run where the
# output is known to carry something that looks like a command.
# ::stop-commands:: makes the runner treat everything up to its
# matching token as plain text, and the token is per-run so a diagram
# cannot contain the line that ends the fence. Outside Actions these
# two lines are just text.
#
# `awk 1` rather than `cat`, so that the resume token always starts a
# line of its own. mmdc's last line need not end in a newline and GNU
# sed preserves a missing one, so mermaid-lint.sh can hand this file
# output whose final line is unterminated -- and `cat` would then
# concatenate "::<fence>::" onto it, where the runner never matches it
# and workflow commands stay suppressed for the rest of the job. awk
# prints each record with its output record separator, which adds the
# missing newline and adds nothing when it is already there.
fence="mermaid-lint-$$-${RANDOM}${RANDOM}"
echo "--- mermaid-lint.sh ${fixture} (exit ${rc}) ---"
echo "::stop-commands::${fence}"
awk 1 "${output}"
echo "::${fence}::"
echo "--- end ---"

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
#
# This and the caret check below are the two assertions coupled to
# mermaid's own output wording, so their messages say so: a Renovate
# bump of the image pin can reword a parse error or re-render a caret,
# and a reader whose pull request did not touch the renderer needs to
# be sent here rather than to their diagram.
if ! grep -q 'Parse error' "${output}"; then
    fail "mmdc's parse error is not in the output;" \
        "if the mermaid-cli pin has just been bumped, the renderer may" \
        "have reworded it -- check the output above and update this file"
fi

# The trim worked. sed cuts from the first line mentioning
# mermaidcli/node_modules to the end, so the puppeteer stack trace
# through mermaid.js -- which says nothing about the diagram -- is
# gone and the parse error and its caret are what is left.
if grep -q 'mermaidcli/node_modules' "${output}"; then
    fail "the puppeteer stack trace was not trimmed"
fi
if ! grep -q '^      | -*\^' "${output}"; then
    fail "the caret line under the parse error is missing or no longer aligned;" \
        "a mermaid-cli bump can change how the caret is rendered, in which" \
        "case this file is the thing to update"
fi

if [ "${failures}" -ne 0 ]; then
    echo "ci-check-mermaid-lint-fail: ${failures} check(s) failed" >&2
    exit 1
fi

echo "ci-check-mermaid-lint-fail: the renderer reported the broken diagram, trimmed"

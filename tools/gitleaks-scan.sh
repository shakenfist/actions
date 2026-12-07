#!/bin/bash

# Scan this repository's git history for leaked credentials: every commit
# reachable from HEAD, against .gitleaks.toml -- on a pull request, all of main
# plus the branch, where the default of every ref would scan every branch in
# the clone. Runs from anywhere in the working tree; needs a full clone.
#
#   tools/gitleaks-scan.sh [--gitleaks PATH]
#
# A positive control runs first and matters more: two credentials planted in a
# scratch directory must both be reported, because a detector that reports
# nothing is indistinguishable from a broken one, and the allowlist in
# .gitleaks.toml could grow until it forgives everything. See docs/ci.md,
# "Running the checks locally".

set -e

GITLEAKS=gitleaks
while [ $# -gt 0 ]; do
    case "$1" in
        --gitleaks)
            if [ -z "$2" ]; then
                echo "--gitleaks needs a path."
                exit 1
            fi
            GITLEAKS="$2"
            shift 2
            ;;
        *)
            # Refuse rather than ignore. A silently discarded flag would
            # leave the caller believing they had changed the scan.
            echo "Unrecognised argument: $1"
            echo "Usage: tools/gitleaks-scan.sh [--gitleaks PATH]"
            exit 1
            ;;
    esac
done

if ! command -v "$GITLEAKS" >/dev/null 2>&1 && [ ! -x "$GITLEAKS" ]; then
    echo "gitleaks not found. Install it, or pass --gitleaks PATH."
    exit 1
fi

echo "Using $("$GITLEAKS" version) from $GITLEAKS"

if [ "$(git rev-parse --is-shallow-repository)" = "true" ]; then
    echo "This is a shallow clone, so most of history cannot be scanned."
    echo "Check out with fetch-depth: 0."
    exit 1
fi

# .gitleaks.toml is named relative to the working directory, so running
# from a subdirectory -- the obvious thing to do when reproducing a CI
# failure -- would simply not find it.
cd "$(git rev-parse --show-toplevel)"

# The positive control. Both credentials are generated here rather than
# written into this file, because a literal one would be found by the
# scan below -- correctly, since a credential in a committed file is
# exactly what we are looking for.
CONTROL=$(mktemp -d)
trap 'rm -rf "$CONTROL"' EXIT

body=$(tr -dc 'A-Za-z0-9' </dev/urandom | head -c 36)
printf 'GITHUB_TOKEN = "ghp_%s"\n' "$body" > "$CONTROL/planted.py"
ssh-keygen -q -t rsa -b 2048 -N '' -C control@example.com \
    -f "$CONTROL/id_rsa"

# `detect` rather than the newer `gitleaks dir` / `gitleaks git`
# subcommands. Upstream deprecated detect in 8.19, but Debian 13 -- the
# first Debian release to package gitleaks, and where the CI job installs
# it from -- ships 8.16.0, where the newer subcommands do not exist. The
# Debian build does not stamp a version either ("gitleaks
# version" prints "version is set by build process"), so pinning the apt
# install is not a workable alternative. Revisit if this ever fetches an
# upstream release instead.
echo
echo "Positive control: two credentials planted in a scratch directory."
set +e
"$GITLEAKS" detect --source "$CONTROL" --config .gitleaks.toml --no-git \
    --redact --no-banner --report-path "$CONTROL/report.json" \
    --report-format json
control_status=$?
set -e

found=$(python3 -c "
import json

with open('$CONTROL/report.json') as f:
    print(' '.join(sorted({x['RuleID'] for x in json.load(f)})), end='')
")

for rule in github-pat private-key; do
    case " $found " in
        *" $rule "*) ;;
        *)
            echo
            echo "The positive control failed: gitleaks did not report the"
            echo "$rule rule against a credential planted for it to find."
            echo "Rules which did fire: ${found:-none}."
            echo
            echo "Do not trust a clean scan until this passes. Check the"
            echo "allowlist in .gitleaks.toml -- an allowlist wide enough"
            echo "to swallow the control is wide enough to swallow a real"
            echo "credential."
            exit 1
            ;;
    esac
done

if [ $control_status -eq 0 ]; then
    echo "The positive control did not set a failure exit code."
    exit 1
fi

echo "Positive control passed: both planted credentials were reported."
echo

# The real scan.
echo "Scanning every commit reachable from HEAD."
"$GITLEAKS" detect --source . --config .gitleaks.toml --log-opts="HEAD" \
    --redact --no-banner

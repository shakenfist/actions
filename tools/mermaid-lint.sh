#!/bin/bash
#
# Render the repository's mermaid diagrams; fail on any that does not parse:
#   tools/mermaid-lint.sh            # every tracked markdown file
#   tools/mermaid-lint.sh a.md b.md  # just these
#
# This is the checker itself, the fleet's only copy: the mermaid-lint action
# runs it via github.action_path and adopters' wrappers exec it from a clone,
# so an edit here changes the lint for every repository at once.
#
# It lints the checkout it is invoked from (git rev-parse --show-toplevel),
# and tools/mermaid-lint-exclude resolves against that. Do not cd before
# invoking it: a named file is resolved against the caller's directory. It
# renders in the upstream mermaid-cli container because a DOM-free parse()
# fails on flowchart and stateDiagram-v2, the commonest types here; see
# docs/actions.md, "mermaid-lint".

set -euo pipefail

# Pinned deliberately, by digest as well as by tag: a tag is mutable
# and this runs a third-party container on a runner with a docker
# daemon. The tag is for a human reading this; the digest is what
# actually pins.
#
# These two lines are read by the custom regex manager in
# renovate.json, which is how the pin moves now -- Renovate's stock
# managers do not read a docker reference out of a shell script, so
# before that manager existed it moved only when somebody noticed a
# missing mermaid feature, which in practice meant it did not move,
# security fixes inside the image included. The manager matches both
# lines together, so keep them adjacent and in this order: a tag
# updated without its digest would read as current while resolving to
# the old image. tests/test_renovate_config.py fails if the two stop
# agreeing.
IMAGE_TAG="ghcr.io/mermaid-js/mermaid-cli/mermaid-cli:11.4.2"
IMAGE="${IMAGE_TAG}@sha256:99c983b3ab4e14033f2880bc1b9de17e5090b4515dabd63fe9cf8c0ae6130956"

repo_root=$(git rev-parse --show-toplevel)

# The workdir is made up here rather than at the render step, because
# both the candidate listing and the scan write into it, and both do
# so because a bash variable cannot hold a NUL byte.
workdir=$(mktemp -d)
trap 'rm -rf "${workdir}"' EXIT

# Named files are resolved against the caller's directory and turned
# into repository-relative paths, because everything below -- the cd,
# the /src mount, the paths printed in the output -- is relative to
# the repository root. A name that does not resolve is an error
# rather than an empty run: the documented per-file usage is exactly
# the invocation a typo reaches, and a linter that exits zero on a
# path it never read is the failure this script exists to prevent.
candidates=()
# Named candidates are deduped as they are collected, because each
# name reaching the scan becomes an operand for the renderer and awk
# opens a repeated operand twice: 'mermaid-lint.sh a.md a.md' emits
# two records for a.md, renders it twice and reports every refusal in
# it twice. The scan's own per-file dedupe cannot catch this -- its
# flag resets at FNR == 1, which the second opening of the same file
# triggers. Two spellings of one path dedupe too, since the key is
# the repository-relative form resolved below rather than the
# argument.
declare -A seen_candidate=()
if [ "$#" -gt 0 ]; then
    for arg in "$@"; do
        if [ ! -f "${arg}" ]; then
            echo "mermaid-lint: no such file: ${arg}" >&2
            exit 1
        fi
        rel=$(realpath --relative-to="${repo_root}" "${arg}")
        if [ "${rel#../}" != "${rel}" ]; then
            echo "mermaid-lint: outside the repository: ${arg}" >&2
            exit 1
        fi
        if [ -z "${seen_candidate[$rel]+set}" ]; then
            seen_candidate[$rel]=1
            candidates+=("${rel}")
        fi
    done
    cd "${repo_root}"
else
    # git ls-files rather than find, so vendored and ignored trees are
    # excluded for free. A Rust project's .cargo-cache alone holds
    # thousands of markdown files nobody here wrote, several of which
    # contain diagrams that are not ours to fix.
    cd "${repo_root}"

    # Repository-local exclusions: one path per line, whole-line '#'
    # comments and blank lines ignored. Optional, so a missing file is
    # silence. Each line becomes a ':(exclude,literal)' pathspec, the path
    # it reads as: without 'literal' a pathspec or glob line fails open (an
    # only-negative pathspec lists the whole tree and excludes nothing),
    # where with it such a line names no file and stops the run.
    #
    # A line that drops no tracked markdown stops the run, and what is
    # dropped is printed, because a misspelled exclusion otherwise reads in
    # a green run exactly like a real one. Add a line when its tree lands,
    # never in anticipation. The workflow's path filter cannot read this
    # file, so the same path goes into both of its paths lists as
    # '!path/**' (or '!path'), last; the REVIEWS.md comment below says why.
    repo_excludes=()
    exclude_file='tools/mermaid-lint-exclude'
    # Tracked, not merely present, because everything else this script
    # trusts comes from the index. An untracked copy would narrow one
    # developer's run while CI -- which only ever has tracked content
    # -- reads the whole tree, so the two disagree about what was
    # looked at. Ignoring it silently would be the same fault in the
    # other direction, so a file that is there but not added stops the
    # run and says which it is.
    if git ls-files --error-unmatch -- ":(literal)${exclude_file}" \
            > /dev/null 2>&1; then
        while IFS= read -r line || [ -n "${line}" ]; do
            # Leading and trailing whitespace, so that an indented or
            # trailing-space line names the path it appears to name.
            # [:space:] covers the carriage return too, so a file
            # committed with CRLF endings names the path it looks
            # like rather than one ending in a control character.
            line="${line#"${line%%[![:space:]]*}"}"
            line="${line%"${line##*[![:space:]]}"}"
            [ -n "${line}" ] || continue
            # A comment is a whole line, tested after the trim so that
            # an indented one still counts. Truncating at a '#'
            # anywhere would turn 'docs#x' -- a path git allows -- into
            # 'docs', which is tracked, so the checks below pass and
            # the entire documentation tree goes unlinted behind a
            # green run, from a line naming one directory.
            case "${line}" in '#'*) continue ;; esac
            # Into a file with the status checked, rather than through
            # a command substitution, for the reason the candidate
            # listing below gives: git refusing the line outright -- an
            # absolute path, or one escaping the repository -- must not
            # read as a path that matched nothing. Same outcome, but a
            # different fault with a different fix, and the message
            # someone reads in CI output is this one rather than git's.
            # '--' so that a path beginning with a dash is a path.
            if ! git ls-files -z -- ":(literal)${line}" \
                    > "${workdir}/exclude-match"; then
                echo "mermaid-lint: not a usable path: ${line}" \
                    "(${exclude_file}); name a path inside the" \
                    "repository, or remove the line" >&2
                exit 1
            fi
            mapfile -d '' -t matched < "${workdir}/exclude-match"
            if [ ${#matched[@]} -eq 0 ]; then
                echo "mermaid-lint: excludes nothing tracked: ${line}" \
                    "(${exclude_file}); correct the path, or remove" \
                    "the line" >&2
                exit 1
            fi
            # Markdown, and not merely something tracked. The list
            # this subtracts from holds markdown alone, so a line
            # naming a tree of tracked images matches the index while
            # dropping no candidate -- the same exclusion-that-excludes
            # -nothing the check above exists to refuse, one step in.
            excludes_markdown=''
            for matched_path in "${matched[@]}"; do
                case "${matched_path}" in
                    *.md) excludes_markdown=1 ; break ;;
                esac
            done
            if [ -z "${excludes_markdown}" ]; then
                echo "mermaid-lint: excludes no tracked markdown:" \
                    "${line} (${exclude_file}); correct the path, or" \
                    "remove the line" >&2
                exit 1
            fi
            repo_excludes+=(":(exclude,literal)${line}")
            echo "mermaid-lint: excluding ${line} (${exclude_file})"
        done < "${repo_root}/${exclude_file}"
    elif [ -f "${repo_root}/${exclude_file}" ]; then
        echo "mermaid-lint: ${exclude_file} is present but not tracked;" \
            "git add it, or remove it" >&2
        exit 1
    fi

    # NUL-delimited, because git C-quotes a path it cannot print literally,
    # whatever core.quotePath says, and a quoted name matches no file, so
    # the -f test below would drop it unlinted behind a green run.
    #
    # REVIEWS.md is excluded because the workflow's path filter excludes it,
    # and the two must agree: a path the lane never runs on but the script
    # lints fails somebody else's pull request over a diagram they did not
    # write. The literal pathspec matches the root file only, as
    # '!REVIEWS.md' does. Name it on the command line to lint it anyway.
    #
    # Into a file with the status checked, not a process substitution, which
    # does not trip set -e: a failed ls-files would otherwise print "nothing
    # to lint" and exit 0. A file, not a variable, because a bash variable
    # cannot hold a NUL.
    if ! git ls-files -z '*.md' ':(exclude)REVIEWS.md' \
            "${repo_excludes[@]}" > "${workdir}/candidates"; then
        echo "mermaid-lint: could not list tracked markdown files" >&2
        exit 1
    fi
    mapfile -d '' -t candidates < "${workdir}/candidates"
fi

# Exactly three backticks, then "mermaid", then nothing: the one form mmdc
# reads, and the form the mermaid-lint-ci criterion in shakenfist/development
# matches, so the audit never calls a repository covered for a diagram this
# cannot see. GitHub also renders a tilde fence, a space before the
# language, four or more backticks and anything after the language. Refuse
# each with its remedy. Do not select one: mmdc finds no chart in it, and
# the file is counted in "Linting N file(s)" and reported ok.
#
# The scan tracks CommonMark fence state and classifies only top-level
# fences, because a fence quoted inside a longer one is an example, most
# likely on the page documenting this rule; mmdc still renders a selected
# file whole. Indented code blocks and blockquotes are not modelled, so a
# blockquoted diagram fails open, as it does in the audit: put diagrams at
# the top level. docs/actions.md, "mermaid-lint", has the reasoning.
existing=()
newline_named=()
for candidate in "${candidates[@]}"; do
    # A newline in the name is refused rather than scanned. Everything
    # downstream of the scan is line oriented -- files.txt, and the
    # POSIX sh loop inside the container that reads it, which has no
    # read -d to switch. Such a path would be silently truncated into
    # a name that renders nothing, so it is named and the run made red
    # instead. The scan itself is NUL delimited and would carry it
    # fine; this is the container side that cannot.
    if [ "${candidate}" != "${candidate%%$'\n'*}" ]; then
        newline_named+=("${candidate%%$'\n'*}...")
        continue
    fi
    # Only reachable on the git ls-files path, where an entry can be
    # staged for deletion; a named file was checked above.
    if [ -f "${candidate}" ]; then
        # "./" prefixed, because awk reads an operand shaped like
        # name=value as a variable assignment rather than a file, and
        # a repository-root "a=b.md" would go unscanned. The prefix
        # is taken back off FILENAME before anything is printed.
        existing+=("./${candidate}")
    fi
done

# Into a file, not a process substitution, so that an awk that dies takes
# the script with it under set -e rather than reporting no diagrams. NUL
# delimited, and so a file rather than a variable, because a tracked path
# may begin or end with a space. stdin is closed because awk with no file
# operands reads it, and would block on a terminal or read whatever CI
# handed it.
: > "${workdir}/scan"
if [ "${#existing[@]}" -ne 0 ]; then
    awk '
        FNR == 1 {
            fence = ""; flen = 0; backtick = 0
        }
        {
            line = $0
            # A markdown file committed with CRLF endings would
            # otherwise carry the carriage return into the info
            # string, so no fence would open and none would close.
            # mmdc reads such a file perfectly well, so the whole
            # file would go unlinted while the run reported success.
            sub(/\r$/, "", line)
            sub(/^[ \t]*/, "", line)
            ch = substr(line, 1, 1)
            run = 0
            if (ch == "`" || ch == "~")
                while (substr(line, run + 1, 1) == ch)
                    run++
            if (run < 3)
                next

            # CommonMark: the info string of a backtick fence may
            # not contain a backtick. That one rule is what separates
            # an opening fence from a line of prose beginning with an
            # inline code span -- which is how a sentence quoting a
            # fence starts, and so how this very rule gets written
            # about. Miss it and such a line opens a fence nothing
            # closes, swallowing every diagram below it in the file
            # behind a "nothing to lint" and an exit 0.
            if (ch == "`" && index(substr(line, run + 1), "`"))
                next

            # Three readings of the info string, because mmdc reads
            # one exact form and GitHub renders a family.
            #
            # info is the first word with surrounding whitespace
            # stripped. It answers "is this fence about mermaid at
            # all", and it is also the closing test, since a closing
            # fence is one that carries nothing else.
            #
            # raw keeps the leading whitespace, because mmdc wants the
            # language hard against the backticks: `` ` mermaid `` is
            # a fence GitHub renders and mmdc reads nothing in.
            #
            # full is the whole info string, trimmed at both ends but
            # not cut at the first word, because mmdc also wants the
            # language to be all there is: ```` ```mermaid title=x ````
            # is likewise rendered by GitHub and ignored by mmdc.
            info = substr(line, run + 1)
            sub(/^[ \t]+/, "", info)
            sub(/[ \t].*$/, "", info)

            raw = substr(line, run + 1)
            sub(/[ \t].*$/, "", raw)

            full = substr(line, run + 1)
            sub(/^[ \t]+/, "", full)
            sub(/[ \t]+$/, "", full)

            if (fence != "") {
                if (ch == fence && run >= flen && info == "")
                    fence = ""
                next
            }

            fence = ch
            flen = run
            if (info != "mermaid")
                next

            name = FILENAME
            sub(/^\.\//, "", name)

            # Every refusal is printed, not just the first of its
            # kind in the file. Suppressing the rest would make an
            # author fix one fence, re-run, and be told about the
            # next -- the same round trip the refusals fall through
            # to the render step to avoid. The selection is deduped
            # instead, because each name printed there becomes an
            # operand for the renderer and a file listed twice would
            # be rendered twice.
            #
            # A record is kind, line and name joined by colons and
            # terminated by a NUL, because a tracked path may begin
            # or end with a space and a whitespace-delimited protocol
            # would lose it. kind carries no colon and the line is
            # digits, so the reader can split the two off the front
            # and keep everything after as the name.
            #
            # Exactly one linted form: three backticks, then
            # "mermaid", then nothing. Each of the three ways to
            # depart from it is rendered by GitHub and ignored by
            # mmdc, so each is refused rather than selected -- a
            # selected fence mmdc cannot read is worse than a skipped
            # one, because the file is then counted in the "Linting N
            # file(s)" line and reported ok.
            spaced_fault = (raw != "mermaid")
            long_fault = (run > 3)
            extra_fault = (full != "mermaid")

            # Every remedy has to reach the linted form in one step,
            # or the author fixes a fence, re-runs, and is told about
            # the next fault in the same fence -- the round trip the
            # refusals fall through to the render step to avoid. So a
            # fence with one fault gets the message for that fault,
            # and a fence with more than one is told the target form
            # outright rather than the first of several corrections.
            #
            # The fence character is tested first for the same
            # reason: told only to remove the space, the author of a
            # spaced tilde fence is left with a tilde fence.
            if (ch == "~") {
                if (long_fault || extra_fault)
                    printf "%s:%d:%s%c", "noncanonical", FNR, name, 0
                else if (spaced_fault)
                    printf "%s:%d:%s%c", "tilde_spaced", FNR, name, 0
                else
                    printf "%s:%d:%s%c", "tilde", FNR, name, 0
                next
            }
            if (spaced_fault + long_fault + extra_fault > 1) {
                printf "%s:%d:%s%c", "noncanonical", FNR, name, 0
                next
            }
            if (spaced_fault) {
                printf "%s:%d:%s%c", "spaced", FNR, name, 0
                next
            }
            if (long_fault) {
                printf "%s:%d:%s%c", "long", FNR, name, 0
                next
            }
            if (extra_fault) {
                printf "%s:%d:%s%c", "extra", FNR, name, 0
                next
            }
            if (!backtick) {
                backtick = 1
                printf "%s:%d:%s%c", "backtick", FNR, name, 0
            }
        }
        # An end-of-output marker, so that the reader can tell a scan
        # that found no diagram from a scan that was cut short. Both
        # produce a selection of nothing, and one of them means the
        # tree went unlinted behind a green run.
        END {
            printf "%s:%d:%s%c", "sentinel", 0, "", 0
        }
    ' "${existing[@]}" < /dev/null > "${workdir}/scan"
else
    # No candidate survived the listing, so there is no scan to run --
    # but the marker is still written, because the reader treats its
    # absence as a truncated scan rather than as an empty tree.
    printf 'sentinel:0:\0' > "${workdir}/scan"
fi

files=()
tilde_fenced=()
spaced_info=()
tilde_spaced=()
long_fenced=()
extra_info=()
noncanonical=()
scan_complete=''
# IFS emptied and -d '' set, so a name keeping a leading or trailing
# space arrives intact. The default read would strip both.
while IFS= read -r -d '' record; do
    kind=${record%%:*}
    rest=${record#*:}
    lineno=${rest%%:*}
    scanned_file=${rest#*:}
    case "${kind}" in
        backtick) files+=("${scanned_file}") ;;
        tilde) tilde_fenced+=("${scanned_file}:${lineno}") ;;
        spaced) spaced_info+=("${scanned_file}:${lineno}") ;;
        tilde_spaced) tilde_spaced+=("${scanned_file}:${lineno}") ;;
        long) long_fenced+=("${scanned_file}:${lineno}") ;;
        extra) extra_info+=("${scanned_file}:${lineno}") ;;
        noncanonical) noncanonical+=("${scanned_file}:${lineno}") ;;
        # The scan's own end-of-output marker, checked below.
        sentinel) scan_complete=1 ;;
        # No silent drop. A record that is malformed, truncated or
        # carries a kind this reader does not know matches nothing
        # above, and without this branch it is discarded without a
        # word: files stays empty, the run prints "nothing to lint"
        # and exits 0. That is the fail-open shape every other
        # decision in this script is written to avoid -- the listing,
        # the awk invocation and the exclude match all check status
        # explicitly -- and this was the one place the invariant was
        # not enforced.
        *)
            echo "mermaid-lint: unparsable scan record: ${record}" >&2
            exit 1
            ;;
    esac
done < "${workdir}/scan"

# The scan is believed only if it said it finished. Without this, a
# scan truncated anywhere -- awk killed, the workdir full, or an awk
# whose printf did not emit the NUL the protocol is built on -- is
# indistinguishable from a tree with no diagrams in it: read -d ''
# discards a record carrying no terminator without ever entering the
# loop above, so the run reports "nothing to lint" and exits 0. The
# marker makes the scan state that it completed rather than leaving
# it inferred from an empty result.
#
# The NUL itself is not the fragile part it looks like: gawk 5.2,
# mawk 1.3.4 and busybox 1.37 all emit it for a numeric 0 under %c,
# and mawk is Debian's alternative to gawk. This guard is for the
# truncation cases, and it happens to cover an awk that did not.
if [ -z "${scan_complete}" ]; then
    echo "mermaid-lint: the diagram scan did not complete" >&2
    exit 1
fi

# Name the file, the line and the remedy. A linter that refuses a page
# without saying where and what to change turns this into a support
# burden, and the line number is free -- the scan is already there.
refuse() {
    local reason=$1
    shift
    local refused
    for refused in "$@"; do
        echo "mermaid-lint: ${refused}: ${reason}" >&2
    done
}

rc=0
docker_rc=0

if [ "${#tilde_fenced[@]}" -ne 0 ]; then
    refuse "mermaid in a tilde fence is not linted; use a backtick fence" \
        "${tilde_fenced[@]}"
    rc=1
fi

if [ "${#spaced_info[@]}" -ne 0 ]; then
    refuse "mermaid after a space is not linted; remove the space" \
        "${spaced_info[@]}"
    rc=1
fi

# One remedy, not two applied in sequence. Told only to remove the
# space, the author is left with a tilde fence the next run refuses.
if [ "${#tilde_spaced[@]}" -ne 0 ]; then
    both="mermaid in a spaced tilde fence is not linted;"
    refuse "${both} use a backtick fence with no space" \
        "${tilde_spaced[@]}"
    rc=1
fi

# CommonMark opens a fence on three backticks *or more*, and GitHub
# renders a four-backtick mermaid block as a diagram. mmdc reads only
# the three-backtick form, so this was the worst shape of all: the
# file was selected, sent to the renderer, found to contain no chart,
# and reported ok inside the "Linting N file(s)" count.
if [ "${#long_fenced[@]}" -ne 0 ]; then
    long_msg="mermaid in a fence of more than three backticks is not"
    refuse "${long_msg} linted; use exactly three" \
        "${long_fenced[@]}"
    rc=1
fi

# GitHub takes the first word of the info string as the language, so
# it renders ```mermaid title=x. mmdc matches the info string whole
# and reads nothing in it -- the same silent pass as above.
if [ "${#extra_info[@]}" -ne 0 ]; then
    extra_msg="mermaid followed by anything else in the info string is"
    refuse "${extra_msg} not linted; make it exactly mermaid" \
        "${extra_info[@]}"
    rc=1
fi

# More than one fault in the same fence. Naming the first correction
# would leave the author to discover the rest one run at a time, so
# this states the target form instead.
if [ "${#noncanonical[@]}" -ne 0 ]; then
    nc_msg="this mermaid fence is not the form mmdc reads; write it as"
    refuse "${nc_msg} exactly three backticks followed by mermaid" \
        "${noncanonical[@]}"
    rc=1
fi

# A path the container's line-oriented loop cannot carry. Named rather
# than skipped, for the same reason a tilde fence is.
if [ "${#newline_named[@]}" -ne 0 ]; then
    refuse "a newline in the path is not linted; rename the file" \
        "${newline_named[@]}"
    rc=1
fi

# Both refusals fall through rather than exiting here. A repository
# with a refused fence and a diagram that does not parse should learn
# about both from one run: the virtual machine this lane needs is the
# expensive part, and the path filter exists to avoid spinning a
# second one to deliver the second half of the same answer.

if [ "${#files[@]}" -eq 0 ]; then
    if [ "${rc}" -eq 0 ]; then
        echo "No markdown files contain mermaid diagrams; nothing to lint."
    fi
    exit "${rc}"
fi

printf '%s\n' "${files[@]}" > "${workdir}/files.txt"

echo "Linting ${#files[@]} file(s) containing mermaid diagrams."

# One container for the whole run, as startup dominates. Overriding the
# entrypoint drops its -p /puppeteer-config.json, which the sandbox needs,
# so it is passed back by hand.
#
# Do not pipe this into tail or grep: the exit status is the inner shell's,
# which is the point of this script, and a pipeline reports the filter's.
# It is captured rather than left to set -e, which would lose the refusals
# already counted, and kept as $? so that a 125 from a failed image pull
# stays distinguishable from a diagram that does not parse. --network none
# leaves chromium and mmdc the loopback they need and the daemon its pull,
# and makes a diagram that fetches a remote font fail here rather than
# render differently on a runner with another egress path.
docker run --rm --network none -u "$(id -u):$(id -g)" \
    -v "${repo_root}":/src:ro \
    -v "${workdir}":/work \
    --entrypoint /bin/sh "${IMAGE}" -c '
        mmdc=/home/mermaidcli/node_modules/.bin/mmdc
        rc=0
        while IFS= read -r f; do
            # stdin closed, for the reason the awk scan has it
            # closed: this loop is reading files.txt, so a renderer
            # that read stdin would swallow the rest of the list and
            # the run would report success having rendered only the
            # first file. The pinned image does not, measured rather
            # than assumed; a future node or puppeteer might.
            # A per-file ceiling, so that a chromium which wedges
            # fails as one file rather than consuming the whole
            # timeout-minutes budget of the calling job. A job
            # timeout reads as infrastructure flakiness and names no
            # file; this reads as a FAIL against the file that hung.
            # 120s against a render that costs about 1.4s amortised:
            # far enough above a slow first render not to be a false
            # failure, far enough below the documented 15 minutes
            # that one file cannot take the tree with it. busybox
            # timeout, which the pinned image has, exits 143 on the
            # kill rather than 124 as GNU does; any non-zero is a
            # FAIL here, so the difference does not matter.
            #
            # No apostrophe anywhere in this block: it is inside a
            # single-quoted string in the outer bash, so one closes
            # the inner script and bash expands ${mmdc} itself.
            render_rc=0
            timeout 120 "${mmdc}" -p /puppeteer-config.json \
                    -i "/src/${f}" -o /work/rendered.md \
                    </dev/null >/work/log 2>&1 || render_rc=$?
            if [ "${render_rc}" -eq 0 ]; then
                echo "ok    ${f}"
            else
                rc=1
                echo "FAIL  ${f}"
                # What mmdc leaves in the log when the ceiling cuts
                # it off is "Protocol error: Connection closed",
                # which sends a reader after a puppeteer fault rather
                # than after a diagram that would not render. So the
                # ceiling says so itself. 143 is the SIGTERM that
                # busybox timeout exits with; 124 is what GNU
                # timeout would use, and both are listed so that a
                # later image carrying coreutils does not quietly
                # lose this line.
                if [ "${render_rc}" -eq 143 ] \
                        || [ "${render_rc}" -eq 124 ]; then
                    echo "      | not rendered within 120s;" \
                        "the diagram may be too large, or the" \
                        "renderer may have wedged"
                fi
                # Trim the puppeteer stack trace through mermaid.js,
                # which says nothing about the diagram. What is left
                # is the parse error and its caret, which is what a
                # person needs.
                # Prefixed with a literal "| " rather than with
                # spaces alone. These lines carry repository content
                # -- mmdc quotes the offending diagram source, and
                # the whole block of it for a diagram whose type it
                # cannot detect -- and the Actions runner strips
                # leading whitespace before matching a workflow
                # command, so an indented line of diagram text
                # beginning "::error::" or "::stop-commands::" is
                # executed as a command rather than shown. A
                # non-blank first character means nothing out of this
                # container can reach that parser, whatever mmdc
                # prints and however its output later changes. Six
                # spaces plus the bar keeps the eight-column indent,
                # so the caret under a parse error still lines up.
                sed "/mermaidcli\/node_modules/,\$d" /work/log \
                    | sed "s/^/      | /"
            fi
        done < /work/files.txt
        exit "${rc}"
    ' || docker_rc=$?

# A refused fence outranks the renderer's status. Both are failures
# and either alone is reported as itself, but when they coincide the
# content failure is the one the author has to act on, and reporting
# it as a 125 would send them looking at the image pull.
if [ "${rc}" -eq 0 ]; then
    rc="${docker_rc}"
fi

exit "${rc}"

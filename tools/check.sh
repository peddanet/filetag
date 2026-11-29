#!/usr/bin/env bash
# check.sh - the quality gates of this project (template of the dev-conventions bundle).
#
# Usage:  tools/check.sh [--fast] [--only GATE] [--yes]
#
#   --fast       skip the gate "tests"
#   --only GATE  run one gate only (CI: one step per gate)
#   --yes        no question (TEST_WORKERS=ask becomes free)
#   -h, --help   this text
#
# Parallel tests (pytest-xdist, a dev dependency): the gate "tests" runs on
# TEST_WORKERS workers (bundle v22):
#   free      threads minus the load of the last minute (rounded), at least
#             1 - the default: other work on the machine keeps its share
#   all       every thread, whatever else runs
#   <number>  that many; 0 or 1 = one test after another
#   ask       ask in a terminal: "N of M threads free (load L) - run the
#             tests on N workers? [Y/n]" (no terminal or --yes: free)
# The value comes from the environment (TEST_WORKERS, older CHECK_WORKERS),
# else from ~/.config/dev-conventions/release.conf or
# ~/.config/<tool>/release.conf (tools/answers.sh, if the project has it),
# else free. CI (CI=true) uses all threads unless the environment sets it.
# The time a question waits is written to $RELEASE_WAIT_FILE when
# release.sh runs check.sh, so release.sh lists it apart from the gates.
# Without pytest-xdist the tests run one after another, with a note.
#
# Gates, in this order: privacy, shell, format, lint, types, security, tests.
# Every gate prints one result line (PASS / FAIL / SKIP, one fact, duration);
# the first failing gate stops the run and shows the end of its output.
# Exit code: 0 all passed, 1 a gate failed, 2 wrong usage or missing file.
#
# From templates/check.sh of dev-conventions bundle v23; adapted for filetag:
# the gates format and lint also cover tools/privacy_scan.py (the project's
# own tool), the gate shell also the scripts shipped in src/filetag/data/;
# the bundle files in tools/ are checked by the bundle itself.
# Needs tools/output.sh (from the bundle) next to this script.
# Runs as a normal user; it only reads the working copy.
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"
if [[ ! -f tools/output.sh ]]; then
    echo "check.sh: tools/output.sh is missing - copy tools/output.sh of the dev-conventions bundle" >&2
    exit 2
fi
# shellcheck source=tools/output.sh disable=SC1091  # path chosen at run time
source tools/output.sh
if [[ -f tools/answers.sh ]]; then
    # shellcheck source=tools/answers.sh disable=SC1091  # path chosen at run time
    source tools/answers.sh
fi

if [[ -z "${VIRTUAL_ENV:-}" && -f .venv/bin/activate ]]; then
    # shellcheck disable=SC1091  # path chosen at run time
    source .venv/bin/activate
    detail "venv: .venv (activated for this check)"
fi

GATES=(privacy shell format lint types security tests)
declare -A ABOUT=(
    [privacy]="tools/privacy_scan.py · files, paths, history"
    [shell]="shellcheck"
    [format]="pycodestyle · max line 120"
    [lint]="pylint · 10.00/10, max line 120"
    [types]="mypy"
    [security]="bandit"
    [tests]="pytest + coverage · branch ≥ 90 %"
)

FAST=false
ONLY=""
YES=false
XDIST=()
WORKERS=1
while (($#)); do
    case "$1" in
        --fast) FAST=true ;;
        --only) ONLY="${2:-}"; shift ;;
        --yes|-y) YES=true ;;
        -h|--help) sed -n '2,/^set -euo/p' "$0" | sed '$d; s/^# \{0,1\}//'; exit 0 ;;
        *) echo "check.sh: unknown argument $1" >&2; exit 2 ;;
    esac
    shift
done
if [[ -n "$ONLY" && -z "${ABOUT[$ONLY]:-}" ]]; then
    echo "check.sh: unknown gate '$ONLY' - one of: ${GATES[*]}" >&2
    exit 2
fi

# --- the gates: each prints its own output; its last line is the fact -------------
shell_scripts() {
    local files=()
    mapfile -t files < <(git ls-files 'install.sh' 'tools/*.sh' '.githooks/*' 'src/filetag/data/*.sh')
    ((${#files[@]})) || { echo "no shell scripts found"; return 1; }
    shellcheck "${files[@]}"
    echo "${#files[@]} scripts, no finding"
}
# workers - number of pytest workers (sets WORKERS; 1 = one after another)
workers() {
    local threads load free want from answer="" begin
    threads="$(nproc)"
    load="$(cut -d ' ' -f 1 /proc/loadavg)"
    free="$(awk -v t="$threads" -v l="$load" 'BEGIN { f = t - int(l + 0.5); print (f < 1 ? 1 : f) }')"
    want=free from=default
    if [[ -n "${TEST_WORKERS:-}" ]]; then
        want="$TEST_WORKERS" from="TEST_WORKERS"
    elif [[ -n "${CHECK_WORKERS:-}" ]]; then
        want="$CHECK_WORKERS" from="CHECK_WORKERS"
    elif [[ -n "${CI:-}" ]]; then
        want=all from="CI"
    elif declare -F answers_load >/dev/null; then
        answers_load || exit 2
        # shellcheck disable=SC2153  # ANSWER is declared in tools/answers.sh
        want="${ANSWER[TEST_WORKERS]}" from="${ANSWER_FROM[TEST_WORKERS]}"
    fi
    if [[ "$want" == ask ]]; then
        if ! $YES && [[ -t 0 && -t 1 ]] && ((free > 1)); then
            begin=$SECONDS
            attention "$free of $threads threads free - run the tests on $free workers?"
            read -r -p "  $free of $threads threads free (load $load) - run the tests on $free workers? [Y/n] " answer \
                || answer=n
            # release.sh lists the waiting apart from the duration of the gates
            [[ -z "${RELEASE_WAIT_FILE:-}" ]] \
                || printf '%s\ttest workers\n' "$((SECONDS - begin))" >>"$RELEASE_WAIT_FILE"
            if [[ "$answer" =~ ^[nN]$ ]]; then want=1; else want=free; fi
        else
            want=free
        fi
    fi
    case "$want" in
        free) WORKERS=$free ;;
        all) WORKERS=$threads ;;
        *) [[ "$want" =~ ^[0-9]+$ ]] || { note "test workers '$want' ($from) is no number - one worker"; want=1; }
           WORKERS=$((want > 1 ? want : 1)) ;;
    esac
    detail "tests: $WORKERS worker(s) - TEST_WORKERS=$want ($from); $free of $threads threads free (load $load)"
    if ((WORKERS > 1)) && ! python3 -c 'import xdist' 2>/dev/null; then
        note "pytest-xdist is not installed - the tests run one after another (.venv/bin/pip install -e '.[dev]')"
        WORKERS=1
    fi
}
run_gate() {
    case "$1" in
        privacy)  python3 tools/privacy_scan.py ;;
        shell)    shell_scripts ;;
        format)   pycodestyle --max-line-length=120 src tests tools/privacy_scan.py && echo "no finding" ;;
        lint)     pylint src tests tools/privacy_scan.py ;;
        types)    mypy src ;;
        security) bandit -q -r src && echo "no finding" ;;
        tests)    pytest -q --cov=src --cov-branch --cov-fail-under=90 "${XDIST[@]}" ;;
    esac
}

# --- check cache: every gate once per tree (bundle v23) ---------------------------
# A gate that passed for exactly this content (tree of the working copy, with
# uncommitted and untracked files, .gitignore honoured), this Python and these
# installed packages is skipped; after a stop the next run therefore starts at
# the first gate that has not passed yet. A change of the code gives a new tree,
# and every gate runs again. privacy and shell always run (the privacy scan
# also reads commit messages and tags, which change without the tree).
# Stored in .git/checked-gates (lines "<tree> py<version> deps-<hash> <gate>",
# the last 500 kept); .git/checked-trees of bundles v7-v22 (whole runs) is
# still read. CHECK_FULL=1 runs every gate; CI (CI=true) and --only never use
# the cache. Without .git (unpacked archive) nothing is cached.
GITDIR="$(git rev-parse --git-dir 2>/dev/null || echo .git)"
CHECKED_GATES="$GITDIR/checked-gates"
CHECKED_TREES="$GITDIR/checked-trees"
check_key() {
    local idx tree
    idx="$(mktemp)"
    cp "$GITDIR/index" "$idx" 2>/dev/null || true
    tree="$(GIT_INDEX_FILE="$idx" git add -A >/dev/null 2>&1 \
            && GIT_INDEX_FILE="$idx" git write-tree)" || tree=""
    rm -f "$idx"
    [[ -n "$tree" ]] || return 1
    printf '%s py%s deps-%s\n' "$tree" \
        "$(python3 -c 'import sys; print("%d.%d.%d" % sys.version_info[:3])')" \
        "$(python3 -m pip list --format=freeze 2>/dev/null | sha256sum | cut -c1-12)"
}
# gate_passed GATE - succeeds when GATE passed before for this key
gate_passed() {
    [[ -n "$KEY" ]] || return 1
    if [[ -f "$CHECKED_GATES" ]] && grep -qxF "$KEY $1" "$CHECKED_GATES"; then return 0; fi
    [[ -f "$CHECKED_TREES" ]] && grep -qxF "$KEY" "$CHECKED_TREES"
}
# gate_remember GATE - note that GATE passed for this key
gate_remember() {
    [[ -n "$KEY" ]] || return 0
    { [[ -f "$CHECKED_GATES" ]] && tail -n 499 "$CHECKED_GATES"; echo "$KEY $1"; } >"$CHECKED_GATES.tmp"
    mv "$CHECKED_GATES.tmp" "$CHECKED_GATES"
}
KEY=""
if [[ -z "$ONLY" && "${CI:-}" != "true" && "${CHECK_FULL:-0}" != "1" ]]; then
    KEY="$(check_key)" || KEY=""
fi

# --- run ---------------------------------------------------------------------------
START=$SECONDS
LOG="$(mktemp)"
trap 'rm -f "$LOG"' EXIT
selected=("${GATES[@]}")
[[ -z "$ONLY" ]] || selected=("$ONLY")
title "Quality gates"
n=0 failed="" passed=0 skipped=0 reused=0
for gate in "${selected[@]}"; do
    n=$((n + 1))
    stage "[$n/${#selected[@]}] $gate" "${ABOUT[$gate]}"
    if $FAST && [[ "$gate" == tests ]]; then
        skip "tests" "--fast"
        skipped=$((skipped + 1))
        continue
    fi
    if [[ "$gate" != privacy && "$gate" != shell ]] && gate_passed "$gate"; then
        skip "$gate" "passed before for this tree"
        skipped=$((skipped + 1)) reused=$((reused + 1))
        continue
    fi
    if [[ "$gate" == tests ]]; then
        workers
        XDIST=()
        # loadscope: the tests of one class (or module) stay on one worker
        ((WORKERS == 1)) || XDIST=(-n "$WORKERS" --dist loadscope)
    fi
    begin=$SECONDS code=0
    if [[ "$gate" == tests ]]; then
        run_gate "$gate" 2>&1 | tee "$LOG" || code=${PIPESTATUS[0]}
    else
        run_gate "$gate" >"$LOG" 2>&1 || code=$?
    fi
    fact="$(grep -v '^[[:space:]]*$' "$LOG" | tail -n 1 | cut -c 1-44)"
    if ((code == 0)); then
        pass "${fact:-$gate}" "$((SECONDS - begin)) s"
        passed=$((passed + 1))
        [[ "$gate" == privacy || "$gate" == shell ]] || gate_remember "$gate"
    else
        fail "$gate" "$((SECONDS - begin)) s"
        [[ "$gate" == tests ]] || tail -n 30 "$LOG" | while IFS= read -r line; do detail "$line"; done
        failed="$gate"
        break
    fi
done

title "Result"
((reused == 0)) || note "$reused gate(s) passed before for this tree (${KEY%% *}); CHECK_FULL=1 runs them again"
if [[ -z "$failed" ]]; then
    info "${G}${B}DONE${X}  $passed passed, $skipped skipped  $(ts "$((SECONDS - START)) s")"
    exit 0
fi
info "${R}${B}FAILED${X}  gate $failed  $(ts "$((SECONDS - START)) s")"
note "nothing was changed; fix the finding and run tools/check.sh again - gates that passed for an unchanged tree are skipped"
exit 1

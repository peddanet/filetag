# shellcheck shell=bash
# answers.sh - answers given in advance for the questions of release.sh and
# check.sh (dev-conventions bundle v22). Sourced, never run.
#
# Keys and values:
#   RELEASE_NOW   yes | no | ask   feature branch: build the release now?
#   MERGE_ONLY    yes | no | ask   feature branch without release: merge it
#                                  into develop (push)?
#   PUBLISH       yes | no | ask   push main, develop and the tag?
#   INSTALL       yes | no | ask   install the new release?
#   TEST_WORKERS  free | all | <number> | ask
#                                  number of test workers of check.sh:
#                                  free = threads minus the load of the last
#                                  minute, all = every thread, 1 = one test
#                                  after another, ask = ask in a terminal
#
# Read in this order, the later wins:
#   1. built-in defaults: RELEASE_NOW=yes MERGE_ONLY=yes PUBLISH=ask
#      INSTALL=yes TEST_WORKERS=free
#   2. $XDG_CONFIG_HOME/dev-conventions/release.conf - all projects
#   3. $XDG_CONFIG_HOME/<tool>/release.conf - this project (<tool> = name in
#      pyproject.toml); XDG_CONFIG_HOME unset, empty or relative = ~/.config
#   4. options of the calling script (release.sh --publish=no ...; check.sh:
#      environment TEST_WORKERS, older CHECK_WORKERS)
# The files hold lines KEY=VALUE and # comments. They are read, never
# executed; an unknown key or value stops the script (exit 2) and names the
# file and line. Sample: examples/release.conf.sample of the bundle.

declare -A ANSWER=([RELEASE_NOW]=yes [MERGE_ONLY]=yes [PUBLISH]=ask [INSTALL]=yes [TEST_WORKERS]=free)
declare -A ANSWER_FROM=([RELEASE_NOW]=default [MERGE_ONLY]=default [PUBLISH]=default
                        [INSTALL]=default [TEST_WORKERS]=default)
ANSWER_KEYS=(RELEASE_NOW MERGE_ONLY PUBLISH INSTALL TEST_WORKERS)

# answer_valid KEY VALUE - succeeds when VALUE is allowed for KEY
answer_valid() {
    case "$1" in
        RELEASE_NOW|MERGE_ONLY|PUBLISH|INSTALL) [[ "$2" =~ ^(yes|no|ask)$ ]] ;;
        TEST_WORKERS) [[ "$2" =~ ^(free|all|ask|[0-9]+)$ ]] ;;
        *) return 1 ;;
    esac
}

# answer_set KEY VALUE SOURCE - set one answer; exit code 2 for a wrong one
answer_set() {
    if ! answer_valid "$1" "$2"; then
        echo "answers: $3: '$1=$2' - allowed: RELEASE_NOW, MERGE_ONLY, PUBLISH, INSTALL = yes|no|ask;" \
             "TEST_WORKERS = free|all|ask|<number>" >&2
        return 2
    fi
    ANSWER[$1]="$2"
    ANSWER_FROM[$1]="$3"
}

# answers_config_home - the configuration folder after the XDG rules
answers_config_home() {
    local dir="${XDG_CONFIG_HOME:-}"
    [[ "$dir" == /* ]] || dir="$HOME/.config"
    printf '%s\n' "$dir"
}

# answers_read FILE - read one file if it exists; exit code 2 for a wrong line
answers_read() {
    local file=$1 line key value n=0
    [[ -f "$file" ]] || return 0
    while IFS= read -r line || [[ -n "$line" ]]; do
        n=$((n + 1))
        line="${line%%#*}"
        line="${line//[[:space:]]/}"
        [[ -n "$line" ]] || continue
        [[ "$line" == *=* ]] || { echo "answers: $file:$n: expected KEY=VALUE, got '$line'" >&2; return 2; }
        key="${line%%=*}" value="${line#*=}"
        answer_set "$key" "$value" "${file/#$HOME/\~}:$n" || return 2
    done <"$file"
}

# answers_load - read both files (call from the project root)
answers_load() {
    local home tool
    home="$(answers_config_home)"
    answers_read "$home/dev-conventions/release.conf" || return 2
    tool="$(sed -n 's/^name *= *"\([^"]*\)".*/\1/p' pyproject.toml 2>/dev/null | head -n 1)"
    [[ -z "$tool" ]] || answers_read "$home/$tool/release.conf" || return 2
}

# answers_line - one line that says which answers apply and where they come from
answers_line() {
    local key out=""
    for key in "${ANSWER_KEYS[@]}"; do
        out+="$key=${ANSWER[$key]}"
        [[ "${ANSWER_FROM[$key]}" == default ]] || out+=" (${ANSWER_FROM[$key]})"
        out+="  "
    done
    printf '%s\n' "${out%  }"
}

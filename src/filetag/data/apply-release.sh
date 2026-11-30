#!/usr/bin/env bash
# apply-release.sh - "filetag update": install a newer release, then apply
# and release delivered patch archives (dev-conventions bundle v24, chapter
# "<tool> update"; port of reference/mediatools-apply-release.sh).
#
# Step 1 (everyone): compare the installed release with the newest tag
#   vX.Y.Z of the repository (git ls-remote, no clone needed). If it is
#   newer, install it - with ./install.sh of the clone if there is one, else
#   with pip into the venv of the running program - and ask running jobs to
#   switch to it after their current file (filetag reload). With --host the
#   same step then runs on each named worker host over SSH.
# Step 2 (developer, needs the clone): patch archives in the download folder,
#   "filetag-feature-<name>-vX.Y.Z.tar.gz" or "filetag-hotfix-<name>-vX.Y.Z.tar.gz"
#   with the planned version (without "-vX.Y.Z" for release=none and for
#   older deliveries; browser copies "... (1).tar.gz": the newest copy is
#   used). Each holds the patches and patch.info (branch, base, base_tree or
#   blob lines, tree, release = patch|minor|major|none, version = the planned
#   X.Y.Z, message). A planned version must be the newest tag on origin/main
#   raised by the part, else the run stops before any change (another
#   release came first). Per archive one question;
#   then: guard (base branch equals origin and has the expected tree or
#   blobs) -> git switch -c <branch> <base> -> git am -> guard (result tree
#   or blobs) -> tools/release.sh <part> -m <message> --yes (release=none:
#   --merge-only --yes), which pushes, waits for the checks, publishes,
#   installs and reloads. Archives with release=none are applied one after
#   the other; the run ends after the first archive that releases (the next
#   one is built on its result). Used archives move to the releases folder.
#   An archive whose result tree is already in the history of its base was
#   applied before: it is not asked for, only moved to the releases folder.
# --resume / --abandon: continue or give up a release that tools/release.sh
#   stopped (its state is in .git/release-state of the clone).
#
# Usage (normal user; git and gh act on your clone and with your GitHub
# login, ssh with your key; nothing here needs root). The script ships
# inside the package:
#     filetag update                   # step 1, then ask per patch archive
#     filetag update --list            # only show
#     filetag update -y                # no questions
#     filetag update --release-only    # only step 1 (worker hosts)
#     filetag update --host gpu-box    # step 1 also on that worker host
#     filetag update --resume          # continue a stopped release
#     filetag update --abandon         # give up a stopped release
#   options: --downloads DIR (default ~/Downloads),
#            --repo DIR (default: the clone around this file, else
#            ~/Projects/filetag)
# Environment (set by "filetag update"): FILETAG_VENV (venv of the running
# program), FILETAG_VERSION (its version); FILETAG_REPO replaces the
# repository URL (tests); FILETAG_HOME puts state and data into one folder.
#
# The script runs from a temporary copy, because the branch switches below
# and the installation rewrite this file while bash reads it. Every step is
# logged; the first failing command stops the script and names the step. On
# failure nothing in the download folder is removed, so the same command can
# be repeated.
set -Eeuo pipefail

# -- run from a temporary copy ----------------------------------------------
# Only the copy made here is ever deleted: the check compares $0 with the
# copy's own path, so values inherited by a nested call (e.g. the tests run
# by the pre-push hook) cannot make the script delete the original.
if [ "${APPLY_RELEASE_COPY:-}" != "$0" ]; then
  copy=$(mktemp /tmp/apply-release.XXXXXX.sh)
  cp "$0" "$copy"
  APPLY_RELEASE_ORIGIN="$(readlink -f "$0")" APPLY_RELEASE_COPY="$copy" \
    exec bash "$copy" "$@"
fi
trap 'rm -f -- "$APPLY_RELEASE_COPY"' EXIT
export -n APPLY_RELEASE_ORIGIN APPLY_RELEASE_COPY   # keep them from git hooks

# -- options -------------------------------------------------------------------
DL="$HOME/Downloads"
REPO=""
LIST=0
YES=0
RELEASE_ONLY=0
RESUME=""
HOSTS=()
while [ $# -gt 0 ]; do
  case "$1" in
    --list) LIST=1 ;;
    -y|--yes) YES=1 ;;
    --release-only) RELEASE_ONLY=1 ;;
    --resume) RESUME="--resume" ;;
    --abandon) RESUME="--abandon" ;;
    --host) HOSTS+=("$2"); shift ;;
    --downloads) DL="$2"; shift ;;
    --repo) REPO="$2"; shift ;;
    -h|--help) sed -n '2,/^set -Eeuo/{/^set -Eeuo/!p;}' "$APPLY_RELEASE_ORIGIN"; exit 0 ;;
    *) echo "unknown option: $1 (see --help)"; exit 2 ;;
  esac
  shift
done
if [ -z "$REPO" ]; then                     # the clone this script belongs to
  REPO=$(git -C "$(dirname "$APPLY_RELEASE_ORIGIN")" rev-parse --show-toplevel 2>/dev/null || true)
  [ -f "$REPO/src/filetag/__init__.py" ] || REPO="$HOME/Projects/filetag"
fi
CLONE=0
[ -d "$REPO/.git" ] && [ -f "$REPO/src/filetag/__init__.py" ] && CLONE=1
# folders as in filetag.core.home.Home: one folder from $FILETAG_HOME, else XDG
xdg_dir() {                                # $1 = value of the variable, $2 = default
  case "$1" in /*) echo "$1/filetag" ;; *) echo "$2/filetag" ;; esac
}
if [ -n "${FILETAG_HOME:-}" ]; then
  STATE_DIR="$FILETAG_HOME"; DATA_DIR="$FILETAG_HOME"
else
  STATE_DIR=$(xdg_dir "${XDG_STATE_HOME:-}" "$HOME/.local/state")
  DATA_DIR=$(xdg_dir "${XDG_DATA_HOME:-}" "$HOME/.local/share")
fi
ARCHIVE="$DATA_DIR/releases"
LOG_DIR="$STATE_DIR/logs"
LOG=""
NAME_RE='^filetag-(feature|hotfix)-([A-Za-z0-9][A-Za-z0-9._-]*)( \([0-9]+\))?\.tar\.gz$'
STEP="start"

step() { STEP="$1"; echo; echo "=== $STEP"; }
# true if version $1 is lower than version $2
version_lt() { [ "$1" != "$2" ] && [ "$(printf '%s\n%s\n' "$1" "$2" | sort -V | head -1)" = "$1" ]; }
# value of key $2 in the patch.info file $1
info() { sed -n "s/^$2=//p" "$1" | head -n 1; }
# version $1 (X.Y.Z, a leading v is ignored) raised by part $2 (patch|minor|major)
bump() {
  local major minor patch
  IFS=. read -r major minor patch <<< "${1#v}"
  case "$2" in
    major) echo "$((major + 1)).0.0" ;;
    minor) echo "$major.$((minor + 1)).0" ;;
    patch) echo "$major.$minor.$((patch + 1))" ;;
  esac
}
# duration since second $1 of $SECONDS as m:ss
took() { local s=$((SECONDS - $1)); printf '%d:%02d' $((s / 60)) $((s % 60)); }
# split an archive name "<name>-vX.Y.Z" into "<name><TAB>X.Y.Z" (no version: "<name><TAB>")
split_version() {
  if [[ "$1" =~ ^(.+)-v([0-9]+\.[0-9]+\.[0-9]+)$ ]]; then
    printf '%s\t%s\n' "${BASH_REMATCH[1]}" "${BASH_REMATCH[2]}"
  else
    printf '%s\t\n' "$1"
  fi
}

# the installed release: the link of install.sh, else the caller
installed_version() {
  if [ -x "$HOME/.local/bin/filetag" ]; then
    "$HOME/.local/bin/filetag" --version 2>/dev/null | awk '{print $2}' && return 0
  fi
  echo "${FILETAG_VERSION:-0}"
}

# the repository URL: FILETAG_REPO, origin of the clone, or GitHub
repo_url() {
  if [ -n "${FILETAG_REPO:-}" ]; then echo "$FILETAG_REPO"; return; fi
  if [ "$CLONE" -eq 1 ]; then git -C "$REPO" remote get-url origin && return; fi
  echo "https://github.com/peddanet/filetag.git"
}

# newest release tag vX.Y.Z of the repository (empty if none or unreachable)
# (an unreachable repository must not end the script: set -e and pipefail)
newest_release() {
  { git ls-remote --tags --refs "$1" 'v*' 2>/dev/null || true; } | sed 's#.*refs/tags/##' \
    | { grep -E '^v[0-9]+\.[0-9]+\.[0-9]+$' || true; } | sort -V | tail -n 1
}

# newest copy per archive name (the planned version in the name is not part
# of the name): lines "kind<TAB>name<TAB>version<TAB>path", oldest first
scan() {
  find "$DL" -maxdepth 1 -type f -name 'filetag-*.tar.gz' -printf '%T@\t%p\n' \
    | while IFS=$'\t' read -r mtime path; do
        [[ "$(basename "$path")" =~ $NAME_RE ]] || continue
        local kind="${BASH_REMATCH[1]}" name version
        IFS=$'\t' read -r name version < <(split_version "${BASH_REMATCH[2]}")
        printf '%s\t%s\t%s\t%s\t%s\n' "$kind" "$name" "$mtime" "${version:--}" "$path"
      done | sort -t$'\t' -k2,2 -k3,3nr | awk -F'\t' '!seen[$1 FS $2]++' \
    | sort -t$'\t' -k3,3n | cut -f1,2,4,5
}

# old copies of each archive name: one path per line
stale() {
  find "$DL" -maxdepth 1 -type f -name 'filetag-*.tar.gz' -printf '%T@\t%p\n' \
    | sort -t$'\t' -k1,1nr | while IFS=$'\t' read -r _mtime path; do
        local base; base="$(basename "$path")"
        if [[ "$base" =~ $NAME_RE ]]; then
          key="${BASH_REMATCH[1]}-$(split_version "${BASH_REMATCH[2]}" | cut -f1)"
          if [[ " ${SEEN:-} " == *" $key "* ]]; then echo "$path"; else SEEN="${SEEN:-} $key"; fi
        fi
      done
}

# -- start ---------------------------------------------------------------------
[ "$(id -u)" -ne 0 ] || [ -n "${APPLY_RELEASE_ALLOW_ROOT:-}" ] \
  || { echo "do not run as root"; exit 1; }
if [ "$LIST" -eq 0 ]; then
  mkdir -p "$LOG_DIR"
  LOG="$LOG_DIR/apply-release_$(date +%Y-%m-%d_%H-%M-%S).log"
  # Colours stay on the terminal, the log is plain text (bundle v21): behind
  # tee standard output is a pipe, and tools/output.sh, pytest and others
  # colour only a terminal or with FORCE_COLOR; sed strips the codes for the log.
  if [ -t 1 ] && [ -z "${NO_COLOR:-}" ]; then export FORCE_COLOR=1; fi
  exec > >(tee >(sed -u 's/\x1b\[[0-9;]*m//g' >> "$LOG")) 2>&1
  # shellcheck disable=SC2154  # rc is assigned inside the trap string
  trap 'rc=$?; echo; echo "FAILED in step: $STEP (line $LINENO, exit code $rc)"; echo "log: $LOG"' ERR
fi

# -- continue or give up a stopped release (bundle v23) -------------------------
if [ -n "$RESUME" ]; then
  [ "$CLONE" -eq 1 ] || { echo "$RESUME needs the clone ($REPO, or --repo DIR)"; exit 1; }
  step "release.sh $RESUME"
  cd "$REPO"
  tools/release.sh "$RESUME"
  step "done"
  echo "log: $LOG"
  exit 0
fi

# -- step 1: newer release ------------------------------------------------------
URL="$(repo_url)"
INSTALLED="$(installed_version)"
NEWEST="$(newest_release "$URL")"
echo "installed release: $INSTALLED   (repository: $URL)"
if [ -z "$NEWEST" ]; then
  echo "newest release:    unknown (repository not reachable) - step 1 skipped"
elif version_lt "$INSTALLED" "${NEWEST#v}"; then
  echo "newest release:    $NEWEST - newer"
  if [ "$LIST" -eq 0 ]; then
    step "1 install $NEWEST"
    if [ "$CLONE" -eq 1 ] && [ -x "$REPO/install.sh" ]; then
      git -C "$REPO" fetch --quiet --tags origin
      "$REPO/install.sh" "$NEWEST"
      program="$HOME/.local/bin/filetag"
    else
      [ -n "${FILETAG_VENV:-}" ] || { echo "no venv of the running program known"; exit 1; }
      "$FILETAG_VENV/bin/python" -m pip install --quiet --disable-pip-version-check \
        --force-reinstall --no-deps "filetag @ git+$URL@$NEWEST"
      program="$FILETAG_VENV/bin/filetag"
    fi
    [ "$("$program" --version)" = "filetag ${NEWEST#v}" ]
    INSTALLED="${NEWEST#v}"
    "$program" reload || true                # running jobs switch after their file
  fi
else
  echo "newest release:    $NEWEST - installed"
fi

# -- step 1 on the worker hosts ---------------------------------------------------
for host in "${HOSTS[@]}"; do
  if [ "$LIST" -eq 1 ]; then
    echo "worker host:       $host (filetag update --release-only would run there)"
    continue
  fi
  step "1 on $host"
  ssh -o BatchMode=yes "$host" '"$HOME/.local/bin/filetag" update --release-only --yes'
done

[ "$RELEASE_ONLY" -eq 1 ] && { echo "log: ${LOG:-none}"; exit 0; }

# -- step 2: patch archives -----------------------------------------------------
mapfile -t FOUND < <(scan)
mapfile -t STALE < <(stale)
echo "download folder:   $DL"
if [ ${#FOUND[@]} -gt 0 ]; then
  echo "patch archives:    ${#FOUND[@]}, applied oldest first"
else
  echo "patch archives:    none"
fi
number=0
for line in "${FOUND[@]}"; do
  IFS=$'\t' read -r kind name version path <<< "$line"
  number=$((number + 1))
  [ "$version" = "-" ] && planned="" || planned="v$version"
  printf '  %d  pending  %-8s %-28s %-8s %s\n' "$number" "$kind" "$name" "$planned" "$(basename "$path")"
done
for path in "${STALE[@]}"; do
  printf '  stale    %s\n' "$(basename "$path")"
done
[ "$LIST" -eq 1 ] && exit 0

APPLIED=()
if [ ${#FOUND[@]} -gt 0 ]; then
  [ "$CLONE" -eq 1 ] || { echo "patch archives need the clone ($REPO, or --repo DIR)"; exit 1; }
  cd "$REPO"
  git am --abort 2>/dev/null || true         # leftover of an interrupted earlier run
  [ -z "$(git status --porcelain)" ] || { echo "uncommitted changes in $REPO"; exit 1; }
  git fetch --quiet --tags origin              # for the "already applied" check below
fi
# true if tree $2 is the tree of a commit in the history of origin/$1
# (grep without -q reads to the end: with pipefail an early exit of grep would
# make git log fail with SIGPIPE and the check false)
applied_in() { git log --format=%T "origin/$1" | grep -x -- "$2" >/dev/null; }
SKIPPED=()
DECLINED=()
RUN_START=$SECONDS
number=0
for line in "${FOUND[@]}"; do
  IFS=$'\t' read -r kind name version path <<< "$line"
  number=$((number + 1))
  unit_start=$SECONDS
  dir=$(mktemp -d /tmp/filetag-patch.XXXXXX)
  step "Archive $number/${#FOUND[@]}  $(basename "$path")"
  tar -xzf "$path" -C "$dir"
  infofile="$(find "$dir" -name patch.info | head -n 1)"
  [ -n "$infofile" ] || { echo "no patch.info in $path"; exit 1; }
  branch="$(info "$infofile" branch)"; base="$(info "$infofile" base)"
  release="$(info "$infofile" release)"; message="$(info "$infofile" message)"
  [ "$branch" = "$kind/$name" ] || { echo "patch.info names $branch, the archive $kind/$name"; exit 1; }
  case "$release" in patch|minor|major|none) ;; *) echo "release=$release?"; exit 1 ;; esac
  planned="$(info "$infofile" version)"
  [ "$version" = "-" ] || [ "$version" = "$planned" ] \
    || { echo "STOPP: the archive name says v$version, its patch.info version=${planned:-(none)}"; exit 1; }
  if [ -n "$planned" ] && [ "$release" = none ]; then
    echo "STOPP: release=none brings no version, but patch.info plans version=$planned"; exit 1
  fi
  echo "branch $branch from $base, release: $release${planned:+ -> v$planned} - $message"
  # An archive whose result tree is already in the history of its base was
  # applied before (by hand or by an earlier run): no question, no guard, the
  # archive moves to the releases folder like a used one.
  done_tree="$(info "$infofile" tree)"
  if [ -n "$done_tree" ] && applied_in "$base" "$done_tree"; then
    echo "already applied: $branch (tree $done_tree is in the history of origin/$base)"
    mkdir -p "$ARCHIVE"
    mv -v --backup=numbered -- "$path" "$ARCHIVE/$(basename "$path" | sed 's/ ([0-9]*)//')"
    SKIPPED+=("$branch")
    echo "result: skipped, already applied ($(took "$unit_start"))"
    rm -rf "$dir"
    continue
  fi
  # The planned version must be the version the release will get: newest tag
  # on origin/main raised by the part. Otherwise another release came first
  # and the archive needs a new number (and probably a new base).
  if [ -n "$planned" ]; then
    newest_tag="$(git tag --merged origin/main --list 'v[0-9]*.[0-9]*.[0-9]*' --sort=-v:refname | head -n 1)"
    expected="$(bump "${newest_tag:-v0.0.0}" "$release")"
    [ "$expected" = "$planned" ] || {
      echo "STOPP: planned v$planned, but the release would be v$expected (newest tag ${newest_tag:-none} + $release)"
      echo "       another release came first - ask for a new archive"; exit 1; }
  fi
  if [ "$YES" -eq 0 ]; then
    if [ "$release" = none ]; then question="merge into $base (no release)"; else
      question="apply and publish as $release${planned:+ (v$planned)}"; fi
    printf '\a'
    read -r -p "$branch $question? [y/N] " answer || answer=""
    [[ "$answer" =~ ^[jJyY]$ ]] || {
      echo "skipped: $branch"; DECLINED+=("$branch")
      echo "result: skipped, not confirmed ($(took "$unit_start"))"; rm -rf "$dir"; continue; }
  fi

  git fetch --quiet --tags origin
  git switch --quiet "$base"
  git merge --quiet --ff-only "origin/$base"
  want="$(info "$infofile" base_tree)"
  if [ -n "$want" ]; then
    [ "$(git rev-parse "$base^{tree}")" = "$want" ] \
      || { echo "STOPP: $base differs from the base of the patch (tree $want)"; exit 1; }
  fi
  while read -r bpath before _after; do
    [ "$(git rev-parse "$base:$bpath")" = "$before" ] \
      || { echo "STOPP: $bpath on $base differs from the base of the patch"; exit 1; }
  done < <(sed -n 's/^blob=//p' "$infofile")
  if git rev-parse --quiet --verify "refs/heads/$branch" >/dev/null; then
    echo "STOPP: branch $branch exists already - delete it: git branch -D $branch"; exit 1
  fi
  git switch --quiet -c "$branch" "$base"
  if ! git am --quiet "$(dirname "$infofile")"/*.patch; then
    git am --abort 2>/dev/null || true
    git switch --quiet "$base"
    git branch --quiet -D "$branch"
    echo "STOPP: the patches do not apply onto $base; nothing changed"; exit 1
  fi
  want="$(info "$infofile" tree)"
  if [ -n "$want" ]; then
    [ "$(git rev-parse "HEAD^{tree}")" = "$want" ] \
      || { echo "STOPP: result differs from the patch (tree $want) - check $branch"; exit 1; }
  fi
  while read -r bpath _before after; do
    [ "$(git rev-parse "HEAD:$bpath")" = "$after" ] \
      || { echo "STOPP: $bpath after the patch differs - check $branch"; exit 1; }
  done < <(sed -n 's/^blob=//p' "$infofile")
  git log --oneline "$base..HEAD"

  if [ "$release" = none ]; then
    tools/release.sh --merge-only --yes
  else
    tools/release.sh "$release" -m "$message" --yes
  fi
  mkdir -p "$ARCHIVE"
  mv -v --backup=numbered -- "$path" "$ARCHIVE/$(basename "$path" | sed 's/ ([0-9]*)//')"
  APPLIED+=("$branch")
  if [ "$release" = none ]; then
    echo "result: done, merged into $base without release ($(took "$unit_start"))"
  else
    echo "result: done, released as $release${planned:+ v$planned} ($(took "$unit_start"))"
  fi
  rm -rf "$dir"
  if [ "$release" != none ]; then
    [ "${line}" = "${FOUND[-1]}" ] || echo "further archives: run 'filetag update' again"
    break
  fi
done

# -- tidy the download folder --------------------------------------------------------
# Older browser copies of an archive that was applied in its newest copy are
# moved next to it into the releases folder - never deleted (owner's rule).
if [ ${#STALE[@]} -gt 0 ]; then
  step "move stale downloads to $ARCHIVE/stale"
  mkdir -p "$ARCHIVE/stale"
  for path in "${STALE[@]}"; do mv -v --backup=numbered -- "$path" "$ARCHIVE/stale/"; done
fi

step "done"
if [ ${#APPLIED[@]} -gt 0 ]; then echo "applied: ${APPLIED[*]}"; else echo "no patch applied"; fi
[ ${#SKIPPED[@]} -eq 0 ] || echo "applied before: ${SKIPPED[*]}"
[ ${#DECLINED[@]} -eq 0 ] || echo "not confirmed: ${DECLINED[*]}"
if [ ${#FOUND[@]} -gt 0 ]; then
  echo "Result: ${#APPLIED[@]} applied, $((${#SKIPPED[@]} + ${#DECLINED[@]})) skipped - $(took "$RUN_START") total"
fi
echo "log: $LOG"

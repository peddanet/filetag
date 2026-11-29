#!/usr/bin/env bash
# install.sh - install a pushed release tag of filetag for the normal user.
#
# Usage:  ./install.sh vX.Y.Z
#
# What it does (dev-conventions v23, section 5):
#   1. refuses anything but a tag vX.Y.Z that exists on origin (never the
#      working tree, never an unpushed tag)
#   2. exports exactly that tag with git archive into a mktemp -d folder
#   3. installs it into ~/.local/share/filetag/venv/ (creates the venv; a
#      venv whose Python vanished is rebuilt, unless a process still runs
#      from it - then it stops and says so)
#   4. links ~/.local/bin/filetag and ~/.local/bin/filetag-worker to the venv
#   5. checks that both commands report the version of the tag and asks
#      running jobs to switch to it after their current file (filetag reload)
# The same venv path is reused on every update, so a running job can switch
# to the new release at a safe point (live update). Nothing outside the
# venv, the two links and the temporary folder is written; the temporary
# folder is removed at the end.
# Runs as a normal user; needs no root privileges.
set -euo pipefail
cd "$(dirname "$0")"
if [[ ! -f tools/output.sh ]]; then
    echo "install.sh: tools/output.sh is missing" >&2
    exit 2
fi
# shellcheck source=tools/output.sh disable=SC1091  # path chosen at run time
source tools/output.sh

TOOL=filetag
COMMANDS=(filetag filetag-worker)
TAG="${1:-}"
DATA="${XDG_DATA_HOME:-}"
[[ "$DATA" == /* ]] || DATA="$HOME/.local/share"
VENV="$DATA/$TOOL/venv"
BIN="$HOME/.local/bin"

die() { printf '%s✘ install.sh: %s%s\n' "$R$B" "$*" "$X" >&2; exit 1; }

[[ "$TAG" =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]] || die "usage: ./install.sh vX.Y.Z (a release tag)"
VERSION="${TAG#v}"
START=$SECONDS
title "Install $TOOL $VERSION"

stage "[1/5] tag" "git ls-remote origin"
git rev-parse -q --verify "refs/tags/$TAG" >/dev/null || die "tag $TAG does not exist in this clone (git fetch --tags)"
remote="$(git ls-remote --tags origin "refs/tags/$TAG^{}" | cut -f1)"
[[ -n "$remote" ]] || remote="$(git ls-remote --tags origin "refs/tags/$TAG" | cut -f1)"
[[ -n "$remote" ]] || die "tag $TAG is not on origin - only pushed release tags are installed"
[[ "$remote" == "$(git rev-parse "$TAG^{commit}")" ]] || die "tag $TAG differs from origin"
pass "$TAG on origin" "$((SECONDS - START)) s"

stage "[2/5] export" "git archive into mktemp -d"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
git archive --format=tar "$TAG" | tar -x -C "$WORK"
pass "$(git rev-parse --short "$TAG^{commit}")" "$((SECONDS - START)) s"

stage "[3/5] venv" "$VENV"
if [[ -d "$VENV" ]] && ! "$VENV/bin/python" -c 'import sys' 2>/dev/null; then
    if pgrep -f "$VENV/" >/dev/null 2>&1; then
        die "the Python of $VENV is gone, but a process still runs from it - end it, then run install.sh again"
    fi
    note "the Python of $VENV is gone - the venv is rebuilt (it holds only installed packages)"
    rm -rf "$VENV"
fi
if [[ ! -d "$VENV" ]]; then
    mkdir -p "$(dirname "$VENV")"
    python3 -m venv "$VENV"
    detail "created $VENV with $(python3 --version)"
fi
"$VENV/bin/python" -m pip install --quiet --upgrade --disable-pip-version-check "$WORK"
pass "installed into the venv" "$((SECONDS - START)) s"

stage "[4/5] links" "$BIN"
mkdir -p "$BIN"
for cmd in "${COMMANDS[@]}"; do
    target="$BIN/$cmd"
    if [[ -e "$target" && ! -L "$target" ]]; then
        die "$target exists and is no link - move it away, then run install.sh again"
    fi
    ln -sfn "$VENV/bin/$cmd" "$target"
    detail "$target -> $VENV/bin/$cmd"
done
case ":$PATH:" in
    *":$BIN:"*) ;;
    *) note "$BIN is not on PATH yet - log out and in once" ;;
esac
pass "${#COMMANDS[@]} links" "$((SECONDS - START)) s"

stage "[5/5] version" "--version of every command"
for cmd in "${COMMANDS[@]}"; do
    reported="$("$BIN/$cmd" --version)"
    [[ "$reported" == "$cmd $VERSION" ]] || die "$cmd reports '$reported', expected '$cmd $VERSION'"
done
pass "$VERSION" "$((SECONDS - START)) s"
# running jobs switch to this release after their current file (live update);
# releases before 0.3.0 have no reload command, so a failure is only noted
"$BIN/filetag" reload || note "filetag reload failed - running jobs keep their release"

title "Result"
info "${G}${B}DONE${X}  $TOOL $VERSION installed  $(ts "$((SECONDS - START)) s")"

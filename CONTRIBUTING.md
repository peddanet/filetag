# Contributing

filetag follows the engineering conventions of the dev-conventions bundle
v24 (repository `peddanet/dev-conventions`, tag `v24`). The bundle files in
`tools/` and `tests/` that are listed in `tools/bundle.sha256` are copied
byte for byte and never edited here; check them with
`sha256sum -c tools/bundle.sha256`.

## Development setup

Once per clone, as normal user (writes only into the clone):

~~~bash
cd ~/Projects/filetag && python3 -m venv .venv && .venv/bin/pip install -e '.[dev]' && git config core.hooksPath .githooks
~~~

Git identity of every clone (and globally) - never a real address or host
name in a commit:

~~~bash
git config user.name peddanet && git config user.email 2825623+peddanet@users.noreply.github.com
~~~

## Local files of a developer

| Path on the machine | Written by | Sample in the repository | Needed for |
|---|---|---|---|
| `~/.config/filetag/privacy/denylist.txt` (mode 600) | the developer | `examples/privacy/denylist.sample.txt` | privacy gate: terms that must never enter the repository; without it the gate fails |
| `~/.config/filetag/privacy/allowlist.txt` (mode 600) | the developer | `examples/privacy/allowlist.sample.txt` | privacy gate: phrases in which a term is allowed; an address alone on a line is accepted as git identity |
| `~/.config/dev-conventions/release.conf` or `~/.config/filetag/release.conf` | the developer, optional | `examples/release.conf.sample` | answers given in advance for `tools/release.sh` and `tools/check.sh` |
| `~/.config/filetag/filetag.ini` (mode 600) | `filetag config init` / `config set`, or the developer | `examples/config.ini.sample` (equal to the shipped template `src/filetag/data/filetag.ini`, kept in step by a test) | defaults of `analyze` and `models` (host, model, frame options) |
| `.venv/` in the clone | `pip install -e '.[dev]'` | - (ignored by git) | development venv, activated by `tools/check.sh` itself |
| `.git/checked-gates`, `.git/release-state` | `tools/check.sh`, `tools/release.sh` | - | gate cache per tree, resume state of a release |

Copy the samples once and replace the invented terms with real ones
(normal user; `--update=none` never overwrites an existing list):

~~~bash
mkdir -p ~/.config/filetag/privacy && cp --update=none examples/privacy/denylist.sample.txt ~/.config/filetag/privacy/denylist.txt && cp --update=none examples/privacy/allowlist.sample.txt ~/.config/filetag/privacy/allowlist.txt && chmod 600 ~/.config/filetag/privacy/*.txt
~~~

Lists in the old place `~/.local/share/filetag/privacy/` are moved there by
the first run of the privacy gate. The folders of an installation
(`.config`, `.local/state`, `.local/share`, `.cache`) are explained in the
user guide, chapter "Folders".

## Branching model (git-flow)

| Branch | From | Into | Purpose |
|---|---|---|---|
| `main` | - | - | releases only; every release an annotated tag `vX.Y.Z` |
| `develop` | `main` | `main` | integration of finished features |
| `feature/<name>` | `develop` | `develop` (rebase + `--no-ff`) | one change |
| `hotfix/<name>` | `main` | `main` + `develop` | urgent fix of the released version, always a patch |

No manual commits on `main` or `develop`: they change only through
`tools/release.sh`. On `main` and `develop` only `git pull --ff-only`; never
a merging pull (it would make a foxtrot merge: the local commit becomes the
first parent and the server's features drop out of
`git log --first-parent`). An own commit that was not published after a
refused push is brought onto the server state with `git pull --rebase`.

Feature branches:

- Every feature branch has one owner, who alone pushes to it.
- The owner keeps it current by rebase, never by merging `develop` into it
  (on GitHub only "Update with rebase"):
  `git fetch origin && git rebase origin/develop`, once more before the
  pull request.
- After a rebase the owner pushes with `git push --force-with-lease`, and
  only to his own feature branch; never a forced push to `main` or
  `develop`.
- An outdated pull request is not merged: rebase, push, the same pull
  request runs its checks again. Reviews only on pull requests into
  `develop`.

Integration per transition: feature -> `develop` merge commit (`--no-ff`)
after the rebase; `develop` -> `main` merge commit `filetag X.Y.Z: <message>`
and tag, only through `tools/release.sh`; `main` -> `develop` after a
release fast-forward. Never squash, never "rebase and merge". After every release `main`, `develop` and the tag are
bit-identical (`tools/same-code.sh main develop vX.Y.Z`). The pre-push hook
runs all gates; never bypass it with `--no-verify`.

GitHub settings (by hand): classic protection of `main` and `develop`
without "Require a pull request", required checks `gates (3.12)` and
`gates (3.14)` with source GitHub Actions, `enforce_admins` on, no force
push, no deletion, "Require linear history" off, "Require branches to be up
to date before merging" on. Repository settings, "Pull Requests": "Allow
merge commits" on, "Allow squash merging" off, "Allow rebase merging" off.

## Quality gates (`tools/check.sh`)

| Gate | Tool | Pass |
|---|---|---|
| privacy | `tools/privacy_scan.py` | no listed term in files, paths, commit messages, tags or identities; every git address no-reply or allowed |
| shell | shellcheck | no finding (`install.sh`, `tools/*.sh`, hooks) |
| format | pycodestyle | no finding, line length 120 |
| lint | pylint | 10.00/10 incl. Google-style docstrings, line length 120 |
| types | mypy | no error |
| security | bandit | no finding |
| tests | pytest + coverage | all pass, no resource leak, branch coverage >= 90 % |

~~~bash
tools/check.sh                 # all gates; a gate that passed for this tree is skipped
tools/check.sh --fast          # without tests, while editing
tools/check.sh --only lint     # one gate
CHECK_FULL=1 tools/check.sh    # every gate again
~~~

The tests run in parallel (pytest-xdist, `TEST_WORKERS=free|all|<n>|ask`).
The tests of unchanged bundle files are skipped (`CHECK_BUNDLE_TESTS=1`
runs them).

## Installation of a release

`install.sh` installs only a pushed release tag into
`~/.local/share/filetag/venv/` and links `~/.local/bin/filetag` and
`~/.local/bin/filetag-worker` (normal user):

~~~bash
cd ~/Projects/filetag && ./install.sh vX.Y.Z && ~/.local/bin/filetag --version
~~~

## Integrating and releasing (`tools/release.sh`)

All steps run as a normal user. `tools/release.sh` looks at the current
branch and does what fits it; the quality gates always run before anything
is merged, and nothing is pushed or installed without a question.

| Current branch   | What the script does                                                   |
|------------------|------------------------------------------------------------------------|
| `feature/<name>` | rebase onto `develop`, gates, merge `--no-ff` into `develop`, then asks "Build the release now?" |
| `develop`        | release of the collected features: asks the part (default minor) and the release message |
| `hotfix/<name>`  | patch release into `main` and back into `develop`                       |
| `main`           | refused                                                                |

A release computes the version from the newest tag on `main` and the part
(`patch` 1.1.2 -> 1.1.3, `minor` -> 1.2.0, `major` -> 2.0.0; never edit
`__version__` by hand), sets the CHANGELOG heading, runs the gates, merges
into `main` with the message `filetag X.Y.Z: <release message>`, tags
`vX.Y.Z` with the same annotation, brings `develop` up to `main`, checks
with `tools/same-code.sh` that `main`, `develop` and the tag are
bit-identical and then asks before the push and before `./install.sh vX.Y.Z`.

### Feature (normal case)

~~~bash
cd ~/Projects/filetag
git switch develop && git pull --ff-only && git switch -c feature/<short-name>
# ... change code and tests, add a CHANGELOG line under [Unreleased] ...
tools/check.sh && git add -A && git commit -m "<what and why>"
tools/release.sh
~~~

Answer `n` to "Build the release now?" to collect further features on
`develop` (optionally push `develop`); answer `y` to release at once. To
release the collected features later:

~~~bash
git switch develop && tools/release.sh
~~~

### Hotfix

A hotfix starts from `main`, so that it never ships unreleased features of
`develop`; the script refuses a hotfix branch that contains them.

~~~bash
git switch main && git pull --ff-only && git switch -c hotfix/<short-name>
# ... fix, test, CHANGELOG line under [Unreleased] ...
tools/check.sh && git add -A && git commit -m "Fix: <what>"
tools/release.sh -m "<release message>"
~~~

If `develop` already holds changes that conflict with the fix (often the
CHANGELOG), the script stops after tagging, leaves `main` and the tag local
and prints how to finish the merge into `develop` by hand.

### Without questions

~~~bash
tools/release.sh minor -m "<release message>" --yes
~~~

`--yes` answers every question with yes (release, push, install) and needs
`-m`. `tools/release.sh --help` lists all options.

`tools/same-code.sh A B [C ...]` answers YES or NO for any branches, tags
or commits: equal tree hashes mean identical files, even though the commit
hashes of merges differ.

`tools/review.sh <base> <branch>` shows a branch against its base in
Beyond Compare before it is released: both sides as real copies in folders
named after ref and commit, with the ref, hash and subject in the title.

### Which part?

| Part | The change ... |
|---|---|
| `patch` | corrects wrong behaviour; only tests, scripts or documentation |
| `minor` | adds something usable; everything that worked before still works |
| `major` | makes something that worked before stop working or behave differently |

The effect decides, not the place of the change; several rows: the highest.

### Patches from outside

Patches delivered by Claude come as archive
`filetag-<kind>-<name>-vX.Y.Z.tar.gz` with the patches and `patch.info`
(branch, base and result hashes, part, planned version `version=X.Y.Z`,
release message). The version in the name and in `patch.info` is the
*planned* one; the release number itself is still computed by
`tools/release.sh` from the newest tag and the part, and `__version__` is
never part of a patch. `filetag update` checks before any change that the
planned version equals the newest tag on `origin/main` raised by the part;
if another release came first it stops and a new archive is needed. An
archive with `release=none` has no version (`filetag-<kind>-<name>.tar.gz`).
`filetag update` first installs a newer release if there is one, then asks
once per archive (`-y`: no question; `tools/release.sh` itself always runs
with `--yes`), checks the hashes, applies it with `git am` on its branch and
runs `tools/release.sh` with the part and message from `patch.info`.
The script is `src/filetag/data/apply-release.sh` (port of the bundle's
`reference/mediatools-apply-release.sh`); a stopped release is continued
with `filetag update --resume` or given up with `filetag update --abandon`.


### Gates before every push

`tools/check.sh` runs all gates, including `shell` (shellcheck over every
shell script; `sudo apt install shellcheck` once). It activates the
development venv `.venv` by itself, so no `source .venv/bin/activate` is
needed before it, before `git push` (pre-push hook) or before
`tools/release.sh`.

## Coding rules

1. One class per module; Google-style docstring on every module, class,
   method and function.
2. `filetag.protocol` and `filetag.core` use the standard library only.
   Heavy dependencies (speech recognition, embeddings) belong to the worker,
   as optional extras.
3. External programs are called with argument lists via `shutil.which`,
   never through a shell.
4. Collaborators are injected through the constructor; tests replace model
   backends by fakes. No test uses real archive material: test media are
   generated (`ffmpeg -f lavfi -i testsrc`).
5. Never delete user data: clean-up paths move files into a subfolder
   `geloescht` instead of removing them.
6. User guide (`docs/user-guide.md`) and developer guide
   (`docs/developer.md`, with UML) are updated with every change.
7. The repository never contains names of platforms, creators, folders,
   files or hosts of a real collection; such values live in the local files
   of the table "Local files of a developer".
8. Everything in the repository is English: messages, log lines, questions
   (`[y/N]`), comments, documentation, commit messages.

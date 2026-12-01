# Changelog

All notable changes are documented here. Format: [Keep a Changelog 1.1.0](https://keepachangelog.com/en/1.1.0/);
versions: [Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.10.0] - 2026-12-01

### Added

- `filetag listen VIDEO START-END ...` transcribes chosen windows of a
  recording on the host where it lies (`split.host`, else `analyze.host`;
  the recording is not copied): faster-whisper on the CPU (`int8`, all
  cores), loudness per 0.5 s and pauses (`silence` 20 dB, `quiet` 9 dB below
  the speech of the window). The output equals the prototype `aicd_listen`
  v2 line by line. One unit per window; a window transcribed before with
  the same model is read back, `--force` transcribes it again and moves the
  old file to `geloescht`. `--out FILE` writes all windows into one file on
  this machine.
- Worker action `filetag-worker listen VIDEO START-END ... [--model]
  [--language] [--pause] [--workdir] [--model-dir] [--force]`: transcripts
  in `<state folder>/split/<recording name>/listen-H_MM_SS-H_MM_SS-<model>.txt`,
  the speech model downloaded once into `~/.cache/filetag/whisper`.
- Settings `listen.model` (`small`), `listen.language` (`de`),
  `listen.pause` (5 s).

### Changed

- The distribution now requires `faster-whisper` (1.2.1 or newer, below 2)
  and `numpy`; `install.sh` installs them into the venv. This deviates from
  coding rule 2 of `CONTRIBUTING.md` (heavy dependencies as optional
  extras) by decision of the owner.

## [0.9.0] - 2026-11-30

### Added

- `filetag split VIDEO --timetable CSV --day DATE --stream-start UTC` splits a
  recording on the host where it lies (`split.host`, else `analyze.host`):
  timetable and fixes are read on this machine and sent to
  `filetag-worker segment --stdin`; the worker's progress is shown, its plan
  comes back as JSON. `--cut` cuts the pieces there.
- Rule R5: `--store worker|local|both` (setting `split.store`, `ask` asks in
  a terminal) decides where the pieces stay. `local` and `both` copy them to
  this machine (`--local-dir`, setting `split.local_dir`) and compare every
  copy by SHA-256; `local` then empties the transfer folder on the worker
  (rule R4). A local file with the same checksum is kept, a different one
  moves to `geloescht`.
- Worker action `filetag-worker pieces send|drop FOLDER NAME...`: sends one
  cut file, or deletes copied files - only names listed in `pieces.csv`,
  only in a transfer folder made by `segment --transfer`.
- `filetag-worker segment`: `--stdin` (timetable and fixes as JSON),
  `--transfer`, `--checksums`; `--workdir` is optional
  (`<state folder>/split/<name>`); `~` in paths is resolved on the worker.
- Database schema 3: table `segments`, one row per piece with the source of
  both boundaries (`picture`, `schedule`, `sound`, `hand`, `stream`), status,
  note and where the file is kept; schema 2 is migrated in place.
- Settings `split.host`, `split.model`, `split.tz`, `split.store`,
  `split.local_dir`.

## [0.8.0] - 2026-11-30

### Added

- `filetag-worker segment VIDEO --timetable CSV --day DATE --stream-start UTC
  --model M --workdir DIR` plans the split of a recording on the host where
  it lies: announcement cards found by frame text and frame class (picture
  search of the prototype `aicd_split` v12), boundaries moved into the pauses
  of the sound track, `fixes.csv` applied, pieces that cover the whole
  recording. Progress in units on standard error (`Talk n/N`, one result
  line per talk, `Result:` with counts and total time), the plan as JSON on
  standard output, `plan.csv` and `pieces.csv` in the work folder.
  `--cut` cuts the pieces without re-encoding; unchanged files are kept,
  changed and stale ones are moved to `geloescht` (older ones there become
  `<name>.~1~`), nothing is deleted or overwritten.
- Model answers of the picture search are cached in `<workdir>/frames.json`
  per model, prompt version and second; `--import-prototype FOLDER` takes
  over `ocr.json` and `kind.json` of `aicd_split` as answers of `--model`.
- Media adapters: sound levels, thumbnails, JPEG frames and stream-copy cuts
  through ffmpeg; every failure names ffmpeg's last error line.

### Fixed

- The stop words of the timetable titles are those of the verified prototype
  v12 again (the port of 0.3.0 had a different list, so words such as "ohne"
  counted as title words and moved anchors).

## [0.7.0] - 2026-11-30

### Added

- Patch archives carry their planned version: `filetag-<kind>-<name>-vX.Y.Z.tar.gz`
  and `version=X.Y.Z` in `patch.info`. `filetag update` lists it, shows it
  in the question and stops before any change when the release would get
  another number (another release came first) or name and `patch.info`
  disagree. Archives without a version (release=none, older deliveries)
  work as before.

### Changed

- `filetag update` works on its archives in units (dev-conventions v24):
  numbered list, `=== Archive n/N <file>` before each archive, one line
  `result: ...` with the duration per archive and
  `Result: <n> applied, <n> skipped - m:ss total` at the end; archives not
  confirmed are named.

## [0.6.0] - 2026-11-30

### Added

- `filetag models` gets actions: `show MODEL` (capabilities, family,
  parameters, quantisation, context length, notes for thinking models and
  models without vision), `pull MODEL` (download on the worker with
  progress), `rm MODEL` (after a question `[y/N]`, `-y` without), `ps`
  (loaded models and their share in GPU memory). `filetag models` alone
  still lists the installed models.
- `filetag models bench FILE... [--model M ...]`: the same files with one
  or more models (default 6 frames, thinking off), one result line per
  file and a comparison of total time, time per file, described frames,
  thinking leak and GPU share; nothing is stored in the database.
- A note when a model sits only partly in GPU memory (`bench`, `ps`), with
  the hint to `OLLAMA_IGPU_ENABLE=1` for integrated GPUs.
- Worker actions `ps`, `show`, `pull`, `rm`; arguments to a remote worker
  are quoted for its shell.

### Changed

- Examples in the documentation and comments use the placeholder host
  `gpu-box` instead of a real machine name.

## [0.5.0] - 2026-11-30

### Added

- Settings file `~/.config/filetag/filetag.ini` with the defaults of
  `filetag analyze` and `filetag models` (`analyze.host`, `analyze.model`,
  `analyze.interval`, `analyze.think_every`, `analyze.max_frames`); an
  option on the command line wins over the file. The commented template is
  shipped as `filetag/data/filetag.ini`, the sample as
  `examples/config.ini.sample`.
- `filetag config` (`show`, `path`, `init`, `set <section>.<key> <value>`):
  lists every setting with value and source, writes the template with mode
  600, changes one value and keeps the comments.
- Before the first file `filetag analyze` asks the worker for the model and
  notes a missing model, a worker without model list and a thinking model
  used with thinking off (prefer an `-instruct` tag).

### Changed

- The default model is `qwen3-vl:8b-instruct` (was `qwen3.8:27b`), on the
  controller and in the worker; set `analyze.model` for another one.
- `filetag analyze` prints in the look of the dev-conventions bundle v24
  ("work in units"): a title block with the list of files and their sizes,
  `▶ File n/N <name>` before the progress of each file, one result line
  `✔ PASS done: <title>` / `✘ FAIL failed: <cause>` / `– SKIP skipped: <why>`
  with the duration on the right, and a result block with the counts, the
  total time as clock reading (`15:40 total`) and every failed file with its
  cause. Colours in a terminal or with `FORCE_COLOR`, never with `NO_COLOR`;
  plain text in pipes and log files.
- CONTRIBUTING follows bundle v24: one owner per feature branch, rebase
  instead of merging `develop`, `--force-with-lease` only on the own feature
  branch, `git pull --ff-only` on `main`/`develop`, the GitHub settings for
  merge commits.

## [0.4.1] - 2026-11-30

### Fixed

- `filetag analyze` prints every line at once, so a log written with
  `| tee` keeps the order of file lines and progress lines.
- Titles made only of generic words ("Video Segment Summary") are asked for
  once more; the instruction for the title asks for what happens, who is
  seen and where.

### Changed

- The result line of each file names the described frames, e.g.
  `(4 of 6 frames)`, and a note names a model that thinks although thinking
  is off (a thinking variant), with the advice to use a variant without
  thinking.

## [0.4.0] - 2026-11-30

### Added

- `filetag forget --run N`: removes what a mistaken run registered (paths
  last seen by the run and files left without a path), never anything with
  an analysis or a tag; `--dry-run` only shows the counts, otherwise it asks
  `[y/N]` (`-y` answers yes) and first copies the database to
  `filetag.db.bak-<date>_<time>`.

### Changed

- `filetag analyze` prints for people: a heading with model and machine, the
  numbered list of files, `File n/N: <name>` before the progress of each
  file, the duration of each file and a result line with done, failed,
  skipped and the total time.

### Fixed

- Empty files (0 bytes) are skipped by `filetag analyze` instead of being
  sent to the worker.
- "the video duration cannot be read" now carries the last message of
  ffprobe, for example `moov atom not found`.

## [0.3.2] - 2026-11-30

### Fixed

- `.ts` and `.mts` files count as video only when their first packets carry
  the MPEG transport stream sync byte; TypeScript sources with these endings
  (for example `*.d.ts` in `node_modules`) are documents now and are no
  longer sent to the model.
- `filetag scan` and `filetag analyze` no longer enter hidden folders below
  the given folder (configuration, caches, browser extensions, the desktop
  trash); a hidden folder given as the folder itself is still walked.
- `filetag analyze` checks the worker and the model when three files in a
  row failed with the same error, and stops when the worker gives no model
  list or the model is missing, instead of trying every remaining file (an
  unreachable Ollama made a run fail on thousands of files). Faulty files
  alone do not stop the run.
- `filetag update` keeps a file of the same name in the releases folder
  (numbered backup) when it moves a used archive there, instead of
  overwriting it.

## [0.3.1] - 2026-11-29

### Fixed

- `filetag update` no longer stops on a patch archive that was applied
  before (for example by hand): when the result tree of its `patch.info` is
  already in the history of its base branch on origin, the archive is moved
  to the releases folder without a question and reported as
  "applied before".

## [0.3.0] - 2026-11-29

### Added

- `filetag update`: installs a newer release (with `install.sh` of the clone
  or with pip), applies and releases delivered patch archives
  (`filetag-feature-<name>.tar.gz`, `filetag-hotfix-<name>.tar.gz`) from
  `~/Downloads`, continues or gives up a stopped release (`--resume`,
  `--abandon`) and updates worker hosts over SSH (`--host`). Port of the
  bundle's `reference/mediatools-apply-release.sh`; older browser copies of an
  archive are moved, never deleted.
- Live update: `filetag reload` asks running jobs to switch to the installed
  release; `filetag analyze` checks after every stored file and continues as
  the new release (same process id, same arguments, analysed files skipped).
- `python -m filetag` runs the controller command line.
- `filetag.split`: logic for splitting a recording along a timetable, ported
  from the prototype `aicd_split` v12 - timetable and stream clock, talk
  boundaries from loudness values (all thresholds as settings), hand-set
  boundaries (`fixes.csv`), pieces that cover the whole stream. Short
  remainders are attached to a neighbouring piece instead of being dropped;
  a single pre-talk part is named `_0-<Label>`. Not yet reachable from the
  command line.

## [0.2.0] - 2026-11-29

### Added

- `filetag scan <folder>`: registers every regular file below a folder in
  the database `$FILETAG_HOME/filetag.db` with its provenance (path,
  device, inode, size, modification time) and a content fingerprint
  (SHA-256 over size, first and last 16 MiB). Files are only read.
  Filters `--ext` and `--exclude-ext`; symbolic links are not followed;
  folders named `geloescht` are not entered.
- Repeated scans read only new or changed files (same device, inode, size
  and modification time: no hashing). Paths that disappeared are flagged
  `missing_since`, never deleted; the check runs only after a complete
  scan without unreadable folders.
- Coarse file kind (`video`, `image`, `audio`, `document`, `other`) and
  MIME type from the extension, identical on Python 3.12 to 3.14.
- `filetag status`: files per kind, present and missing paths, last run.
- Database schema version 1: `runs`, `files`, `locations`, `tags` and the
  full-text index `fts` (SQLite FTS5).
- `filetag analyze`: describes video files from their images, on this machine
  or on a worker reached through SSH (`--host`). The model is selectable
  (`--model`); every n-th frame can use thinking (`--think-every`). Frames,
  transfer copy and temporary files stay in a private RAM folder and are
  removed after the job; a job carries no file name.
- Title, description, search tags and confirmed watermarks from the frame
  descriptions; a flagged frame stops the file without storing anything.
- `filetag models`, `filetag show`, `filetag search`;
  `filetag-worker models` and `filetag-worker job`.
- Database schema version 2: `analyses` and `captions`.

### Changed

- One distribution `filetag` instead of the four packages `filetag-protocol`,
  `filetag-core`, `filetag-worker` and `filetag-providers`: the parts are now
  the sub-packages `filetag.protocol`, `filetag.core`, `filetag.worker` and
  `filetag.providers` with one version in `src/filetag/__init__.py`. Every
  host installs the same package; the commands `filetag` and `filetag-worker`
  are unchanged. Development setup: `pip install -e '.[dev]'`.
- Development follows dev-conventions bundle v23: `tools/release.sh`
  (GitHub variant), `tools/same-code.sh`, `tools/review.sh`,
  `tools/output.sh`, `tools/answers.sh`, `tools/pytest_progress.py` and
  `tools/bundle_tests.py` byte for byte from the bundle (`tools/bundle.sha256`);
  `tools/check.sh` from the bundle template with the new gate `shell`, line
  length 120, a gate cache per tree and parallel tests; CI with one step per
  gate; `install.sh` installs a pushed release tag into
  `~/.local/share/filetag/venv/`.
- The privacy gate fails without local terms (only CI skips it), also scans
  tag annotations and checks every author, committer and tagger: an address
  must be a no-reply address or stand alone in the allow list. The lists
  moved to `~/.config/filetag/privacy/`; lists in the old place are moved on
  the first run. Samples in `examples/privacy/`.
- XDG folders: the database moves to `~/.local/state/filetag/filetag.db`,
  the private prompts to `~/.config/filetag/prompts/`. The first start of
  `filetag` moves both from `~/.local/share/filetag/`, never overwrites and
  reports every move. `FILETAG_HOME` still puts everything into one folder.

## [0.1.0] - 2026-11-17

### Added

- Monorepo with four packages: `filetag-protocol` (job and result format),
  `filetag-core` (controller), `filetag-worker` (analysis node),
  `filetag-providers` (model backends and their policy facts).
- Language rules for titles: English without tag, others `[<code>-<Name>]`,
  German additionally described in German.
- Flat-view file names `<title> [<tag>] [<id>]<ext>`, safe characters,
  at most 255 bytes.
- Provider profiles for Ollama, vLLM, Mistral, OpenAI, OpenRouter, Gemini,
  xAI and Anthropic with the date of the last policy check;
  `filetag-worker providers` marks facts older than 90 days.
- Worker health report (`filetag-worker health`).
- Quality gates (`tools/check.sh`), pre-push hook, GitHub Actions on Python
  3.12 and 3.14, release check for all package versions.

### Documentation

- User guide with step-by-step use cases, developer guide with UML
  (package, class and sequence diagrams), linear Git workflow (rebase and
  fast-forward only, no merge commits).
- Folder layout: all data below `~/.local/share/filetag`, launchers in
  `~/.local/bin`.

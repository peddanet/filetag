# User guide

Version 0.1.0 contains the building blocks; the unreleased version adds
the scan of a folder into the database and a first analysis of video files
from their images. Speech recognition and the flat view follow in later
versions. This guide grows with every release.

## Install

From a clone of the repository, as normal user (`install.sh` installs only a
release tag that is on GitHub):

~~~bash
cd ~/Projects/filetag && git fetch --tags && ./install.sh vX.Y.Z && ~/.local/bin/filetag --version
~~~

The same command installs controller and worker; which role a computer has
is decided by how it is used.

## Folders

filetag follows the XDG convention: each kind of file has its own base
folder, and filetag has one sub-folder in each.

| Folder | What lives there | Variable that moves it |
|---|---|---|
| `~/.config/filetag/` | settings, private prompts (`prompts/caption.txt`, `prompts/summary.txt`), `release.conf` of a developer, privacy lists of a developer | `XDG_CONFIG_HOME` |
| `~/.local/state/filetag/` | database `filetag.db`, later logs and run history | `XDG_STATE_HOME` |
| `~/.local/share/filetag/` | the installed release (`venv/`) | `XDG_DATA_HOME` |
| `~/.cache/filetag/` | files that can be made again (nothing yet) | `XDG_CACHE_HOME` |
| `~/.local/bin/` | the commands `filetag` and `filetag-worker` (links into the venv) | - |

A variable counts only when it holds an absolute path. `FILETAG_HOME` puts
database and prompts into one folder instead (tests, portable setups).

Versions before the XDG layout kept the database and the prompts in
`~/.local/share/filetag/`. The first start of a newer `filetag` moves them,
never overwrites an existing file, and prints one line per move on the
error output, e.g.
`filetag: moved /home/USER/.local/share/filetag/filetag.db -> /home/USER/.local/state/filetag/filetag.db`.
Back up `~/.config/filetag/` and `~/.local/state/filetag/`; the venv is
rebuilt by `install.sh`, the cache is expendable. More:
[XDG Base Directory Specification](https://specifications.freedesktop.org/basedir-spec/latest/).

## Use case: set the defaults (settings file)

Host, model and frame options of `filetag analyze` and `filetag models` come
from `~/.config/filetag/filetag.ini`; an option on the command line wins over
the file, a key missing in the file takes the built-in default. All commands
run as normal user and write only below `~/.config/filetag/`.

~~~bash
filetag config init
filetag config set analyze.host gpu-box
filetag config set analyze.model qwen3-vl:8b-instruct
filetag config
~~~

1. `filetag config init` writes the commented template (mode 600); an
   existing file is left unchanged.
2. `filetag config set <section>.<key> <value>` checks the value and changes
   only that line; the comments stay. `gpu-box` stands for the SSH name of
   your worker machine.
3. `filetag config` (the same as `filetag config show`) lists every setting,
   its value, its source (`file` or `default`) and what it means;
   `filetag config path` prints only the path of the file.

| Key | Default | Meaning |
|---|---|---|
| `analyze.host` | `local` | SSH destination of the worker; `local` = this machine |
| `analyze.model` | `qwen3-vl:8b-instruct` | Ollama model for the frames |
| `analyze.interval` | `5` | seconds between two frames |
| `analyze.think_every` | `6` | every N-th frame with thinking; 0 never, 1 always (only for models that can think) |
| `analyze.max_frames` | `0` | upper limit of frames per file; 0 = no limit |

An unknown key or a value that does not fit stops every command that reads
the file, with file, key and reason. A sample with every key is
`examples/config.ini.sample` in the repository.

Before the first file `filetag analyze` asks the worker for the model and
prints a note (`!`) when the model is not installed there, when the worker
gives no model list, or when the model is a thinking model used with
thinking off (`think_every` other than 1): such a model thinks anyway, loses
frames and is slow; prefer a variant without thinking (an `-instruct` tag).

## Use case: manage the models of a worker

All commands run as normal user on the controller; the worker talks to
its own Ollama. Without `--host` the host is `analyze.host` of the
settings.

~~~bash
filetag models
filetag models show qwen3-vl:8b-instruct
filetag models pull qwen3-vl:8b-instruct
filetag models ps
filetag models rm qwen3-vl:8b
~~~

| Command | What it does |
|---|---|
| `filetag models` (`list`) | installed models: name, size, short id, capabilities |
| `filetag models show MODEL` | capabilities, family, parameters, quantisation, context length; a note for thinking models and for models that cannot read images |
| `filetag models pull MODEL` | downloads the model on the worker; progress in steps of 10 % |
| `filetag models ps` | loaded models and the share in GPU memory, with a note below 100 % |
| `filetag models rm MODEL` | removes the model on the worker after a question `[y/N]`; `-y` without question |

## Use case: compare models

`filetag models bench` sends the same files to one or more models and
compares them; nothing is stored in the database. The defaults follow the
measurement of handover v6: at most 6 frames per file, thinking off.

~~~bash
filetag models bench ~/Videos/bench/*.mp4 --model qwen3-vl:8b-instruct --model qwen3-vl:8b
~~~

| Option | Meaning |
|---|---|
| `--model MODEL` | model to measure, repeatable; default `analyze.model` |
| `--host HOST` | worker; default `analyze.host` |
| `--max-frames N` | frames per file, default 6 |
| `--think-every N` | every N-th frame with thinking, default 0 (never) |
| `--interval S` | seconds between frames; default `analyze.interval` |

Each file ends with one result line (described frames, frames on which
the model thought although thinking was off, title, duration). The result
block lists per model: total time, fastest and slowest file, described
frames, the thinking leak and the share of the model in GPU memory.

**Integrated GPU.** When a model sits only partly in GPU memory, the run
prints a note. On a machine with an integrated GPU (for example an AMD
Radeon 890M) Ollama leaves that GPU out by default; its log then says
`dropping integrated GPU; to enable, set OLLAMA_IGPU_ENABLE=1`. Enable it
for the systemd service with a drop-in file. These commands need `sudo`,
because they write below `/etc/systemd/system` and restart a system
service; run them on the worker machine:

~~~bash
sudo mkdir -p /etc/systemd/system/ollama.service.d
printf '[Service]\nEnvironment="OLLAMA_IGPU_ENABLE=1"\n' | sudo tee /etc/systemd/system/ollama.service.d/igpu.conf
sudo systemctl daemon-reload
sudo systemctl restart ollama
~~~

Then `filetag models bench` again; `filetag models ps` should show
`100 % GPU`.

## Use case: split a conference recording along its timetable

A livestream of a conference room becomes one file per talk, with the
pauses and the talk around it in files of their own; together the files
cover the whole recording. `filetag split` runs the work on the computer
where the recording lies (`split.host`, else `analyze.host`); the recording
is not copied. Timetable and fixes are read on this machine.

~~~bash
filetag split ~/Videos/room1.mp4 --timetable ~/Videos/room1.csv --day 2026-11-19 --stream-start "2026-11-19 08:15:50" --prefix SEO2026 --event "SEO Day 2026"
~~~

Look at the lines `CHECK:` and at `plan.csv` in the work folder (columns
`status`, `note`); then cut:

~~~bash
filetag split ~/Videos/room1.mp4 --timetable ~/Videos/room1.csv --day 2026-11-19 --stream-start "2026-11-19 08:15:50" --prefix SEO2026 --event "SEO Day 2026" --cut --store both
~~~

| Option | Meaning |
|---|---|
| `VIDEO` | path of the recording on its host (`~` is resolved there) |
| `--timetable CSV` | on this machine: `start;end;speaker;title;kind`, local times, `kind` = `talk` or `break` |
| `--day`, `--stream-start` | date of the event and the stream start in UTC (yt-dlp `release_timestamp`) |
| `--fixes CSV` | on this machine: boundaries set by hand (`HH:MM;start;H:MM:SS`, `end`, `clip`, `part;...;Label`) |
| `--host`, `--model`, `--tz` | default `split.host`/`split.model` (empty: the `analyze` values), `split.tz` |
| `--workdir DIR` | work folder on the host of the recording, default `~/.local/state/filetag/split/<name>` there: `frames.json` (model answers, reused by the next run), `plan.csv`, `pieces.csv` |
| `--import-prototype DIR` | on the host of the recording: take over `ocr.json` and `kind.json` of `aicd_split`, answered by `--model` |
| `--no-sound` | boundaries from the picture only |
| `--cut` | cut the files (no re-encoding) |
| `--store worker\|local\|both` | where the pieces stay; default `split.store` (`ask`: the question comes in the terminal) |
| `--worker-dir DIR` | folder on the host of the recording, default `<workdir>/pieces` |
| `--local-dir DIR` | folder on this machine, default `<split.local_dir>/<name>` |

`local` copies the pieces here, compares each copy with the original by
SHA-256 and then removes the originals from the transfer folder on the
host of the recording; `both` copies and keeps them there. Cutting again
keeps unchanged files and moves changed or stale ones into the subfolder
`geloescht`; nothing of yours is deleted. Every split is recorded in the
database (table `segments`, with the source of every boundary).

The worker action behind it can also be called directly on the host of
the recording: `filetag-worker segment VIDEO --timetable CSV --day ...
--stream-start ... --model ...`; see `filetag-worker segment --help`.

## Use case: listen to critical stretches of a recording

Where the sound alone cannot decide a boundary (changeovers with speech,
warm-up talks, a panel), a transcript shows what is said and how loud it
is, second by second. `filetag listen` transcribes chosen windows on the
computer where the recording lies (`split.host`, else `analyze.host`) with
the speech model faster-whisper on its CPU; the recording is not copied.

~~~bash
filetag listen ~/Videos/room3.mp4 6:08:00-6:24:00 7:28:00-8:45:00 --out ~/Videos/room3-listen.txt
~~~

Every window starts with a header; then, sorted by position, one line per
spoken segment with its mean level and one per pause:

~~~text
=== window 6:08:00 - 6:24:00 (16.0 min) ===
6:08:00  [-33.2 dB] Lorem ipsum dolor sit amet.
6:11:28  pause quiet 8 s until 6:11:35
6:11:28  pause silence 7 s until 6:11:35
~~~

`silence` is 20 dB below the speech of the window, `quiet` 9 dB. A quiet
stretch is listed beside the silence it contains, and a line with a very
low level (about -70 dB) in a pause is text the model invented; both are
kept as in the verified prototype.

| Option | Meaning |
|---|---|
| `VIDEO` | path of the recording on its host (`~` is resolved there) |
| `START-END ...` | windows in `H:MM:SS` of the recording |
| `--host` | default `split.host`, then `analyze.host` |
| `--model`, `--language`, `--pause` | default `listen.model` (`small`), `listen.language` (`de`), `listen.pause` (5 s) |
| `--workdir DIR` | on the host of the recording, default `~/.local/state/filetag/split/<name>` there: one file `listen-H_MM_SS-H_MM_SS-<model>.txt` per window |
| `--force` | transcribe again; otherwise a window done before with the same model is read back |
| `--out FILE` | also write all windows into one file on this machine; an older file moves to `geloescht` |

The first run on a computer downloads the speech model into
`~/.cache/filetag/whisper` there (`small`: about 0.5 GB). The worker action
behind it: `filetag-worker listen VIDEO START-END ...`.

## Use case: check a worker

1. On the machine that will analyse files, run `filetag-worker health`.
2. Read the JSON report: `ok` is `true` when ffmpeg and ffprobe were found;
   `programs` shows their paths, `null` for a missing program.
3. Exit code 0 means ready, 1 means a program is missing.

## Use case: see which model backends may be used

1. Run `filetag-worker providers`.
2. Each line shows the provider id, `local` or `cloud`, the verdict for
   adult content (`permitted`, `risk`, `not_permitted`) and the date the
   provider's policy was last read.
3. A line ending in `STALE: check policy again` means the facts are older
   than 90 days; the exit code is then 1.

## Use case: preview the flat-view name of a file

1. Run `filetag name "Street food tour in Lisbon" --lang pt --id a3f9e1 --ext .mp4`.
2. The output is the name the file will get in the flat view:
   `Street food tour in Lisbon [pt-Portuguese] [a3f9].mp4`.
3. Rules: English or no speech gives no language tag; German gives
   `[de-German]`; a code without a known name gives `[<code>]`.

## Use case: register a folder in the database

The scan only reads files; it never moves, renames or changes them. It
runs as the normal user who can read the folder; no `sudo`.

1. Run `filetag scan /path/to/archive`.
2. On large folders a line `... 200 files`, `... 400 files` appears on the
   error channel every 200 files.
3. At the end two lines appear, for example:

   ~~~text
   scan done: 1234 files, 1230 new contents, 1234 new paths, 0 changed, 0 unchanged, 0 missing, 0 errors
   database: /home/USER/.local/state/filetag/filetag.db
   ~~~

   * *new contents*: files whose content was not known yet. Two hardlinks
     or copies of one file count as one content and two paths.
   * *changed*: known paths whose size, inode or modification time changed;
     they were read again.
   * *unchanged*: known paths that were not read again.
   * *missing*: known paths below the folder that no longer exist. They
     stay in the database with the time they went missing.
4. Exit code 0: all files read. Exit code 1: some files or folders could
   not be read (each one is named in a line `filetag: cannot read ...`)
   or the scan was interrupted with Ctrl+C. Exit code 2: the folder does
   not exist, or the database is from a newer filetag version.

Notes:

* Interrupting with Ctrl+C is safe. The work done so far is kept, and the
  next scan reads only what is still missing.
* After an interrupted scan, or when a folder could not be read, missing
  paths are not looked for; the summary then says `missing not checked`.
  This prevents files in an unreadable folder from being reported as gone.
* Symbolic links are not followed. Folders named `geloescht` are skipped,
  because filetag moves obsolete items there.
* Hidden folders below the given folder (name starting with a dot, for
  example `.config`, `.cache`, the desktop trash `.local/share/Trash` and
  `.Trash-1000` on removable drives) are skipped by `scan` and `analyze`. To
  include one, give it as the folder itself, for example
  `filetag scan ~/.hidden-videos`.
* Files ending in `.ts` or `.mts` count as video only when they start like
  an MPEG transport stream; TypeScript source files with the same endings
  count as documents.
* When three files in a row fail with the same error, `filetag analyze`
  asks the worker for its models. It stops when the worker or Ollama is not
  reachable or the model is missing, because every further file would fail
  the same way; fix the cause and run the same command again (analysed
  files are skipped). If the worker and the model are fine, the files
  themselves are faulty and the run goes on.

## Use case: scan only some file types

1. Only videos of two types:
   `filetag scan /path/to/archive --ext mp4 --ext mkv`
2. All files except two types:
   `filetag scan /path/to/archive --exclude-ext part --exclude-ext tmp`
3. Extensions are given with or without dot, in any case.

## Use case: keep the database somewhere else

1. For one command: `filetag scan /path/to/archive --db /path/to/test.db`.
2. For all commands: `export FILETAG_HOME=/path/to/folder`; the database is
   then `/path/to/folder/filetag.db` (and the prompts `/path/to/folder/prompts/`).

## Use case: see what the database holds

1. Run `filetag status`.
2. Example output:

   ~~~text
   database: /home/USER/.local/state/filetag/filetag.db (schema 1)
   files:    audio 3, document 12, image 410, other 7, video 802
   paths:    1240 present, 2 missing
   last run: 4 scan done 2026-11-18T09:12:03+00:00 2026-11-18T09:14:40+00:00
   ~~~

3. *last run* shows id, kind, state (`running`, `done`, `aborted`), start
   and end in UTC.

## Use case: undo a mistaken run

A run that went over the wrong folder (for example the whole home folder)
leaves many entries without any result. `filetag forget` removes them again.

1. Find the number of the run: `filetag status` shows the last run.
2. See what would be removed, without changing anything:

   ~~~bash
   filetag forget --run 2 --dry-run
   ~~~

   ~~~text
   Run 2: analyze, aborted, started 2026-11-29T15:31:52+00:00
     would remove 8624 paths and 6762 files without analysis or tag
     analyses, tags and the record of the run stay
   ~~~

3. Remove them: `filetag forget --run 2` asks `[y/N]` (`-y` answers yes),
   copies the database to `filetag.db.bak-<date>_<time>` next to it, then
   removes.

What is removed: paths whose last run is this run and whose file has no
analysis and no tag, then files left without any path. A file that has an
analysis or a tag is never removed, nor are its paths. Undo: put the backup
back in place of `filetag.db`. A run that is still running is refused.

## Use case: analyse a video on a second computer

The controller keeps the archive and the database; the worker only computes.

1. Install filetag on the controller and on the worker (the same package).
2. On the worker: install Ollama and a model that reads images.
3. Make sure `ssh WORKER true` works **without a password prompt**. filetag
   uses SSH keys only (`BatchMode=yes`).
4. List the models: `filetag models --host WORKER`. To make WORKER the
   default, run `filetag config set analyze.host WORKER` once.
5. Analyse one file:

   ~~~bash
   filetag analyze /path/to/video.mp4 --host WORKER
   ~~~

6. Read the result: `filetag show /path/to/video.mp4 --captions`.
7. Search all results: `filetag search "harbour"`.

The file is sent through the SSH connection into a private folder in the RAM
of the worker, under a random job id. File names and paths do not leave the
controller. The copy is removed at the end of the job.

| Option | Meaning |
|---|---|
| `--host WORKER` | SSH destination; default `analyze.host` of the settings (`local` = this machine) |
| `--model NAME` | model of this run; default `analyze.model` (`qwen3-vl:8b-instruct`) |
| `--interval S` | seconds between frames; default `analyze.interval` (5) |
| `--think-every N` | every N-th frame with thinking; `1` always, `0` never; default `analyze.think_every` (6) |
| `--max-frames N` | upper limit of frames per file; default `analyze.max_frames` (0 = none) |
| `--prompt FILE`, `--summary-prompt FILE` | own instructions for this run |
| `--force` | analyse again although this model already has a result |

Own instructions can also be kept in `~/.config/filetag/prompts/caption.txt`
and `~/.config/filetag/prompts/summary.txt`; they are used automatically, sent
only inside the job and never appear on a command line. Whatever the
instruction says, a frame answered with `FLAGGED` stops the file: nothing is
stored and the file needs a review by a person.

If a file fails, the run continues with the next file and ends with exit code 1.
Empty files (0 bytes) are skipped without being sent.

What a run prints (in a terminal with colours; in a pipe or log file plain
text, as here; `NO_COLOR=1` switches colours off, `FORCE_COLOR=1` on):

~~~text
══ Analysing 3 file(s) with qwen3-vl:8b-instruct on gpu-box ═══════════
  1  /home/USER/Videos/harbour.mp4  412.7 MiB
  2  /home/USER/Videos/market.mp4  88.1 MiB
  3  /home/USER/Videos/broken.mp4  1.2 GiB

▶ File 1/3 harbour.mp4
  sending file
  frame 1/6
  ...
  ✔ PASS  done: Boats leaving the harbour at dawn (6 of 6 frames) 0:17

▶ File 2/3 market.mp4
  – SKIP  skipped: already analysed with qwen3-vl:8b-instruct 0:00

▶ File 3/3 broken.mp4
  ✘ FAIL  failed: the video duration cannot be read (ffprobe: moov atom not found) 0:01

══ Result  FAILED  1 of 3 file(s) failed ═══════════════════════════════
  Result: 1 done, 1 failed, 1 skipped - 0:18 total
  failed: broken.mp4 (the video duration cannot be read (ffprobe: moov atom not found))
~~~

*(4 of 6 frames)* means two frames got no usable description and were left
out. A line `! <model> thought on N frame(s) although thinking was off`
means the model is a *thinking* variant that always thinks: it spends the
answer budget of a frame on thinking, frames get lost and the run is slow.
Use a variant without thinking, for example `qwen3-vl:8b-instruct` instead
of `qwen3-vl:8b` (which is the thinking variant in the Ollama library).

## Use case: update filetag

1. Run `filetag update` (normal user). It compares the installed release
   with the newest release tag on GitHub and installs a newer one - with
   `install.sh` of the clone `~/Projects/filetag` if there is one, else
   with pip into the running venv.
2. Patch archives `filetag-feature-<name>-vX.Y.Z.tar.gz` or
   `filetag-hotfix-<name>-vX.Y.Z.tar.gz` in `~/Downloads` are listed next,
   numbered and with the planned version (an archive that only merges has
   no version in its name). For each one filetag asks once (`-y`: no
   question), checks that the clone has the expected base and that the
   planned version is the version the release will get, applies the
   patches and releases them with `tools/release.sh`. Each archive ends
   with a line `result: ...`, the run with
   `Result: <n> applied, <n> skipped - m:ss total`. Used
   archives move to `~/.local/share/filetag/releases/`; older browser copies
   (`... (1).tar.gz`) move to its subfolder `stale/` - nothing is deleted.
3. `filetag update --host gpu-box` also brings the worker host up to the
   newest release (over SSH, with `filetag update --release-only` there).

| Option | Meaning |
|---|---|
| `--list` | only show installed and newest release and the waiting archives |
| `-y`, `--yes` | no questions |
| `--release-only` | only step 1 (a worker host without clone or archives) |
| `--host HOST` | also update that worker host (repeatable) |
| `--resume`, `--abandon` | continue or give up a release that `tools/release.sh` stopped |
| `--downloads DIR`, `--repo DIR` | other folders than `~/Downloads` and `~/Projects/filetag` |

Every run is logged in `~/.local/state/filetag/logs/apply-release_<time>.log`.

## Use case: a long analysis keeps running during an update

A running `filetag analyze` over many files does not need to be stopped for
an update. After installing, `filetag update` calls `filetag reload`, which
asks every running job to switch. A job looks for that request only after a
file is completely stored; then it asks the installed release for its
version and, if it is a newer one, continues as that release in the same
terminal with the same process id and the same arguments. Files analysed so
far are skipped, so the work goes on where it stopped.

~~~text
filetag reload --wait 120
job 41234 (analyze, 0.2.0, since 2026-11-29T21:03:11+00:00): switched 0.2.0 -> 0.3.0
~~~

Possible answers: `switched A -> B`, `kept: installed release is the running
one`, `kept: installed release does not answer (...)`, or `requested` while
the job is still working on its current file. The bookkeeping lives in
`~/.local/state/filetag/jobs/` (one `<pid>.job` file per running job).

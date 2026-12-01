# Developer guide

## Parts and dependencies

~~~mermaid
flowchart LR
  core["filetag.core<br/>controller, CLI filetag"] --> protocol["filetag.protocol<br/>Job, Result"]
  worker["filetag.worker<br/>analysis, CLI filetag-worker"] --> protocol
  worker --> providers["filetag.providers<br/>profiles, adapters"]
  worker -. HTTP .-> server[("inference server<br/>Ollama / vLLM / cloud")]
  core -. SSH or localhost .-> worker
~~~

The four parts are sub-packages of one distribution `filetag` with one
version. `filetag.core` never imports `filetag.worker`: the two meet only
through the protocol (JSON), so the worker can run on another machine.
Heavy dependencies of a part are optional extras of the distribution.

## Classes (UML)

~~~mermaid
classDiagram
  class Job {
    +str job_id
    +str kind
    +int size
    +str sha256
    +dict options
    +int protocol
    +to_json() str
    +from_json(text, supported) Job
  }
  class Result {
    +str job_id
    +str status
    +str model
    +str language
    +str title
    +str story
    +str story_de
    +list tags
    +str error
    +to_json() str
    +from_json(text, supported) Result
  }
  class Fields {
    +get(name, kind, required) Any
    +protocol(supported) int
  }
  class LanguageTagger {
    +normalise(code) str
    +title_tag(code) str
    +needs_german(code) bool
  }
  class FlatNamer {
    +int max_bytes
    +clean(title) str
    +build(title, tag, file_id, ext) str
  }
  class Cli {
    +Home home
    +run(argv) int
    +scan(args) int
    +status(args) int
  }
  class Profile {
    +str id
    +str kind
    +str api
    +str adult_content
    +date policy_checked
    +is_stale(today, max_age_days) bool
  }
  class ProfileRegistry {
    +builtin() ProfileRegistry
    +get(profile_id) Profile
    +stale(today) list
  }
  class Health {
    +report() dict
  }
  class WorkerCli {
    +run(argv) int
  }
  Job ..> Fields : parses with
  Cli --> Indexer
  Cli --> Home
  Result ..> Fields : parses with
  Cli --> LanguageTagger
  Cli --> FlatNamer
  ProfileRegistry o-- Profile
  WorkerCli --> Health
  WorkerCli --> ProfileRegistry
~~~

## Scan (UML)

~~~mermaid
classDiagram
  class Home {
    +Path root
    +database Path
    +ensure() Path
  }
  class Scanner {
    +set include
    +set exclude
    +frozenset skip_dirs
    +list errors
    +walk(root) Iterator~ScanEntry~
  }
  class ScanEntry {
    +str path
    +int device
    +int inode
    +int size
    +int mtime_ns
    +same_inode_state(other) bool
  }
  class Fingerprinter {
    +int chunk
    +digest(path, size) str
  }
  class KindClassifier {
    +classify(name) tuple
  }
  class Database {
    +start_run(kind, host, root, now) int
    +finish_run(run_id, status, now)
    +location(path) tuple
    +add_file(...) bool
    +put_location(entry, file_id, run_id, now)
    +seen(path, file_id, run_id, now)
    +mark_missing(root, run_id, now) int
    +status() dict
  }
  class Indexer {
    +scan(root) ScanSummary
  }
  class ScanSummary {
    +int seen
    +int new_files
    +int new_paths
    +int changed
    +int unchanged
    +int missing
    +bool missing_checked
    +bool aborted
    +line() str
  }
  Indexer --> Scanner
  Indexer --> Fingerprinter
  Indexer --> KindClassifier
  Indexer --> Database
  Indexer ..> ScanSummary : returns
  Scanner ..> ScanEntry : yields
  Database ..> ScanEntry : stores
~~~

Decision per path (`Indexer._register`):

~~~mermaid
flowchart TD
  A[path from Scanner] --> B{known and same device,<br/>inode, size, mtime?}
  B -- yes --> C[seen: update last_seen, no read]
  B -- no --> D[fingerprint: size + first and last 16 MiB]
  D -- read error --> E[record error; known path keeps its old state]
  D --> F[add_file: new content or last_seen]
  F --> G[put_location: path -> content]
~~~

After the walk, `mark_missing` sets `missing_since` on every location
below the root that this run did not see, but only when the walk was
complete (no Ctrl+C) and no folder was unreadable. Every 200 files the
transaction is committed, so an interrupted scan keeps its work.

The fingerprint reads at most 32 MiB per file. Two files of equal size
that differ only between the first and the last 16 MiB get the same id;
for media files this is unlikely (container headers and index data sit at
the ends), but it is a known limit.

## Database (schema version 1)

~~~mermaid
erDiagram
  runs ||--o{ locations : "last seen in"
  files ||--o{ locations : "lies at"
  files ||--o{ tags : has
  runs ||--o{ tags : "produced"
  runs {
    int id PK
    text kind
    text host
    text root
    text backend
    text model
    text prompt_version
    text started
    text finished
    text status
  }
  files {
    text id PK "fingerprint"
    int size
    text kind
    text mime
    text first_path
    text first_seen
    text last_seen
  }
  locations {
    text path PK
    text file_id FK
    int device
    int inode
    int size
    int mtime_ns
    text first_seen
    text last_seen
    int last_run FK
    text missing_since
  }
  tags {
    text file_id FK
    text tag
    text source "controlled or free"
    int run_id FK
  }
~~~

`fts` is an FTS5 table over `title`, `story`, `transcript` and `tags`,
keyed by `file_id`. The schema version is kept in `PRAGMA user_version`;
an older filetag refuses a newer database. Schema version 2 adds `analyses`
(one result per file, run and model: title, story, watermarks, statistics)
and `captions` (one row per analysed frame); version 3 adds `segments`
(one row per piece of a split recording: host and path of the recording,
name, kind, slot, start and end, the source of both boundaries -
`picture`, `schedule`, `sound`, `hand`, `stream` - status, note and where
the file is kept). Older versions are migrated in place. Shots,
transcripts and embeddings follow in later versions.

Times are ISO 8601 in UTC. Rows are never deleted by filetag.

## One job (sequence)

~~~mermaid
sequenceDiagram
  participant C as AnalysisRun (core)
  participant T as WorkerTransport
  participant J as JobRunner (worker)
  participant S as Workspace (RAM)
  participant A as Analyzer
  participant O as Ollama
  C->>T: run_job(job, path)
  T->>J: stdin: job line + file bytes (local or SSH)
  J->>S: enter: lock, clear leftovers, job folder
  J->>S: write and verify file (SHA-256)
  J->>A: run(job, file)
  loop every planned frame
    A->>A: cut frame with ffmpeg
    A->>O: image + instruction, thinking on every n-th frame
    O-->>A: description, watermarks
    A->>A: delete frame
  end
  A->>O: text only: segment summaries, then title, story, tags (JSON schema)
  O-->>A: text
  A-->>J: Result
  J->>S: exit: remove job folder
  J-->>T: stdout: Result JSON (stderr: progress without content)
  T-->>C: Result
  C->>C: store in one transaction, update search index
~~~

## Classes of the analysis (UML)

~~~mermaid
classDiagram
  class AnalysisRun { +videos(paths) +run(paths) int }
  class AnalysisRequest { +options() dict }
  class WorkerTransport { +command(action) +models() +run_job(job, path, progress) Result }
  class JobRunner { +run(source, output, log) int }
  class Workspace { +check_space(size) }
  class Analyzer { +run(job, video, folder) Result }
  class Settings { +times(duration) +wants_thinking(index) bool }
  class OllamaClient { +capabilities(model) +models() +generate(...) }
  class MediaTools { +duration(video) +frame(video, second, target) }
  AnalysisRun --> AnalysisRequest
  AnalysisRun --> WorkerTransport
  WorkerTransport ..> JobRunner : process
  JobRunner --> Workspace
  JobRunner --> Analyzer
  Analyzer --> Settings
  Analyzer --> OllamaClient
  Analyzer --> MediaTools
~~~

The job carries no file name. Instructions travel inside the job, so private
wording needs no place in the repository or on a command line. Long videos are
condensed in blocks of 30 captions before title and story are generated.

## Pipeline (video)

| Step | Method |
|---|---|
| Frames | 1 frame per second, scaled to 768 px width (ffmpeg) |
| Shot cuts | PySceneDetect, adaptive detector |
| Embeddings | SigLIP 2 for every frame; near-duplicates dropped |
| Clip captions | vision-language model, about 8 frames per call, within one shot |
| Transcript | faster-whisper with language detection |
| Story | language model: segment summaries, then the whole file |
| Title and tags | language model with JSON schema and a controlled vocabulary |

## Backend selection

1. `--cloud <provider>` given: that provider (frames and transcript text;
   whole video only with `--upload-video` and a provider that accepts it).
2. Otherwise the remote worker, if reachable (SSH and health check).
3. Not reachable: retry with growing intervals; after `fallback_after`
   (default 15 min) the local worker with a small model; back to the remote
   worker when it answers again.

## Worker without traces

* Files arrive over SSH in a RAM file system, mode 0700; names are
  pseudonymous job ids. The default is a private folder in `/dev/shm`;
  `FILETAG_WORK_ROOT` selects a tmpfs mounted with `noswap` once it exists.
* The work area is cleared after every job and at service start (the only
  deletion the tool performs: files it created itself in RAM).
* Only the result (JSON text) leaves the worker.

## Flat view

* `<title> [<code>-<Language>] [<id4>]<ext>` as hardlink to the original
  file on the same file system; English speech or none: no language tag.
* `<same name>.md`: generated companion text with story, chapters, tags,
  language, model, and the archive path, device, inode at analysis time.
* Extended attributes on the inode: `user.xdg.tags`, `user.xdg.comment`,
  `user.filetag.id`.
* Names that become obsolete (new title after re-analysis) are moved into
  the subfolder `geloescht` of the flat view, never removed.

## Update and live update (sequence)

`filetag update` runs the shipped script `src/filetag/data/apply-release.sh`
(dev-conventions bundle v24, chapters "<tool> update" and "Live update").
A long job registers in `<state>/jobs/`; its safe point is the moment after
a file's analysis is committed.

~~~mermaid
sequenceDiagram
    participant U as filetag update
    participant I as install.sh / pip
    participant R as filetag reload
    participant J as running filetag analyze (PID n)
    participant N as installed release
    U->>I: install vX.Y.Z into ~/.local/share/filetag/venv
    U->>R: reload
    R->>J: write jobs/n.restart
    J->>J: finish and commit the current file
    J->>N: python -m filetag --version
    N-->>J: filetag X.Y.Z
    J->>J: write jobs/n.answer "switched A -> X.Y.Z", end the run as done
    J->>N: os.execv(python -m filetag analyze ...) - same PID, same terminal
    N->>N: skip the analysed files, continue
~~~

Classes: `RunControl` (registration, request, answer, switch decision),
`SelfRestart` (from the bundle template `templates/selfrestart.py`: probe
and `os.execv`), `request_reload` and `running_jobs` for `filetag reload`.
The switch needs no schema change: the old run ends as `done` for the files
it handled, the new process starts its own run.

## Split along a timetable (`filetag.split`)

A side function: it cuts a long recording (a conference livestream) into
typed pieces that cover the stream without a gap. The package holds the
logic of the prototype `aicd_split` v12 (verified on three rooms, 31
talks); the media access is in `filetag.worker.media`. `filetag split`
(`filetag.core.split`) runs on the controller and starts the worker action
`filetag-worker segment` on the host of the recording (rule R3: the
recording is not copied). Timetable and fixes travel as JSON on the
worker's standard input (`--stdin`); its progress goes to the terminal, its
plan comes back as JSON on standard output.

~~~mermaid
sequenceDiagram
    participant C as filetag split (controller)
    participant W as filetag-worker (host of the recording)
    participant D as database (controller)
    C->>W: segment VIDEO --stdin [--cut --transfer | --outdir | --checksums]
    Note over W: picture, sound, fixes, pieces, cut
    W-->>C: plan as JSON (pieces, boundary sources, outdir, files with SHA-256)
    opt store local or both
        loop every piece
            C->>W: pieces send OUTDIR NAME
            W-->>C: bytes (hashed while written to NAME.part)
        end
        opt store local
            C->>W: pieces drop OUTDIR NAMES (transfer folder only)
        end
    end
    C->>D: run "split" + one segments row per piece
~~~

Where the cut pieces stay (rule R5, `--store` or `split.store`, asked in a
terminal when it is `ask`): `worker` keeps them on the host of the
recording; `local` cuts them into `<workdir>/transfer` (marked with
`.filetag-transfer`), copies them, compares the SHA-256 and then empties
the transfer folder (rule R4); `both` copies and keeps them. A local file
with the same checksum is kept; a different one moves to `geloescht`.
`filetag-worker pieces drop` refuses every folder without the marker and
every name that is not in its `pieces.csv`. With `split.host = local`
there is nothing to copy and the pieces stay where they are cut.

~~~mermaid
flowchart LR
    T[timetable.csv] --> C[StreamClock: clock time to position]
    C --> P[locate: card anchor, card bounds, picture start]
    P --> S[by_sound: starts and ends in pauses]
    S --> F[apply_fixes: fixes.csv]
    F --> M[mark_silent_pre: silent pre-programme joins the pause]
    M --> X[plan_pieces: contiguous pieces, names]
    X --> K[cut_pieces: stream copy, keep unchanged, park the rest]
~~~

| Module | Content |
|---|---|
| `timetable` | `Slot`, `parse_timetable`, `StreamClock` (time zone of the event, stream start in UTC); stop words of v12 |
| `frames` | prompts of v12, `FrameCache` (answers per model, prompt version and second in `frames.json`; import of the prototype's `ocr.json`/`kind.json`), `FrameModel`, `ollama_ask` |
| `picture` | `score`, `CardTracker` (thumbnail proposal), `Verifier` (model check, bisection), `locate`; all values in `PictureSettings` |
| `sound` | `silences` (dB below the speech level), `by_sound`, `is_silent`, `mark_silent_pre`; all thresholds in `SoundSettings` (were fixed in v12) |
| `fixes` | `parse_fixes`, `apply_fixes` for `fixes.csv` (`start`, `end`, `clip`, `part`) |
| `pieces` | `Talk` (with `start_source`, `end_source`, `clip_source`), `Piece`, `plan_pieces`, `pieces_csv` |
| `plan` | `SplitJob`, `plan_recording` (the order above), `plan_csv`, `boundary_sources`, `plan_json` |
| `cutter` | `cut_pieces`, `park`: unchanged files stay, changed and stale ones move to `geloescht` (`<name>.~N~` for older ones, never overwritten) |

Media adapters in `filetag.worker.media.MediaTools`: `levels` (ffmpeg,
mono, 8 kHz, s16le, RMS in dBFS per 0.5 s), `thumb` (64 x 36 grey),
`jpeg` (frame for the model), `cut` (`-c copy`, metadata, `-n`). Every
failure names the last line of ffmpeg's error output.

Rules of `plan_pieces`:

* stream start, pauses and stream end are `<prefix>_<HHMM>_Streambeginn`,
  `_Pause`, `_Streamende`; a talk is `<prefix>_<HHMM>_<speaker>_<title>_1-Vortrag`;
* speech before a talk is `_0-<Label>` with one part and `_0a-`, `_0b-` ...
  with several (owner's correction of 2026-11-28);
* a silent pre-programme belongs to the pause;
* W-4: a filler or part shorter than 20 s is attached to the previous piece
  (at the very start to the next one); v12 dropped it, so the stream end of
  room 3 (18 s) was missing. Talk pieces are never merged away.

Golden data:

* `tests/test_split.py` reproduces the owner's confirmed final cut of
  room 3 (27 files, invented speaker names);
* `tests/test_split_picture.py` reproduces anchor, card bounds, picture
  start and status of all 31 talks of the v12 runs from
  `tests/data/split/room<N>.json`: the model answers of those runs (frame
  classes unchanged, frame texts reduced to the timetable words they matched,
  names and titles replaced by invented words) and the exact thumbnail
  proposals, recovered from the rounded log lines. No model, no video.

## Listening windows (`filetag listen`)

Port of the prototype `aicd_listen` v2: transcript, loudness and pauses of
chosen windows, the evidence for boundaries where the sound alone fails
(changeovers with speech). `filetag listen` (`filetag.core.listen`) starts
`filetag-worker listen` (`filetag.worker.listen`) on the host of the
recording (`split.host`, else `analyze.host`; rule R3) and shows its
progress; the answer is JSON with the lines of every window.

~~~mermaid
sequenceDiagram
    participant C as filetag listen (controller)
    participant W as filetag-worker listen (host of the recording)
    participant F as ffmpeg
    participant M as faster-whisper (CPU, int8)
    C->>W: listen VIDEO START-END ... --model --language --pause
    loop every window (one unit)
        alt listen-<window>-<model>.txt exists and no --force
            W->>W: read it back ("kept")
        else
            W->>F: -ss START -t LEN, mono, 16 kHz, s16le to standard output
            F-->>W: samples (memory only, no file)
            W->>W: loudness per 0.5 s, pauses (20 dB silence, 9 dB quiet)
            W->>M: transcribe(float32 samples, beam 1, no VAD, no previous text)
            M-->>W: segments
            W->>W: window_lines, write the file (old one to geloescht with --force)
        end
    end
    W-->>C: JSON {workdir, model, windows: [{window, file, outcome, lines}]}
    C->>C: --out FILE: all lines in one file (prototype format)
~~~

| Module | Content |
|---|---|
| `filetag.split.listen` | standard library only (the controller imports it): `Window`, `parse_window`, `pauses`, `mean_db`, `window_lines`, `counts` |
| `filetag.worker.listen` | `loudness` (numpy, exact sum of squares), `whisper_model` (imported on first use: the import takes more than a second), `Transcriber`, `ListenAction` |
| `filetag.worker.media` | `pcm16`: the ffmpeg arguments of the prototype, output to a pipe instead of a WAV file |

The output equals the prototype line by line, including two weaknesses
kept on purpose (owner, 2026-11-30): a quiet stretch is listed beside the
silence it contains, and text the model invents in a pause stays (its level
shows it). Verified in the sandbox: prototype and port, both with the same
fake model, give identical files for a generated recording (same samples,
same levels, same pauses).

Deviation from coding rule 2 of `CONTRIBUTING.md` (owner's decision,
2026-11-30): faster-whisper and numpy are required dependencies of the
distribution, not an optional extra; `install.sh` installs no extras. The
controller still loads neither: `filetag.core` imports only the
standard-library part `filetag.split.listen`.

Tests: `tests/test_listen.py` compares the loudness with the prototype's
arithmetic and runs controller and worker with a fake model whose segments
depend on the samples. Transcripts of real recordings are not part of the
repository (private speech); the acceptance compares a window of room 3
with the prototype's transcript on the host of the recording.

## Workflow

Branching model, quality gates and coding rules: `CONTRIBUTING.md`.

Adding a provider: add `src/filetag/providers/profiles/<id>.json`
with the policy facts and the date they were read; `filetag-worker providers`
reports profiles whose facts are older than 90 days.

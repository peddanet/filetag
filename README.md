# filetag

Describe and tag files with AI models, then publish the result in a flat
view: one hardlink per file, named by a descriptive title, next to a
generated Markdown companion text, with tags in extended attributes of the
inode. Video is the first supported media type; others follow as
analysis modules of the worker.

Status: 0.1.0 - skeleton. Protocol, language rules, flat-view names,
provider profiles and the worker health report work; analysis follows.
Unreleased: `filetag scan` registers all files of a folder with their
provenance in the database; `filetag status` summarises it.

## Architecture

One distribution `filetag` with four parts. Every host installs all of
it; its configuration decides whether it acts as controller, worker or both.

~~~text
src/filetag/
  protocol/   job and result format (JSON), versioned
  core/       controller: scan, queue, database, language rules, flat view,
              backend selection                                  (CLI: filetag)
  worker/     media analysis: frames, shots, speech, embeddings;
              calls a model backend                              (CLI: filetag-worker)
  providers/  model backends (local servers, cloud APIs), profiles with
              policy facts, setup assistant
deploy/       configuration for a GPU host (inference server, RAM work area,
              service unit)
~~~

| Mode | controller | worker | model |
|---|---|---|---|
| remote GPU host (normal case) | archive host | GPU host | inference server on GPU host |
| local fallback | archive host | archive host | small model on archive host |
| cloud (explicit command only) | archive host | archive host | cloud provider |
| standalone GPU host | GPU host | GPU host | inference server on GPU host |

Principles:

* The archive is never changed; the flat view and companion texts are
  projections of the database and can be regenerated at any time.
* A worker receives files under pseudonymous ids only, in a RAM file
  system, and keeps nothing after the job.
* No cloud service is used without `--cloud <provider>` on the command
  line; each provider profile states its data use and content policy.

More: `docs/developer.md`.

## Folders

XDG layout: settings (`filetag.ini`, see `filetag config`) and private prompts in `~/.config/filetag/`, the
database in `~/.local/state/filetag/`, the installed release in
`~/.local/share/filetag/venv/`, the commands in `~/.local/bin/`. Details
and the one-time move from older versions: `docs/user-guide.md`, chapter
"Folders".

## Installation

Only pushed release tags, into a venv of the normal user, from a clone:

~~~bash
cd ~/Projects/filetag && git fetch --tags && ./install.sh vX.Y.Z && ~/.local/bin/filetag --version
~~~

`install.sh` creates `~/.local/share/filetag/venv/`, installs the tag there
and links `~/.local/bin/filetag` and `~/.local/bin/filetag-worker`
(`~/.local/bin` is on the `PATH` of a login shell). Controller and worker
are the same package.

## Update

`filetag update` installs a newer release (and applies delivered patch
archives on a developer machine); running analyses switch to the new release
after their current file. `filetag update --host kirechner` also updates a
worker host. Details: `docs/user-guide.md`, "Use case: update filetag".

## Documentation

* `docs/user-guide.md` - installation and use, step by step
* `docs/developer.md` - architecture with UML diagrams, development workflow
* `CONTRIBUTING.md` - branching model and quality gates

## Licence

MIT, see `LICENSE`.

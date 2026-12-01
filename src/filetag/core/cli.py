"""Command line of the controller (``filetag``)."""
from __future__ import annotations

import argparse
import os
import subprocess  # nosec B404 - runs the shipped update script with an argument list
import sys
from collections.abc import Callable, Sequence
from datetime import datetime
from importlib import resources
from typing import Any

from filetag import __version__
from filetag.core.analyze import AnalysisRequest, AnalysisRun, load_prompts
from filetag.core.bench import Bench, describe, gpu_note
from filetag.core.database import Database
from filetag.core.flatname import FlatNamer
from filetag.core.home import Home
from filetag.core.indexer import Indexer
from filetag.core.language import LanguageTagger
from filetag.core.output import Look, wants_colour
from filetag.core.runcontrol import RunControl, request_reload
from filetag.core.scanner import Scanner
from filetag.core.selfrestart import SelfRestart
from filetag.core.settings import KEYS, Settings
from filetag.core.listen import ListenCommand
from filetag.core.listen import add_parser as add_listen_parser
from filetag.core.split import SplitCommand
from filetag.core.split import add_parser as add_split_parser
from filetag.core.transport import LOCAL, WorkerTransport


class Cli:
    """Parses arguments and runs a sub-command.

    Attributes:
        tagger: Language rules.
        namer: Flat-view name builder.
        home: Data folder of the installation.
        restart: Restarter used by long jobs for the live update.
        runner: Starts the update script and returns its exit code.
        ask: Reads the answer to a question (``input``; tests replace it).
        argv: Arguments of the current command line.
    """

    def __init__(self, tagger: LanguageTagger | None = None, namer: FlatNamer | None = None,
                 home: Home | None = None, restart: SelfRestart | None = None,
                 runner: Callable[..., int] | None = None):
        """Inject the collaborators.

        Args:
            tagger: Language rules; default ``LanguageTagger()``.
            namer: Name builder; default ``FlatNamer()``.
            home: Folders; default ``Home()`` (XDG layout or ``$FILETAG_HOME``).
            restart: Restarter of long jobs; default ``SelfRestart`` with the
                arguments of the command line.
            runner: Runs the update script; default :func:`subprocess.call`.
        """
        self.tagger = tagger or LanguageTagger()
        self.namer = namer or FlatNamer()
        self.home = home or Home()
        self.restart = restart
        self.runner = runner or subprocess.call
        self.ask: Callable[[str], str] = input
        self.argv: list[str] = []

    @staticmethod
    def parser() -> argparse.ArgumentParser:
        """Build the argument parser.

        Returns:
            The parser.
        """
        parser = argparse.ArgumentParser(
            prog="filetag", description="Describe and tag files with AI models; "
            "publish them in a flat view.")
        parser.add_argument("--version", action="version", version=f"filetag {__version__}")
        sub = parser.add_subparsers(dest="command", required=True)
        name = sub.add_parser("name", help="show the flat-view name for a title")
        name.add_argument("title", help="descriptive title")
        name.add_argument("--lang", default=None, help="ISO 639-1 code of the speech")
        name.add_argument("--id", dest="file_id", required=True, help="hex id of the file")
        name.add_argument("--ext", default="", help="extension including the dot")
        scan = sub.add_parser("scan", help="register all files below a folder in the database")
        scan.add_argument("root", help="folder to scan; the files are only read, never changed")
        scan.add_argument("--ext", action="append", dest="include", metavar="EXT",
                          help="only files with this extension (repeatable); default: all")
        scan.add_argument("--exclude-ext", action="append", dest="exclude", default=[],
                          metavar="EXT", help="never files with this extension (repeatable)")
        scan.add_argument("--db", default=None, help="database file; default "
                          "~/.local/state/filetag/filetag.db")
        status = sub.add_parser("status", help="summarise the database")
        status.add_argument("--db", default=None, help="database file")
        analyze = sub.add_parser("analyze", help="describe video files with an AI model")
        analyze.add_argument("paths", nargs="+", help="video files or folders; only read")
        analyze.add_argument("--host", default=None,
                             help="SSH destination of the worker; default: analyze.host of the settings")
        analyze.add_argument("--worker", default=None, help="worker program on that host")
        analyze.add_argument("--model", default=None, help="model name; default: analyze.model")
        analyze.add_argument("--interval", type=float, default=None,
                             help="seconds between frames; default: analyze.interval (5)")
        analyze.add_argument("--think-every", type=int, default=None, metavar="N",
                             help="every N-th frame with thinking; 0 never, 1 always; "
                                  "default: analyze.think_every (6)")
        analyze.add_argument("--max-frames", type=int, default=None,
                             help="upper frame limit per file; 0 means none; default: analyze.max_frames (0)")
        analyze.add_argument("--prompt", default=None, help="file with the frame instruction")
        analyze.add_argument("--summary-prompt", default=None,
                             help="file with the summary instruction")
        analyze.add_argument("--force", action="store_true",
                             help="analyse again although a result of this model exists")
        analyze.add_argument("--db", default=None, help="database file")
        Cli._models_parser(sub)
        Cli._config_parser(sub)
        add_split_parser(sub)
        add_listen_parser(sub)
        show = sub.add_parser("show", help="show the newest analysis of a file")
        show.add_argument("file", help="path or start of the file id")
        show.add_argument("--captions", action="store_true", help="also print the frame texts")
        show.add_argument("--db", default=None, help="database file")
        search = sub.add_parser("search", help="search the analysed files")
        search.add_argument("query", help="search words (SQLite FTS5 syntax)")
        search.add_argument("--db", default=None, help="database file")
        update = sub.add_parser("update", help="install a newer release, apply delivered patch "
                                "archives; running jobs switch after their current file")
        update.add_argument("--list", action="store_true", help="only show what would be done")
        update.add_argument("-y", "--yes", action="store_true", help="no questions")
        update.add_argument("--release-only", action="store_true",
                            help="only install a newer release (worker hosts)")
        update.add_argument("--host", action="append", default=[], metavar="HOST",
                            help="also update the release on this worker host over SSH (repeatable)")
        update.add_argument("--downloads", default=None, metavar="DIR",
                            help="folder with patch archives; default ~/Downloads")
        update.add_argument("--repo", default=None, metavar="DIR",
                            help="clone of the repository; default ~/Projects/filetag")
        stop = update.add_mutually_exclusive_group()
        stop.add_argument("--resume", action="store_true",
                          help="continue a release that tools/release.sh stopped")
        stop.add_argument("--abandon", action="store_true",
                          help="give up a release that tools/release.sh stopped")
        Cli._add_maintenance(sub)
        return parser

    @staticmethod
    def _add_maintenance(sub: Any) -> None:
        """Add the sub-commands ``reload`` and ``forget`` to the parser.

        Args:
            sub: Sub-parser collection of the main parser.
        """
        forget = sub.add_parser("forget", help="remove what a run registered, as long as no "
                                "analysis or tag belongs to it (after a mistaken run)")
        forget.add_argument("--run", type=int, required=True, metavar="N",
                            help="number of the run (see filetag status)")
        forget.add_argument("--dry-run", action="store_true",
                            help="only show what would be removed")
        forget.add_argument("-y", "--yes", action="store_true", help="no question")
        forget.add_argument("--db", default=None, help="database file")
        reload = sub.add_parser("reload", help="ask running jobs to switch to the installed "
                                "release after their current file")
        reload.add_argument("--wait", type=float, default=0.0, metavar="SECONDS",
                            help="wait this long for the answers of the jobs (default 0)")

    @staticmethod
    def _models_parser(sub: Any) -> None:
        """Add the ``models`` sub-command.

        Args:
            sub: Sub-parsers of the main parser.
        """
        models = sub.add_parser("models", help="list, inspect, download, remove and compare models of a worker")
        models.add_argument("action", nargs="?", default="list",
                            choices=("list", "ps", "show", "pull", "rm", "bench"),
                            help="list (default): installed models; ps: loaded models and GPU share; "
                                 "show/pull/rm MODEL; bench FILE...: compare models on the same files")
        models.add_argument("names", nargs="*", metavar="NAME",
                            help="model (show, pull, rm) or video files (bench)")
        models.add_argument("--host", default=None,
                            help="SSH destination; default: analyze.host of the settings")
        models.add_argument("--worker", default=None, help="worker program on that host")
        models.add_argument("--model", action="append", default=[], dest="bench_models", metavar="MODEL",
                            help="bench: model to measure (repeatable); default analyze.model")
        models.add_argument("--max-frames", type=int, default=6, help="bench: frames per file (default 6)")
        models.add_argument("--think-every", type=int, default=0, metavar="N",
                            help="bench: every N-th frame with thinking (default 0, never)")
        models.add_argument("--interval", type=float, default=None,
                            help="bench: seconds between frames; default analyze.interval")
        models.add_argument("-y", "--yes", action="store_true", help="rm: no question")

    @staticmethod
    def _config_parser(sub: Any) -> None:
        """Add the ``config`` sub-command.

        Args:
            sub: Sub-parsers of the main parser.
        """
        config = sub.add_parser("config", help="show or change the settings file")
        config.add_argument("action", nargs="?", default="show", choices=("show", "path", "init", "set"),
                            help="show (default): every setting, its value and source; path: the "
                                 "file; init: write the commented template; set KEY VALUE: change one")
        config.add_argument("key", nargs="?", default=None, help="for set: <section>.<key>")
        config.add_argument("value", nargs="?", default=None, help="for set: the new value")

    def _db_path(self, given: str | None) -> str:
        """Choose the database file.

        Args:
            given: Value of ``--db`` or None.

        Returns:
            Path of the database file; the data folder is created if needed.
        """
        if given:
            return given
        self.home.ensure()
        return str(self.home.database)

    def scan(self, args: argparse.Namespace) -> int:
        """Run the ``scan`` sub-command.

        Args:
            args: Parsed arguments.

        Returns:
            0 clean, 1 with unreadable files or interrupted.
        """
        path = self._db_path(args.db)
        scanner = Scanner(include=args.include, exclude=args.exclude,
                          skip_paths=[path, path + "-journal", path + "-wal", path + "-shm"])
        with Database(path) as db:
            summary = Indexer(db, scanner, progress=lambda n: print(
                f"... {n} files", file=sys.stderr, flush=True)).scan(args.root)
        for where, message in summary.errors:
            print(f"filetag: cannot read {where}: {message}", file=sys.stderr)
        print(summary.line())
        print(f"database: {path}")
        return 1 if summary.errors or summary.aborted else 0

    def status(self, args: argparse.Namespace) -> int:
        """Run the ``status`` sub-command.

        Args:
            args: Parsed arguments.

        Returns:
            0.
        """
        path = self._db_path(args.db)
        with Database(path) as db:
            info = db.status()
        files = info["files"]
        print(f"database: {path} (schema {info['schema']})")
        print("files:    " + (", ".join(f"{k} {v}" for k, v in files.items()) or "none"))
        print(f"paths:    {info['paths']} present, {info['missing']} missing")
        last = info["last_run"]
        print("last run: " + ("none" if last is None else " ".join(str(v) for v in last)))
        return 0

    def forget(self, args: argparse.Namespace) -> int:
        """Run the ``forget`` sub-command.

        Shows the run and what would be removed; without ``--dry-run`` it asks
        (unless ``--yes``), copies the database next to itself and removes.

        Args:
            args: Parsed arguments.

        Returns:
            0 removed or nothing to do, 1 refused or not confirmed, 2 unknown run.
        """
        path = self._db_path(args.db)
        with Database(path) as db:
            info = db.run_info(args.run)
            if info is None:
                print(f"filetag: there is no run {args.run} (see filetag status)", file=sys.stderr)
                return 2
            paths, files = db.forget_run(args.run, dry_run=True)
            print(f"Run {info[0]}: {info[1]}, {info[2]}, started {info[3]}")
            print(f"  would remove {paths} paths and {files} files without analysis or tag")
            print("  analyses, tags and the record of the run stay")
            if info[2] == "running":
                print("filetag: the run is still running - end it first", file=sys.stderr)
                return 1
            if args.dry_run or (paths == 0 and files == 0):
                return 0
            if not args.yes:
                try:
                    answer = self.ask(f"Remove {paths} paths and {files} files of run "
                                      f"{args.run}? [y/N] ")
                except EOFError:
                    answer = ""
                if answer.strip().lower() not in ("y", "j"):
                    print("nothing removed")
                    return 1
            stamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
            backup = f"{path}.bak-{stamp}"
            db.backup(backup)
            print(f"backup:  {backup}")
            removed = db.forget_run(args.run)
        print(f"removed: {removed[0]} paths, {removed[1]} files")
        return 0

    @staticmethod
    def _say(line: str) -> None:
        """Print one line of the run at once.

        Standard output is block-buffered when it goes into a pipe or a file
        (``| tee log``); without flushing, these lines would appear after all
        progress lines, which go unbuffered to standard error.

        Args:
            line: Text to print.
        """
        print(line, flush=True)

    @staticmethod
    def _progress(event: dict[str, Any]) -> None:
        """Print one progress event of the worker, dim, below its file.

        Args:
            event: The event.
        """
        look = Look(wants_colour(sys.stderr))
        if event.get("event") in ("frame", "summary"):
            done, total = int(event.get("done", 0)) + 1, event.get("total", "?")
            print(look.detail(f"{event['event']} {done}/{total}"), file=sys.stderr, flush=True)
        elif event.get("event") == "receive" and event.get("done") == 0:
            print(look.detail("sending file"), file=sys.stderr, flush=True)

    def analyze(self, args: argparse.Namespace) -> int:
        """Run the ``analyze`` sub-command.

        Args:
            args: Parsed arguments.

        Returns:
            0 when all files are done, otherwise 1.
        """
        prompts = load_prompts(self.home, args.prompt, args.summary_prompt)
        settings = Settings(self.home.settings)
        given = {"analyze.host": args.host, "analyze.model": args.model,
                 "analyze.interval": args.interval, "analyze.think_every": args.think_every,
                 "analyze.max_frames": args.max_frames}
        value = {key: settings.get(key) if option is None else option for key, option in given.items()}
        args.host = value["analyze.host"]
        request = AnalysisRequest(str(value["analyze.model"]), float(str(value["analyze.interval"])),
                                  int(str(value["analyze.think_every"])), int(str(value["analyze.max_frames"])),
                                  args.force, prompts)
        control = RunControl(self.home.ensure(), "analyze", self.argv,
                             self.restart or SelfRestart(self.argv))
        control.register()
        try:
            with Database(self._db_path(args.db)) as db:
                run = AnalysisRun(db, WorkerTransport(args.host, args.worker), request,
                                  self._progress, self._say, look=Look(wants_colour(sys.stdout)))
                code = run.run(args.paths, checkpoint=control.switch_wanted)
        finally:
            control.unregister()
        if run.switched:
            print("filetag: switching to the installed release; "
                  "the analysed files are skipped", file=sys.stderr)
            control.switch()
        return code

    def models(self, args: argparse.Namespace) -> int:
        """Run the ``models`` sub-command.

        Args:
            args: Parsed arguments.

        Returns:
            0 on success; 1 when a benchmark file failed or ``rm`` was not
            confirmed; 2 when names are missing.
        """
        settings = Settings(self.home.settings)
        transport = WorkerTransport(args.host or str(settings.get("analyze.host")), args.worker)
        if args.action in ("show", "pull", "rm", "bench") and not args.names:
            what = "video files" if args.action == "bench" else "a model name"
            print(f"filetag: models {args.action} needs {what}", file=sys.stderr)
            return 2
        if args.action == "bench":
            interval = args.interval or float(str(settings.get("analyze.interval")))
            requests = [AnalysisRequest(model, interval, args.think_every, args.max_frames, True)
                        for model in (args.bench_models or [str(settings.get("analyze.model"))])]
            return Bench(transport, self._progress, self._say,
                         Look(wants_colour(sys.stdout))).run(args.names, requests)
        if args.action == "list":
            for item in transport.models():
                features = ",".join(item.get("capabilities", []))
                print(f"{item.get('name', ''):<28} {item.get('size', 0) / 1e9:6.1f} GB  "
                      f"{item.get('id', ''):<12}  {features}")
            return 0
        if args.action == "ps":
            return self._loaded(transport)
        for name in args.names:
            code = self._manage(transport, args.action, name, args.yes)
            if code:
                return code
        return 0

    @staticmethod
    def _loaded(transport: WorkerTransport) -> int:
        """Print the loaded models with their GPU share.

        Args:
            transport: Way to the worker.

        Returns:
            0.
        """
        loaded = transport.ask("ps")
        if not loaded:
            print("no model loaded")
        for item in loaded:
            print(f"{item.get('name', ''):<28} {item.get('size', 0) / 1e9:6.1f} GB  "
                  f"{item.get('gpu_percent', 0):3d} % GPU")
            note = gpu_note(str(item.get("name", "")), int(item.get("gpu_percent", 0)))
            if note:
                print(Look(wants_colour(sys.stdout)).note(note))
        return 0

    def _manage(self, transport: WorkerTransport, action: str, name: str, yes: bool) -> int:
        """Run ``show``, ``pull`` or ``rm`` for one model.

        Args:
            transport: Way to the worker.
            action: ``show``, ``pull`` or ``rm``.
            name: Model name.
            yes: ``rm`` without a question.

        Returns:
            0, or 1 when ``rm`` was not confirmed.
        """
        if action == "show":
            for line in describe(transport.ask("show", name)):
                print(line)
            return 0
        if action == "rm" and not yes:
            where = "this machine" if transport.host == LOCAL else transport.host
            answer = self.ask(f"remove the model {name} from {where}? [y/N] ").strip().lower()
            if answer not in ("y", "j", "yes", "ja"):
                print(f"not removed: {name}")
                return 1
        if action == "pull":
            print(f"downloading {name} on {transport.host} ...", flush=True)
        transport.ask(action, name, show_progress=action == "pull")
        print(f"{'downloaded' if action == 'pull' else 'removed'}: {name}")
        return 0

    def config(self, args: argparse.Namespace) -> int:
        """Run the ``config`` sub-command.

        Args:
            args: Parsed arguments.

        Returns:
            0, or 2 when ``set`` lacks its key or value.
        """
        settings = Settings(self.home.settings)
        path = self.home.settings
        if args.action == "path":
            print(path)
        elif args.action == "init":
            written = settings.init()
            print(f"{'written' if written else 'exists, left unchanged'}: {path}")
        elif args.action == "set":
            if args.key is None or args.value is None:
                print("filetag: config set needs a key and a value, e.g. "
                      "filetag config set analyze.host gpu-box", file=sys.stderr)
                return 2
            old = settings.set(args.key, args.value)
            print(f"{args.key}: {old} -> {args.value}  ({path})")
        else:
            state = "" if path.is_file() else "  (not there; built-in defaults; create it with: filetag config init)"
            print(f"settings: {path}{state}")
            for key in KEYS:
                value = settings.get(key.dotted)
                print(f"  {key.dotted:<22} {value!s:<24} {settings.source[key.dotted]:<8} {key.help}")
        return 0

    def show(self, args: argparse.Namespace) -> int:
        """Run the ``show`` sub-command.

        Args:
            args: Parsed arguments.

        Returns:
            0, or 1 when nothing is known about the file.
        """
        reference = os.path.realpath(args.file) if os.path.exists(args.file) else args.file
        with Database(self._db_path(args.db)) as db:
            file_id = db.resolve(reference)
            found = db.latest_analysis(file_id or "")
        if not found:
            print("filetag: no analysis of this file", file=sys.stderr)
            return 1
        print(f"title:      {found['title']}\nmodel:      {found['model']}")
        print(f"watermarks: {', '.join(found['watermarks']) or 'none'}")
        print(f"analysed:   {found['created']}\n\n{found['story']}")
        if args.captions:
            for second, thinking, text in found["captions"]:
                print(f"\n[{second:8.1f} s{' T' if thinking else ''}] {text}")
        return 0

    def search(self, args: argparse.Namespace) -> int:
        """Run the ``search`` sub-command.

        Args:
            args: Parsed arguments.

        Returns:
            0 with hits, otherwise 1.
        """
        with Database(self._db_path(args.db)) as db:
            hits = db.search(args.query)
        for file_id, title, path in hits:
            print(f"{file_id[:8]}  {title}\n          {path}")
        return 0 if hits else 1

    def update(self, args: argparse.Namespace) -> int:
        """Run the ``update`` sub-command: the shipped script ``data/apply-release.sh``.

        Args:
            args: Parsed arguments.

        Returns:
            Exit code of the script.
        """
        options: list[str] = []
        for flag, given in (("--list", args.list), ("--yes", args.yes),
                            ("--release-only", args.release_only), ("--resume", args.resume),
                            ("--abandon", args.abandon)):
            if given:
                options.append(flag)
        for host in args.host:
            options += ["--host", host]
        for flag, value in (("--downloads", args.downloads), ("--repo", args.repo)):
            if value:
                options += [flag, value]
        env = dict(os.environ, FILETAG_VENV=sys.prefix, FILETAG_VERSION=__version__)
        with resources.as_file(resources.files("filetag") / "data" / "apply-release.sh") as script:
            return self.runner(["bash", str(script), *options], env=env)

    def reload(self, args: argparse.Namespace) -> int:
        """Run the ``reload`` sub-command.

        Args:
            args: Parsed arguments.

        Returns:
            0.
        """
        answers = request_reload(self.home.root, wait=args.wait)
        if not answers:
            print("no running job")
        for job, answer in answers:
            print(f"job {job.pid} ({job.command}, {job.version}, since {job.started}): {answer}")
        return 0

    def split(self, args: argparse.Namespace) -> int:
        """Run the ``split`` sub-command.

        Args:
            args: Parsed arguments.

        Returns:
            0 on success, 1 when the worker or a copy failed.
        """
        return SplitCommand(Settings(self.home.settings), self._db_path(args.db), self.ask).run(args)

    def listen(self, args: argparse.Namespace) -> int:
        """Run the ``listen`` sub-command.

        Args:
            args: Parsed arguments.

        Returns:
            0 on success, 1 when the worker failed.
        """
        return ListenCommand(Settings(self.home.settings)).run(args)

    def run(self, argv: Sequence[str]) -> int:
        """Run the command line.

        Args:
            argv: Arguments without the program name.

        Returns:
            Exit code.
        """
        self.argv = list(argv)
        args = self.parser().parse_args(self.argv)
        try:
            handler = {"scan": self.scan, "status": self.status, "analyze": self.analyze,
                       "models": self.models, "show": self.show, "search": self.search,
                       "update": self.update, "reload": self.reload,
                       "forget": self.forget, "config": self.config, "split": self.split,
                       "listen": self.listen}.get(args.command)
            if handler is not None:
                return handler(args)
            tag = self.tagger.title_tag(args.lang)
            print(self.namer.build(args.title, tag, args.file_id, args.ext))
        except (ValueError, OSError, RuntimeError) as exc:
            print(f"filetag: {exc}", file=sys.stderr)
            return 2
        return 0


def main() -> int:
    """Console entry point.

    Returns:
        Exit code.
    """
    cli = Cli()
    for line in cli.home.migrate():
        print(f"filetag: {line}", file=sys.stderr)
    return cli.run(sys.argv[1:])

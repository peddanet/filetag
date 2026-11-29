#!/usr/bin/env python3
"""Refuse a push that contains terms which allow conclusions about the data.

The terms are never part of the repository - a list of them would itself
reveal what it protects. They come from two local files of the developer:

* the deny list ``~/.config/filetag/privacy/denylist.txt``
  (``$XDG_CONFIG_HOME/filetag/...`` when that variable is an absolute path):
  one term per line, ``#`` starts a comment. Put names of platforms,
  creators, folders and hosts there that must never appear in the repository.
* the allow list ``allowlist.txt`` next to it (same format). Allowed phrases
  are blanked out before the search, so a listed term stays forbidden
  everywhere except inside an allowed phrase - e.g. the term ``level`` with
  the allowed phrase ``sea level``. An e-mail address that stands alone on a
  line of the allow list is also accepted as a git identity.

Scanned are the contents of all tracked files (PDFs via ``pdftotext`` if
installed), the tracked file paths, all commit messages and tag annotations,
and the identities (author, committer, tagger) of the whole history: every
e-mail address must be a no-reply address (``*@users.noreply.github.com``,
``noreply@github.com``, ``noreply@anthropic.com``) or stand alone in the
allow list, and no name or address may contain a listed term. Matching
ignores case; a term must not be part of a longer word (``cat`` does not
match ``concatenate``).

Without any local term the scan fails (exit 2): a gate must never pass
because its input is missing. Only CI (``CI=true``), which has no local
lists, skips it. Lists in the old place ``~/.local/share/filetag/privacy/``
(``$FILETAG_HOME/privacy/``) are moved once to the new place; nothing is
overwritten and every move is reported.

Exit codes: 0 clean (or skipped in CI), 1 findings, 2 no terms or usage error.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

MIN_LENGTH = 3
NOREPLY = re.compile(r"(^[^@\s]+@users\.noreply\.github\.com$)|(^noreply@github\.com$)|(^noreply@anthropic\.com$)",
                     re.IGNORECASE)
IDENTITY_FORMAT = "%an%x09%ae%x09%cn%x09%ce"


class PrivacyScan:
    """Collects local terms and searches the repository for them.

    Attributes:
        repo: Repository root.
        terms: Terms to search for (lower case).
        pattern: Compiled alternation of all terms, or None.
        allowed: Compiled alternation of the allowed phrases, or None.
        allowed_count: Number of allowed phrases.
        allowed_addresses: E-mail addresses that stand alone in the allow list (lower case).
        findings: ``(location, term)`` pairs.
    """

    def __init__(self, repo: str, terms: list[str], allowed: list[str] | None = None):
        """Prepare the search.

        Args:
            repo: Repository root.
            terms: Terms to search for.
            allowed: Phrases in which a term is permitted; a line that is one
                e-mail address also permits that address as git identity.
        """
        self.repo = repo
        self.terms = sorted({t.strip().lower() for t in terms if len(t.strip()) >= MIN_LENGTH},
                            key=len, reverse=True)
        self.pattern = re.compile(
            r"(?<![a-z0-9])(" + "|".join(re.escape(t) for t in self.terms) + r")(?![a-z0-9])",
            re.IGNORECASE) if self.terms else None
        phrases = sorted({a.strip() for a in allowed or [] if a.strip()}, key=len, reverse=True)
        self.allowed = re.compile("|".join(self._phrase(a) for a in phrases),
                                  re.IGNORECASE) if phrases else None
        self.allowed_count = len(phrases)
        self.allowed_addresses = {a.lower() for a in phrases if re.fullmatch(r"[^@\s]+@[^@\s]+", a)}
        self.findings: list[tuple[str, str]] = []

    @staticmethod
    def _phrase(text: str) -> str:
        """Build the regular expression of one allowed phrase.

        Word boundaries are required only where the phrase begins or ends
        with a letter or digit, so ``fine-tune`` does not cover ``refine-tune``
        while ``key=`` may be followed by anything.

        Args:
            text: Allowed phrase.

        Returns:
            Regular expression.
        """
        start = r"(?<![a-z0-9])" if text[0].isalnum() else ""
        end = r"(?![a-z0-9])" if text[-1].isalnum() else ""
        return start + re.escape(text) + end

    @staticmethod
    def list_dir(environ: dict[str, str] | None = None) -> Path:
        """Return the folder of the local lists.

        Args:
            environ: Environment; default ``os.environ``.

        Returns:
            ``$XDG_CONFIG_HOME/filetag/privacy`` or ``~/.config/filetag/privacy``.
        """
        env = os.environ if environ is None else environ
        base = env.get("XDG_CONFIG_HOME", "")
        root = Path(base) if base and os.path.isabs(base) else Path.home() / ".config"
        return root / "filetag" / "privacy"

    @staticmethod
    def old_list_dir(environ: dict[str, str] | None = None) -> Path:
        """Return the folder of the lists before the XDG layout.

        Args:
            environ: Environment; default ``os.environ``.

        Returns:
            ``$FILETAG_HOME/privacy`` or ``~/.local/share/filetag/privacy``.
        """
        env = os.environ if environ is None else environ
        home = env.get("FILETAG_HOME") or str(Path.home() / ".local" / "share" / "filetag")
        return Path(home) / "privacy"

    @staticmethod
    def move_old_lists(old: Path, new: Path) -> list[str]:
        """Move lists of the old layout into the new folder, never overwriting.

        Args:
            old: Folder of the old layout.
            new: Folder of the new layout.

        Returns:
            One line per move or per file left in place.
        """
        report = []
        for name in ("denylist.txt", "allowlist.txt"):
            source, target = old / name, new / name
            if not source.is_file():
                continue
            if target.exists():
                report.append(f"kept {source}: {target} exists already")
                continue
            new.mkdir(mode=0o700, parents=True, exist_ok=True)
            shutil.move(str(source), str(target))
            target.chmod(0o600)
            report.append(f"moved {source} -> {target}")
        if old.is_dir() and not any(old.iterdir()):
            old.rmdir()
            report.append(f"removed empty folder {old}")
        return report

    @staticmethod
    def read_list(path: Path) -> list[str]:
        """Read a local list.

        Args:
            path: File of the list.

        Returns:
            Entries without comments and empty lines; empty if the file is missing.
        """
        try:
            with open(path, encoding="utf-8") as handle:
                return [entry for entry in (line.split("#", 1)[0].strip() for line in handle) if entry]
        except FileNotFoundError:
            return []

    def _git(self, *args: str) -> str:
        """Run a git command in the repository.

        Args:
            *args: git arguments.

        Returns:
            Standard output.
        """
        git = shutil.which("git") or "git"
        return subprocess.run([git, "-C", self.repo, *args], capture_output=True, text=True,
                              errors="surrogateescape", check=True).stdout

    def _text_of(self, path: str) -> str | None:
        """Return the searchable text of a tracked file.

        Args:
            path: Path relative to the repository.

        Returns:
            Text, or None for binary files that cannot be converted.
        """
        full = os.path.join(self.repo, path)
        with open(full, "rb") as handle:
            data = handle.read()
        if path.lower().endswith(".pdf"):
            tool = shutil.which("pdftotext")
            if tool is None:
                print(f"warning: pdftotext missing, not scanned: {path}", file=sys.stderr)
                return None
            return subprocess.run([tool, full, "-"], capture_output=True, text=True,
                                  errors="replace", check=False).stdout
        if b"\0" in data:
            return None
        return data.decode("utf-8", errors="replace")

    def _search(self, location: str, text: str) -> None:
        """Record every term found in a text.

        Args:
            location: Where the text comes from.
            text: Text to search.
        """
        if self.pattern is None:
            return
        for number, line in enumerate(text.splitlines(), 1):
            if self.allowed is not None:
                line = self.allowed.sub(lambda m: " " * len(m.group(0)), line)
            for match in self.pattern.finditer(line):
                self.findings.append((f"{location}:{number}", match.group(1)))

    def identities(self) -> set[tuple[str, str, str]]:
        """Collect every identity of the history.

        Returns:
            ``(role, name, address)`` of authors, committers and taggers.
        """
        found: set[tuple[str, str, str]] = set()
        for line in self._git("log", "--all", f"--format={IDENTITY_FORMAT}").splitlines():
            parts = line.split("\t")
            if len(parts) == 4:
                found.add(("author", parts[0], parts[1]))
                found.add(("committer", parts[2], parts[3]))
        tags = self._git("for-each-ref", "refs/tags", "--format=%(taggername)%09%(taggeremail)")
        for line in tags.splitlines():
            name, _, address = line.partition("\t")
            if address:
                found.add(("tagger", name, address.strip("<>")))
        return found

    def check_identities(self) -> None:
        """Record identities with a non no-reply address or a listed term."""
        for role, name, address in sorted(self.identities()):
            if not NOREPLY.match(address) and address.lower() not in self.allowed_addresses:
                self.findings.append((f"identity {role} {name}", address))
            self._search(f"identity {role}", f"{name} {address}")

    def run(self) -> int:
        """Scan files, paths, messages and identities.

        Returns:
            0 clean, 1 findings, 2 no local terms.
        """
        if self.pattern is None:
            if os.environ.get("CI") == "true":
                print("privacy scan skipped in CI: no local terms")
                return 0
            print(f"privacy scan failed: no local terms in {self.list_dir() / 'denylist.txt'}", file=sys.stderr)
            print("copy the samples: cp --update=none examples/privacy/*.sample.txt (see CONTRIBUTING.md)",
                  file=sys.stderr)
            return 2
        for path in self._git("ls-files", "-z").split("\0"):
            if not path:
                continue
            self._search(f"path {path}", path)
            text = self._text_of(path)
            if text is not None:
                self._search(path, text)
        self._search("commit messages", self._git("log", "--all", "--format=commit %h%n%B"))
        tags = self._git("for-each-ref", "refs/tags", "--format=%(refname:short)%0a%(contents)")
        self._search("tag annotations", tags)
        self.check_identities()
        for location, term in self.findings:
            print(f"{location}: {term}")
        print(f"privacy scan: {len(self.terms)} term(s), {self.allowed_count} allowed phrase(s), "
              f"{len(self.findings)} finding(s)")
        return 1 if self.findings else 0


def main() -> int:
    """Command-line entry point.

    Returns:
        Exit code.
    """
    repo = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    folder = PrivacyScan.list_dir()
    for line in PrivacyScan.move_old_lists(PrivacyScan.old_list_dir(), folder):
        print(line)
    deny = PrivacyScan.read_list(folder / "denylist.txt")
    allow = PrivacyScan.read_list(folder / "allowlist.txt")
    return PrivacyScan(repo, deny, allow).run()


if __name__ == "__main__":
    sys.exit(main())

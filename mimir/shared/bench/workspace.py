"""The one door to a bench's paths: the workspace resolved once (``realpath``), every path
named relative to it with ``/``, and ``code.paths`` (files, directories or globs) read as
the files they cover. A path outside the workspace raises ``BenchError``."""

from __future__ import annotations

import glob
import os
import re
from dataclasses import dataclass

from .errors import BenchError

# Directories a directory entry of code.paths never descends into.
SKIPPED_DIRS = frozenset({".git", ".hg", ".svn", "__pycache__", ".mimir", "node_modules"})
_GLOB = set("*?[")


def is_elf(path: str) -> bool:
    """Whether *path* is a compiled program or library."""
    try:
        with open(path, "rb") as fh:
            return fh.read(4) == b"\x7fELF"
    except OSError:
        return False


def is_pattern(entry: str) -> bool:
    """Whether a code.paths entry is a glob rather than one path."""
    return bool(_GLOB & set(entry))


def pattern_regex(pattern: str) -> re.Pattern:
    """A glob as ``glob.glob(recursive=True)`` reads it: ``*`` and ``?`` stay within one
    directory, ``**/`` spans any number of them."""
    out, i = [], 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif pattern[i] == "*":
            out.append("[^/]*")
            i += 1
        elif pattern[i] == "?":
            out.append("[^/]")
            i += 1
        elif pattern[i] == "[" and (end := pattern.find("]", i + 1)) > i:
            inside = pattern[i + 1:end]
            out.append("[" + ("^" + inside[1:] if inside.startswith("!") else inside) + "]")
            i = end + 1
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    return re.compile("".join(out) + r"\Z")


@dataclass(frozen=True)
class Workspace:
    """The tree a bench measures, as its resolved directory, and the bench's own files
    (``files``, ``{bench.dir}`` in its commands) once it is a bench's."""

    root: str
    files: str = ""

    def of_files(self, files: str) -> "Workspace":
        return Workspace(self.root, files)

    @classmethod
    def at(cls, root: str) -> "Workspace":
        real = os.path.realpath(os.path.expanduser(root))
        if not os.path.isdir(real):
            raise BenchError(f"the workspace {root} is not a directory")
        return cls(real)

    def rel(self, path: str) -> str:
        """*path* (absolute, or relative to the root) relative to the root, its directories
        resolved and its last component kept: a tracked link stays that link."""
        full = os.path.abspath(os.path.join(self.root, os.path.expanduser(path)))
        full = os.path.join(os.path.realpath(os.path.dirname(full)), os.path.basename(full))
        rel = os.path.relpath(full, self.root)
        if rel == os.pardir or rel.startswith(os.pardir + os.sep):
            raise BenchError(f"{path} is outside the workspace {self.root}",
                             hint="A bench measures and edits files of its workspace only.")
        return "." if rel == "." else rel.replace(os.sep, "/")

    def path(self, rel: str) -> str:
        """The absolute path of a workspace-relative *rel*."""
        return os.path.join(self.root, *rel.split("/"))

    def entry(self, entry: str) -> str:
        """A code.paths entry relative to the root, a glob's literal head resolved."""
        if not is_pattern(entry):
            return self.rel(entry)
        parts = entry.replace(os.sep, "/").split("/")
        head = next(i for i, p in enumerate(parts) if is_pattern(p))
        base = self.rel("/".join(parts[:head]) or ".") if head else "."
        rest = "/".join(parts[head:])
        return rest if base == "." else f"{base}/{rest}"

    def expand(self, entries: list[str]) -> list[str]:
        """The files *entries* cover now, relative and sorted: a file, every file under a
        directory, every file a glob matches (``**`` spans directories)."""
        out: set[str] = set()
        for raw in entries:
            entry = self.entry(raw)
            if is_pattern(entry):
                for hit in glob.glob(self.path(entry), recursive=True):
                    if os.path.isfile(hit):
                        out.add(self.rel(hit))
                continue
            full = self.path(entry)
            if os.path.isdir(full):
                out.update(self._walk(full))
            elif os.path.lexists(full):
                out.add(entry)
        return sorted(out)

    def _walk(self, top: str) -> set[str]:
        found: set[str] = set()
        for d, dirs, names in os.walk(top):
            dirs[:] = sorted(x for x in dirs if x not in SKIPPED_DIRS)
            found.update(self.rel(os.path.join(d, n)) for n in names)
        return found

    def covers(self, entries: list[str], rel: str) -> bool:
        """Whether the workspace-relative file *rel* falls under *entries*, existing or not."""
        for raw in entries:
            entry = self.entry(raw)
            if is_pattern(entry):
                if pattern_regex(entry).match(rel):
                    return True
            elif rel == entry or entry == "." or rel.startswith(entry.rstrip("/") + "/"):
                return True
        return False

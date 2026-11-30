"""Writing a file so that a reader sees the old content or the new one, never half.

Each write goes through a temporary file of its own in the target's directory and is
renamed into place. The temporary name is unique per call, so concurrent writers of
the same file never share one.
"""
from __future__ import annotations

import json
import os
import tempfile
from typing import Any


def read_json(path: str, default: Any = None) -> Any:
    """What *path* holds as JSON; *default* when it is missing, unreadable or not JSON
    (a file another process writes can be half there)."""
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default


def read_text(path: str, default: str | None = None) -> str | None:
    """The text of *path*, undecodable bytes replaced; *default* when it cannot be read."""
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except OSError:
        return default


def _umask() -> int:
    """This process's umask, read without setting it (``os.umask`` sets it for every
    thread at once, if only for an instant)."""
    try:
        with open("/proc/self/status", encoding="ascii") as fh:
            for line in fh:
                if line.startswith("Umask:"):
                    return int(line.split()[1], 8)
    except (OSError, ValueError, IndexError):
        pass
    return 0o022


def write_text(path: str, text: str, *, newline: str | None = None,
               keep_mode: bool = False) -> None:
    """Replace *path* with *text*. Raises on failure, leaving *path* untouched.

    The file is the owner's alone (``0600``), as state should be, unless *keep_mode*:
    then it keeps the mode it had, or a new one gets what the umask gives, as a file a
    user's own tools write would (a script stays executable).
    """
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    mode = None
    if keep_mode:
        try:
            mode = os.stat(path).st_mode & 0o7777
        except OSError:
            mode = 0o666 & ~_umask()
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=f".{os.path.basename(path)}.",
                               suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline=newline) as fh:
            fh.write(text)
        if mode is not None:
            os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def write_json(path: str, data: Any, *, trailing_newline: bool = False,
               **dump_kwargs: Any) -> None:
    """Replace *path* with *data* as JSON; *dump_kwargs* go to ``json.dumps``."""
    text = json.dumps(data, **dump_kwargs)
    write_text(path, text + "\n" if trailing_newline else text)


def replace_symlink(link: str, target: str) -> None:
    """Point *link* at *target*, replacing whatever *link* was, in one rename."""
    directory = os.path.dirname(os.path.abspath(link))
    tmp = os.path.join(directory, f".{os.path.basename(link)}.{os.getpid()}.tmp")
    if os.path.lexists(tmp):
        os.unlink(tmp)
    os.symlink(target, tmp)
    os.replace(tmp, link)

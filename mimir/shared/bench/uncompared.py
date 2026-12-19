"""What a run writes and nothing holds to the reference: an edit that breaks only such a
file is accepted. Found once, at the baseline, from the files themselves: those under
``{trial.outputs}`` that are no field, and the workspace's written since the run began."""

from __future__ import annotations

import os
import shlex
import time

from .config import BenchConfig
from .runner import cases_of, field_files, outputs_dir, read_text
from .workspace import SKIPPED_DIRS, Workspace

# Where the walk of the workspace stops: a warning is not worth minutes on a parallel filesystem.
_WALK_FILES = 50_000
_WALK_S = 5.0
_NAMED = 6
# Past this a file the check command names is data, not a script to read names in.
_SCRIPT_BYTES = 512 * 1024
MARK = "run.began"


def mark(trial_dir: str) -> None:
    """Leave in *trial_dir* the file whose date is the run's beginning."""
    with open(os.path.join(trial_dir, MARK), "w", encoding="utf-8"):
        pass


def _began(trial_dir: str) -> float | None:
    """When the run began by the filesystem's own clock: the mark's date, else that of what
    the node wrote last before its first draw (the build's result, or the machine's facts)."""
    for name in (MARK, os.path.join("results", "build.-.0"), "machine.txt"):
        try:
            return os.stat(os.path.join(trial_dir, name)).st_mtime
        except OSError:
            continue
    return None


def _written(ws: Workspace, since: float) -> list[str]:
    """The workspace's files written after *since*, hidden ones and caches aside."""
    out: list[str] = []
    seen, until = 0, time.monotonic() + _WALK_S
    for d, dirs, names in os.walk(ws.root):
        dirs[:] = sorted(x for x in dirs if x not in SKIPPED_DIRS and not x.startswith("."))
        for n in names:
            path = os.path.join(d, n)
            try:
                if not n.startswith(".") and os.lstat(path).st_mtime > since:
                    out.append(os.path.relpath(path, ws.root).replace(os.sep, "/"))
            except OSError:
                continue
        seen += len(names)
        if seen > _WALK_FILES or time.monotonic() > until:
            break
    return sorted(out)


def _check_text(ws: Workspace, cmd: str) -> str:
    """The check command with the text of the scripts it names, where a file it reads is named."""
    texts = [cmd]
    try:
        argv = shlex.split(cmd)
    except ValueError:
        return cmd
    for arg in argv:
        path = os.path.join(ws.root, arg)
        if "{" not in arg and os.path.isfile(path) and os.path.getsize(path) <= _SCRIPT_BYTES:
            texts.append(read_text(path))
    return "\n".join(texts)


def files(ws: Workspace, cfg: BenchConfig, trial_dir: str) -> list[str]:
    """The files trial *trial_dir*'s run wrote that no comparison reads."""
    raw = cfg.check.raw if cfg.check else {}
    cmd = cfg.check.cmd if cfg.check else ""
    out: set[str] = set()
    if "{trial.outputs}" not in cmd and "{trial.dir}" not in cmd:
        for case in cases_of(cfg):
            root = outputs_dir(trial_dir, case.name)
            compared = field_files(root, raw)
            for d, _dirs, names in os.walk(root):
                rels = (os.path.relpath(os.path.join(d, n), root) for n in names if not n.startswith("."))
                out.update("{trial.outputs}/" + rel for rel in rels if rel not in compared)
    if (since := _began(trial_dir)) is not None:
        read = _check_text(ws, cmd) if cmd else ""
        own = os.path.realpath(ws.files) + os.sep if ws.files else ""
        out.update(rel for rel in _written(ws, since)
                   if os.path.basename(rel) not in read and not ws.covers(list(cfg.code_paths), rel)
                   and not (own and os.path.realpath(ws.path(rel)).startswith(own)))
    return sorted(out)


def warning(ws: Workspace, cfg: BenchConfig, trial_dir: str) -> str:
    """What the baseline says of the files nothing compares; "" when every one is."""
    found = files(ws, cfg, trial_dir)
    if not found:
        return ""
    more = f" and {len(found) - _NAMED} more" if len(found) > _NAMED else ""
    return (f"the run writes {', '.join(found[:_NAMED])}{more}, which nothing compares with the reference: a trial "
            "that breaks only that is accepted. If it is part of the answer, write it under {trial.outputs} as .npy "
            "or .npz, give its element type in [check] raw, or read it in [check] cmd")

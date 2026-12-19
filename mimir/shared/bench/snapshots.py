"""A bench's code as content: each file's bytes stored once, as ``blobs/<sha256>``; a snapshot
is the manifest naming them (``{rel: sha}``, None for a file absent then). A restore writes
only the files that differ, every one staged before any is put in place. Diffs and the
three-way merge read the blobs."""

from __future__ import annotations

import contextlib
import difflib
import hashlib
import os
import tempfile
from collections.abc import Sequence
from difflib import SequenceMatcher

from ..atomic import read_json, write_json
from .errors import BenchError
from .workspace import Workspace

Files = dict[str, str | None]
_STAGED = ".mimir_restore_tmp"


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def put_blob(blobs: str, data: bytes) -> str:
    """Store *data* once under *blobs*; its sha256."""
    sha = digest(data)
    path = os.path.join(blobs, sha)
    if os.path.isfile(path):
        return sha
    try:
        os.makedirs(blobs, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=blobs, prefix=".incoming-")
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.replace(tmp, path)
    except OSError as exc:
        raise BenchError(f"cannot store a blob in {blobs}: {exc}",
                         hint="Check the bench directory is writable and has space.") from exc
    return sha


def read_blob(blobs: str, sha: str) -> bytes:
    try:
        with open(os.path.join(blobs, sha), "rb") as fh:
            return fh.read()
    except OSError as exc:
        raise BenchError(f"blob {sha[:12]} is missing from {blobs}: {exc}",
                         hint="A bench clean removed what a manifest still names, or the bench was moved in part.") from exc


def _content(ws: Workspace, rel: str) -> bytes | None:
    try:
        with open(ws.path(rel), "rb") as fh:
            return fh.read()
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise BenchError(f"cannot read {rel}: {exc}") from exc


def take(ws: Workspace, blobs: str, rels: Sequence[str]) -> Files:
    """The files *rels* (workspace-relative) as they are now; one absent maps to None."""
    out: Files = {}
    for rel in sorted({ws.rel(r) for r in rels}):
        data = _content(ws, rel)
        out[rel] = None if data is None else put_blob(blobs, data)
    return out


def save(path: str, files: Files, **meta: object) -> None:
    """Write the manifest *files* at *path*, with *meta* beside it."""
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        write_json(path, {**meta, "files": files}, indent=2)
    except OSError as exc:
        raise BenchError(f"cannot write the manifest {path}: {exc}") from exc


def load(path: str) -> Files:
    data = read_json(path)
    files = data.get("files") if isinstance(data, dict) else None
    if not isinstance(files, dict):
        raise BenchError(f"no manifest at {path}")
    return files


def digests(ws: Workspace, rels: Sequence[str]) -> Files:
    """What the files *rels* hold now, by digest, nothing kept."""
    return {rel: None if (data := _content(ws, rel)) is None else digest(data) for rel in sorted(rels)}


def differing(ws: Workspace, files: Files) -> list[str]:
    """The files whose content on disk is not the manifest's (presence included)."""
    out = []
    for rel, sha in sorted(files.items()):
        data = _content(ws, rel)
        if (None if data is None else digest(data)) != sha:
            out.append(rel)
    return out


def restore(ws: Workspace, blobs: str, files: Files) -> list[str]:
    """Put the workspace back to *files*: the files rewritten or removed. Every file is
    staged first; a failure before the swap leaves the tree untouched."""
    stale = differing(ws, files)
    staged: list[tuple[str, str]] = []
    try:
        for rel in stale:
            sha = files[rel]
            if sha is None:
                continue
            data, final = read_blob(blobs, sha), ws.path(rel)
            os.makedirs(os.path.dirname(final), exist_ok=True)
            staged.append((final + _STAGED, final))
            with open(staged[-1][0], "wb") as fh:
                fh.write(data)
    except (OSError, BenchError) as exc:
        for tmp, _final in staged:
            with contextlib.suppress(OSError):
                os.remove(tmp)
        if isinstance(exc, BenchError):
            raise
        raise BenchError(f"cannot stage the restore: {exc}", hint="Nothing was changed.") from exc
    try:
        for tmp, final in staged:
            os.replace(tmp, final)
            os.utime(final, None)
        for rel in stale:
            if files[rel] is None:
                with contextlib.suppress(FileNotFoundError):
                    os.remove(ws.path(rel))
    except OSError as exc:
        raise BenchError(f"the restore stopped part way: {exc}",
                         hint="Restore again once the cause is fixed: it rewrites only what still differs.") from exc
    return stale


def changed(a: Files, b: Files) -> list[str]:
    """The files that differ between two manifests, added and removed ones included."""
    return sorted(rel for rel in set(a) | set(b) if a.get(rel) != b.get(rel))


def _text(blobs: str, sha: str | None) -> str | None:
    """A blob as text; None for no file, or for bytes that are not text."""
    if sha is None:
        return ""
    data = read_blob(blobs, sha)
    if b"\0" in data:
        return None
    return data.decode("utf-8", errors="replace")


def diff(blobs: str, a: Files, b: Files) -> str:
    """The unified diff from manifest *a* to *b*."""
    out: list[str] = []
    for rel in changed(a, b):
        before, after = _text(blobs, a.get(rel)), _text(blobs, b.get(rel))
        if before is None or after is None:
            out.append(f"Binary files a/{rel} and b/{rel} differ\n")
            continue
        out.extend(difflib.unified_diff(before.splitlines(keepends=True), after.splitlines(keepends=True),
                                        fromfile=f"a/{rel}", tofile=f"b/{rel}"))
    return "".join(out)


def _sync_regions(base: list[str], ours: list[str], theirs: list[str]) -> list[tuple[int, int, int, int, int, int]]:
    """The base ranges both sides kept, with where they sit in each side."""
    am = SequenceMatcher(None, base, ours, autojunk=False).get_matching_blocks()
    bm = SequenceMatcher(None, base, theirs, autojunk=False).get_matching_blocks()
    ia = ib = 0
    out = []
    while ia < len(am) and ib < len(bm):
        abase, amatch, alen = am[ia]
        bbase, bmatch, blen = bm[ib]
        lo, hi = max(abase, bbase), min(abase + alen, bbase + blen)
        if lo < hi:
            asub, bsub = amatch + (lo - abase), bmatch + (lo - bbase)
            out.append((lo, hi, asub, asub + hi - lo, bsub, bsub + hi - lo))
        if abase + alen < bbase + blen:
            ia += 1
        else:
            ib += 1
    out.append((len(base), len(base), len(ours), len(ours), len(theirs), len(theirs)))
    return out


def merge3(base: list[str], ours: list[str], theirs: list[str],
           labels: tuple[str, str] = ("ours", "theirs")) -> tuple[list[str], int]:
    """Three-way merge of line lists: the merged lines and how many conflicts they mark
    (``<<<<<<<``, ``=======``, ``>>>>>>>``, each side's lines between)."""
    out: list[str] = []
    conflicts = 0
    iz = ia = ib = 0
    for zlo, zhi, alo, ahi, blo, bhi in _sync_regions(base, ours, theirs):
        z, a, b = base[iz:zlo], ours[ia:alo], theirs[ib:blo]
        if a == b or b == z:
            out.extend(a)
        elif a == z:
            out.extend(b)
        else:
            conflicts += 1
            out.append(f"<<<<<<< {labels[0]}\n")
            out.extend(line if line.endswith("\n") else line + "\n" for line in a)
            out.append("=======\n")
            out.extend(line if line.endswith("\n") else line + "\n" for line in b)
            out.append(f">>>>>>> {labels[1]}\n")
        out.extend(base[zlo:zhi])
        iz, ia, ib = zhi, ahi, bhi
    return out, conflicts


def merge(blobs: str, base: Files, ours: Files, theirs: Files,
          labels: tuple[str, str] = ("ours", "theirs")) -> tuple[Files, list[str]]:
    """Three-way merge of manifests: the merged manifest (its merged texts stored as blobs)
    and the files left in conflict, which hold both sides between markers (a binary file or
    a removal against an edit keeps *ours*)."""
    out: Files = {}
    conflicted: list[str] = []
    for rel in sorted(set(base) | set(ours) | set(theirs)):
        z, a, b = base.get(rel), ours.get(rel), theirs.get(rel)
        if a == b or b == z:
            out[rel] = a
            continue
        if a == z:
            out[rel] = b
            continue
        tz, ta, tb = (_text(blobs, s) for s in (z, a, b))
        if a is None or b is None or tz is None or ta is None or tb is None:
            out[rel] = a
            conflicted.append(rel)
            continue
        lines, n = merge3(tz.splitlines(keepends=True), ta.splitlines(keepends=True),
                          tb.splitlines(keepends=True), labels=labels)
        out[rel] = put_blob(blobs, "".join(lines).encode("utf-8"))
        if n:
            conflicted.append(rel)
    return out, conflicted

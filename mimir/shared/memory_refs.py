"""The files a memory names, and whether they still stand as they did when it was written.

A memory records each path its text names that existed when it was written, with a
digest of its content: ``path@digest``. A path inside the workspace is kept relative to
it, any other absolute. The memory server records them; the prompt marks a memory whose
file is gone, and the server's reads say which ones changed. Stdlib only.
"""
from __future__ import annotations

import hashlib
import os
import re

MAX_REFS = 10
_DIGEST_LEN = 10
# Past this size a file is told apart by its size and mtime: hashing a data file of
# several gigabytes on every read of the memory would cost more than the note is worth.
_HASH_LIMIT = 4 << 20
# A token that may be a path. The class holds no comma, bracket, quote or space, so a
# recorded ref is written into the frontmatter list as it is.
_TOKEN_RE = re.compile(r"[A-Za-z0-9_./~+-]+")
_EXTENSION_RE = re.compile(r"\.[A-Za-z0-9]{1,5}$")


def _candidates(text: str) -> list[str]:
    """The tokens of *text* shaped like a path: a slash, or a dotted extension."""
    out = []
    for token in _TOKEN_RE.findall(text or ""):
        token = token.rstrip(".")
        if not token or token.startswith("//"):  # the host part of a URL
            continue
        if "/" in token or _EXTENSION_RE.search(token):
            out.append(os.path.expanduser(token))
    return out


def _resolve(path: str, root: str | None) -> str:
    """*path* on disk: as it is when absolute, else under *root* ("" without one)."""
    if os.path.isabs(path):
        return path
    return os.path.join(root, path) if root else ""


def _digest(abspath: str) -> str:
    """The content's short digest; "" for a directory, whose presence is all that counts."""
    if os.path.isdir(abspath):
        return ""
    st = os.stat(abspath)
    h = hashlib.sha1()
    if st.st_size > _HASH_LIMIT:
        h.update(f"{st.st_size}:{st.st_mtime_ns}".encode())
    else:
        with open(abspath, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 16), b""):
                h.update(chunk)
    return h.hexdigest()[:_DIGEST_LEN]


def stamp_refs(text: str, root: str | None) -> list[str]:
    """``path@digest`` for each path *text* names that exists now, at most ``MAX_REFS``.

    Relative paths resolve against *root*; with none (a memory shared by every
    workspace), only absolute paths are recorded.
    """
    refs: list[str] = []
    seen: set[str] = set()
    real_root = os.path.realpath(root) if root else ""
    for token in _candidates(text):
        abspath = _resolve(token, root)
        if not abspath or not os.path.exists(abspath):
            continue
        real = os.path.realpath(abspath)
        if real_root and (real == real_root or real.startswith(real_root + os.sep)):
            shown = os.path.relpath(real, real_root)
        else:
            shown = real
        if shown in seen or not _TOKEN_RE.fullmatch(shown):
            continue
        try:
            digest = _digest(real)
        except OSError:
            continue
        seen.add(shown)
        refs.append(f"{shown}@{digest}")
        if len(refs) >= MAX_REFS:
            break
    return refs


def drift(refs: list[str], root: str | None) -> dict[str, list[str]]:
    """Which recorded paths are gone, and which changed since the memory was written."""
    missing: list[str] = []
    changed: list[str] = []
    for ref in refs or ():
        path, _, digest = ref.rpartition("@")
        if not path:
            continue
        abspath = _resolve(path, root)
        if not abspath:
            continue
        if not os.path.exists(abspath):
            missing.append(path)
            continue
        try:
            if digest and _digest(abspath) != digest:
                changed.append(path)
        except OSError:
            missing.append(path)
    return {"missing": missing, "changed": changed}


def format_refs(refs: list[str]) -> str:
    """The frontmatter value of a ref list."""
    return "[" + ", ".join(refs) + "]"


def parse_refs(value: str) -> list[str]:
    """A ref list from its frontmatter value."""
    return [r.strip() for r in value.strip().strip("[]").split(",") if r.strip()]


def refs_of_file(path: str) -> list[str]:
    """The refs a memory file's frontmatter records; [] when it records none."""
    try:
        with open(path, encoding="utf-8") as fh:
            if fh.readline().strip() != "---":
                return []
            for line in fh:
                if line.strip() == "---":
                    break
                key, _, value = line.partition(":")
                if key.strip() == "refs":
                    return parse_refs(value)
    except OSError:
        pass
    return []

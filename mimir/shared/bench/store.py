"""What each bench holds on disk, under ``paths.state.bench_dir()`` (never the workspace):
one directory per bench, an index of them, a lock each, the space each part takes, the
collection of blobs that no manifest names any more, and a bench removed.

A bench whose jobs run where the nodes do not see the store lives elsewhere: its line in
the index names its directory (``dir``), and every path of the bench follows it."""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime, timezone

from .. import locks
from ..atomic import read_json, write_json
from ..paths.state import BENCH_FILES, bench_dir
from .errors import BenchError

# The index's relocations, by index path: ``((mtime_ns, size, inode), {bench: directory})``.
# A write of this process drops its entry: a filesystem keeping whole seconds would not tell
# two writes of the same second apart.
_MOVED: dict[str, tuple[tuple[int, int, int], dict[str, str]]] = {}

_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
MANIFEST = "manifest.json"
CONFIG = "bench.toml"


def name_problem(label: str, value: str) -> str | None:
    """Why *value* cannot name a directory of the store, or None."""
    if not isinstance(value, str) or not _NAME_RE.fullmatch(value) or ".." in value:
        return (f"{label} must be 1 to 64 of [A-Za-z0-9_.-], starting with a letter or "
                f"a digit: {value!r}.")
    return None


def tree_bytes(path: str) -> int:
    """The bytes of every file under *path* (its apparent size; links not followed)."""
    total = 0
    for d, _dirs, names in os.walk(path):
        for n in names:
            with contextlib.suppress(OSError):
                total += os.lstat(os.path.join(d, n)).st_size
    return total


@dataclass(frozen=True)
class BenchStore:
    """The benches under *dir*."""

    dir: str

    @classmethod
    def at(cls, root: str = "") -> "BenchStore":
        return cls(bench_dir(root))

    def bench(self, name: str) -> str:
        if why := name_problem("a bench name", name):
            raise BenchError(why)
        return self.moved().get(name) or os.path.join(self.dir, name)

    def moved(self) -> dict[str, str]:
        """``{bench: directory}`` of the benches the index places outside the store."""
        path = os.path.join(self.dir, "index.json")
        try:
            st = os.stat(path)
        except OSError:
            return {}
        stamp = (st.st_mtime_ns, st.st_size, st.st_ino)
        # Every path of every bench goes through here: the index is read again only
        # when it changed.
        held = _MOVED.get(path)
        if held is None or held[0] != stamp:
            rows = self.index()
            held = (stamp, {name: row["dir"] for name, row in rows.items()
                            if isinstance(row, dict) and isinstance(row.get("dir"), str) and row["dir"]})
            _MOVED[path] = held
        return held[1]

    def relocate(self, name: str, where: str) -> str:
        """Put the bench *name* in *where*/<name> (the store's own place when *where* is
        the store), moving what it holds: the directory it is in now. The caller makes
        sure no trial is running and no campaign is open."""
        if why := name_problem("a bench name", name):
            raise BenchError(why)
        target_root = os.path.abspath(os.path.expanduser(where))
        home = os.path.realpath(target_root) == os.path.realpath(self.dir)
        target = os.path.join(self.dir if home else target_root, name)
        current = self.bench(name)
        if os.path.realpath(current) == os.path.realpath(target):
            return target
        if os.path.exists(target):
            raise BenchError(f"{target} exists already",
                             hint="Name an empty directory, or remove what is there first.")
        os.makedirs(os.path.dirname(target), exist_ok=True)
        if os.path.isdir(current):
            shutil.move(current, target)
        else:
            os.makedirs(target)
        with self.lock():
            data = self.index()
            row = data.get(name) if isinstance(data.get(name), dict) else {}
            row = {k: v for k, v in row.items() if k != "dir"}
            if not home:
                row["dir"] = target
            data[name] = row
            self._write_index(data)
        return target

    def files(self, name: str) -> str:
        """The bench's own files, which its commands name as ``{bench.dir}``."""
        return os.path.join(self.bench(name), BENCH_FILES)

    def config_path(self, name: str) -> str:
        return os.path.join(self.bench(name), CONFIG)

    def blobs(self, name: str) -> str:
        return os.path.join(self.bench(name), "blobs")

    def reference(self, name: str, reference: str) -> str:
        if why := name_problem("a reference name", reference):
            raise BenchError(why)
        return os.path.join(self.bench(name), "references", reference)

    def campaign(self, name: str, campaign: str) -> str:
        if why := name_problem("a campaign id", campaign):
            raise BenchError(why)
        return os.path.join(self.bench(name), "campaigns", campaign)

    def trial(self, name: str, campaign: str, number: int) -> str:
        return os.path.join(self.campaign(name, campaign), "trials", str(int(number)))

    def lab(self, name: str) -> str:
        return os.path.join(self.bench(name), "lab")

    def jobs(self, name: str) -> str:
        return os.path.join(self.bench(name), "jobs")

    def names(self) -> list[str]:
        """The benches that have a configuration, by name."""
        try:
            entries = sorted(os.listdir(self.dir))
        except OSError:
            entries = []
        here = [n for n in entries if not name_problem("", n) and os.path.isfile(os.path.join(self.dir, n, CONFIG))]
        away = [n for n, d in self.moved().items() if n not in here and os.path.isfile(os.path.join(d, CONFIG))]
        return sorted(here + away)

    @contextlib.contextmanager
    def lock(self, name: str = "") -> Iterator[locks.Lock]:
        """Hold the bench *name*'s lock (the index's without a name) for the block."""
        where = self.bench(name) if name else self.dir
        os.makedirs(where, exist_ok=True)
        with locks.exclusive(os.path.join(where, ".lock")) as held:
            yield held

    def _write_index(self, data: dict) -> None:
        path = os.path.join(self.dir, "index.json")
        write_json(path, data, indent=2)
        _MOVED.pop(path, None)

    def index(self) -> dict:
        """``{bench: {"workspace", "created"}}``: which workspace each bench measures."""
        data = read_json(os.path.join(self.dir, "index.json"), {})
        return data if isinstance(data, dict) else {}

    def remember(self, name: str, workspace: str) -> None:
        """Record that the bench *name* measures *workspace*."""
        self.bench(name)
        with self.lock():
            data = self.index()
            held = data.get(name)
            row = held if isinstance(held, dict) else {}
            data[name] = {"workspace": workspace,
                          "created": row.get("created") or datetime.now(timezone.utc).isoformat(),
                          **({"dir": row["dir"]} if row.get("dir") else {})}
            self._write_index(data)

    def usage(self, name: str = "") -> dict:
        """The bytes each bench takes (*name*'s only, when given): its blobs, its references,
        and each campaign with each of its trials."""
        out: dict = {"dir": self.dir, "benches": {}}
        for bench in ([name] if name else self.names()):
            root = self.bench(bench)
            campaigns: dict = {}
            cdir = os.path.join(root, "campaigns")
            for cid in sorted(os.listdir(cdir)) if os.path.isdir(cdir) else []:
                tdir = os.path.join(cdir, cid, "trials")
                trials = {t: tree_bytes(os.path.join(tdir, t))
                          for t in sorted(os.listdir(tdir), key=lambda s: (len(s), s))} if os.path.isdir(tdir) else {}
                campaigns[cid] = {"bytes": tree_bytes(os.path.join(cdir, cid)), "trials": trials}
            out["benches"][bench] = {
                "bytes": tree_bytes(root),
                "blobs": tree_bytes(os.path.join(root, "blobs")),
                "references": tree_bytes(os.path.join(root, "references")),
                "campaigns": campaigns,
            }
        out["bytes"] = sum(b["bytes"] for b in out["benches"].values())
        return out

    def remove(self, name: str) -> int:
        """Delete the bench *name* and its line in the index: the bytes it took."""
        root = self.bench(name)
        freed = tree_bytes(root)
        with self.lock():
            shutil.rmtree(root)
            data = self.index()
            if data.pop(name, None) is not None:
                self._write_index(data)
        return freed

    def referenced(self, name: str) -> set[str]:
        """The blobs some manifest of the bench *name* names."""
        shas: set[str] = set()
        for d, _dirs, files in os.walk(self.bench(name)):
            if MANIFEST not in files:
                continue
            try:
                with open(os.path.join(d, MANIFEST), encoding="utf-8") as fh:
                    held = (json.load(fh) or {}).get("files") or {}
            except (OSError, ValueError) as exc:
                raise BenchError(f"cannot read {os.path.join(d, MANIFEST)}: {exc}",
                                 hint="A manifest that cannot be read keeps every blob.") from exc
            shas.update(v for v in held.values() if isinstance(v, str))
        return shas

    def gc(self, name: str) -> dict:
        """Remove the blobs of the bench *name* that no manifest names: ``{"removed", "freed_bytes"}``."""
        removed = freed = 0
        with self.lock(name):
            keep = self.referenced(name)
            blobs = self.blobs(name)
            for sha in sorted(os.listdir(blobs)) if os.path.isdir(blobs) else []:
                if sha in keep:
                    continue
                path = os.path.join(blobs, sha)
                with contextlib.suppress(OSError):
                    size = os.lstat(path).st_size
                    os.remove(path)
                    removed, freed = removed + 1, freed + size
        return {"removed": removed, "freed_bytes": freed}

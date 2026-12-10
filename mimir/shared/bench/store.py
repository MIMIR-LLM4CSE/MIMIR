"""Where benches live and what each holds on disk. ``bench_dir()`` is ``MIMIR_BENCH_DIR``, else
the project's state directory's ``bench/`` (``MIMIR_STATE_DIR``, else ``MIMIR_STATE_HOME``'s
or ``~/.mimir``'s directory for the workspace), never the workspace. One directory per bench,
an index of them, a lock each, the space each part takes, and the collection of blobs that no
manifest names any more."""

from __future__ import annotations

import contextlib
import json
import os
import re
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime, timezone

from .. import locks
from ..atomic import read_json, write_json
from ..paths.state import workspace_id
from ..paths.work_root import workspace_root
from .errors import BenchError

_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
MANIFEST = "manifest.json"
CONFIG = "bench.toml"


def bench_dir(root: str = "") -> str:
    """The directory benches live in, for the workspace *root* (default: this one)."""
    if env := os.environ.get("MIMIR_BENCH_DIR"):
        return os.path.abspath(os.path.expanduser(env))
    if env := os.environ.get("MIMIR_STATE_DIR"):
        return os.path.join(os.path.abspath(env), "bench")
    home = os.environ.get("MIMIR_STATE_HOME") or os.path.join(os.path.expanduser("~"), ".mimir")
    return os.path.join(os.path.abspath(home), workspace_id(root or workspace_root()), "bench")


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
        return os.path.join(self.dir, name)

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
            return []
        return [n for n in entries if not name_problem("", n) and os.path.isfile(os.path.join(self.dir, n, CONFIG))]

    @contextlib.contextmanager
    def lock(self, name: str = "") -> Iterator[locks.Lock]:
        """Hold the bench *name*'s lock (the index's without a name) for the block."""
        where = self.bench(name) if name else self.dir
        os.makedirs(where, exist_ok=True)
        with locks.exclusive(os.path.join(where, ".lock")) as held:
            yield held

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
                          "created": row.get("created") or datetime.now(timezone.utc).isoformat()}
            write_json(os.path.join(self.dir, "index.json"), data, indent=2)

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

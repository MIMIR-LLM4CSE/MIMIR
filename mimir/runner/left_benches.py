"""The benches an agent left for a task's workspace: how it spent its trials, and their
records put away with the workspace, so that the next run of the task does not find them."""
from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
from collections import Counter, defaultdict
from collections.abc import Iterator
from typing import Any

from mimir.shared.bench import campaign, snapshots
from mimir.shared.bench.campaign import Bench
from mimir.shared.bench.errors import BenchError
from mimir.shared.bench.store import BenchStore

# A number that stands alone or ends an option (-O3, tile=64): what a sweep changes.
_NUMBER = re.compile(r"(?<![A-Za-z0-9_.])\d+(?:\.\d+)?(?:[eE][+-]?\d+)?|(?<=-[A-Za-z])\d+")
# The same text under this many sets of numbers is a sweep, not a second try.
SWEEP_LEAST = 3
PUT_AWAY = ".benches"


def _benches(workspace: str) -> Iterator[Bench]:
    """The benches of *workspace* in the store this client's servers write in."""
    from mimir.client.config import paths
    store = (BenchStore.at() if os.environ.get("MIMIR_BENCH_DIR")
             else BenchStore(os.path.join(paths.STATE_DIR, "bench")))
    here = os.path.realpath(workspace)
    for name, row in store.index().items():
        if isinstance(row, dict) and os.path.realpath(str(row.get("workspace", ""))) == here:
            with contextlib.suppress(BenchError):
                yield Bench.open(store, name)


def _measured(b: Bench, cid: str, trial: int, configured: object) -> tuple[str, str]:
    """What *trial* measured, its files and its configuration, and the same without numbers."""
    blobs = b.store.blobs(b.name)
    whole = json.dumps([configured, {rel: snapshots.read_blob(blobs, sha).decode("utf-8", "replace")
                                     for rel, sha in sorted(b.files(trial, cid).items()) if sha}], sort_keys=True)
    return whole, _NUMBER.sub("#", whole)


def spent(workspace: str) -> dict[str, Any]:
    """``{"trials", "kept", "rejected": {kind: n}, "swept"}`` over every campaign of the
    benches of *workspace*, ``swept`` the trials that only tried other numbers in a text
    ``SWEEP_LEAST`` measures share; {} without a trial."""
    trials = kept = swept = 0
    rejected: Counter[str] = Counter()
    for b in _benches(workspace):
        root = os.path.join(b.dir(), "campaigns")
        for cid in sorted(os.listdir(root)) if os.path.isdir(root) else []:
            alike: dict[str, set[str]] = defaultdict(set)
            tries: Counter[str] = Counter()
            configured: object = None
            for row in b.ledger(cid):
                configured = row.get("configured") or configured
                whole, shape = _measured(b, cid, row["trial"], configured)
                alike[shape].add(whole)
                if row.get("verdict") == "baseline" and not row.get("configured"):
                    continue
                trials += 1
                tries[shape] += 1
                if row.get("verdict") in ("accept", "baseline"):
                    kept += 1
                else:
                    rejected[str(row.get("kind"))] += 1
            swept += sum(n for shape, n in tries.items() if len(alike[shape]) >= SWEEP_LEAST)
    return {"trials": trials, "kept": kept, "rejected": dict(rejected), "swept": swept} if trials else {}


def put_away(workspace: str) -> None:
    """Move the benches of *workspace* under its ``PUT_AWAY`` and out of the store: they go,
    or stay, with it."""
    for b in list(_benches(workspace)):
        with contextlib.suppress(BenchError):
            campaign.decide(b.store, b.name, "end", check=False)
        shutil.copytree(b.dir(), os.path.join(workspace, PUT_AWAY, b.name), dirs_exist_ok=True)
        b.store.remove(b.name)

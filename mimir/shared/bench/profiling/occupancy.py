"""What the GPUs did while a run went on, read beside it by ``node/sampled.sh``: how busy
each was and the memory the run held. It sees no kernel, needs no right and slows nothing:
the memory of every GPU profile, and the profile itself where no tracer works."""
from __future__ import annotations

import os
import statistics
from typing import NamedTuple

from ..device_memory import number

SCRIPT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "node", "sampled.sh")
SMI = {"nvidia": "nvidia-smi", "amd": "rocm-smi"}


class Sampled(NamedTuple):
    """*busy* each device's mean share of the time with a kernel on it, for those that had
    one; *peak_mb* the most memory the run held, over them all; *note* how that was read."""
    readings: int
    busy: dict[str, float]
    peak_mb: float | None
    note: str


def wrap(argv: list[str], prefix: str, vendor: str, smi: str, script: str = SCRIPT) -> list[str]:
    """*argv* run while *smi* reads *vendor*'s GPUs into the files *prefix* names."""
    return ["bash", script, prefix, vendor, smi, *argv]


def _readings(path: str) -> list[list[dict[str, str]]]:
    """The rows of each reading in *path*, by header: before the run, during it, after it."""
    out: list[list[dict[str, str]]] = []
    header: list[str] = []
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            lines = fh.read().splitlines()
    except OSError:
        return []
    for line in lines:
        cells = [c.strip() for c in line.split(",")]
        if line.startswith("== "):
            out.append([])
            header = []
        elif not line.strip() or not out:
            continue
        elif not header:
            header = cells
        else:
            out[-1].append(dict(zip(header, cells)))
    return out


def _value(row: dict[str, str], *words: str) -> float | None:
    """The number in the first column whose name holds every one of *words*."""
    text = next((v for k, v in row.items() if all(w in k.lower() for w in words)), None)
    try:
        return None if text is None else number(text)
    except ValueError:
        return None                     # "[N/A]"


def _memory(rows: list[dict[str, str]]) -> float:
    """What the devices of one reading hold, in MB (AMD counts bytes)."""
    total = 0.0
    for row in rows:
        mib, used = _value(row, "memory.used"), _value(row, "used memory (b)")
        total += mib if mib is not None else (used or 0.0) / 2**20
    return total


def read(prefix: str) -> Sampled:
    """What the readings beside one run say."""
    devices, apps = _readings(prefix + ".devices.csv"), _readings(prefix + ".apps.csv")
    during = [r for r in devices[1:-1] if r]
    shares: dict[str, list[float]] = {}
    for reading in during:
        for i, row in enumerate(reading):
            name = row.get("index") or row.get("device") or str(i)
            used = _value(row, "utilization")
            shares.setdefault(name, []).append((used if used is not None else _value(row, "gpu use") or 0.0) / 100)
    busy = {name: round(statistics.fmean(v), 4) for name, v in shares.items() if max(v) > 0}
    # The run's processes are the ones that were not there before it and are gone after.
    others = {row.get("pid") for reading in (apps[:1] + apps[-1:]) for row in reading}
    held = [sum(_value(row, "memory") or 0.0 for row in reading if row.get("pid") not in others)
            for reading in apps[1:-1]]
    if any(held):
        return Sampled(len(during), busy, round(max(held), 1), "")
    if not during or not devices[0]:
        return Sampled(len(during), busy, None, "")
    peak = max(0.0, max(_memory(r) for r in during) - _memory(devices[0]))
    return Sampled(len(during), busy, round(peak, 1),
                   "peak device memory is the whole GPU's, above what it held before the run")

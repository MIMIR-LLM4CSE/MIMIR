"""Files a server seals: not to be run directly, only through its tools.

A server writes one seal per sealed thing under the global state (``seals/<key>.json``):
its owner, the paths, the files a run it records measures, and what the refusal says.
What is sealed belongs to no conversation (a proxy under optimisation is anyone's), so
every session's execution gate and evidence read every seal, never the server.
"""
from __future__ import annotations

import json
import os

from .paths import state as state_paths
from .atomic import write_json

SEALS_DIRNAME = "seals"


def _dir() -> str:
    return os.path.join(state_paths.global_state_dir(), SEALS_DIRNAME)


def seal(owner: str, key: str, paths: list[str], *, refusal: str, hint: str,
         measured: list[str] | tuple[str, ...] = ()) -> None:
    """Seal *paths* under *key*: running one directly is refused with *refusal*.

    *measured* are the files a run this owner records measures; *hint* says how to run
    them instead, and how to lift the seal.
    """
    write_json(os.path.join(_dir(), f"{key}.json"), {
        "owner": owner,
        "paths": [os.path.abspath(p) for p in paths if p],
        "measured": [os.path.abspath(p) for p in measured if p],
        "refusal": refusal,
        "hint": hint,
    }, indent=2)


def unseal(key: str) -> None:
    """Drop the seal *key* (nothing to drop is fine)."""
    try:
        os.remove(os.path.join(_dir(), f"{key}.json"))
    except OSError:
        pass


def _seals() -> list[dict]:
    """Every readable seal; one that cannot be read gives no opinion."""
    try:
        names = sorted(os.listdir(_dir()))
    except OSError:
        return []
    out = []
    for name in names:
        if not name.endswith(".json"):
            continue
        try:
            with open(os.path.join(_dir(), name), encoding="utf-8") as fh:
                record = json.load(fh)
        except (OSError, ValueError):
            continue
        if isinstance(record, dict):
            out.append(record)
    return out


def sealed() -> dict[str, dict]:
    """Real path -> the seal that covers it, for every sealed path."""
    out: dict[str, dict] = {}
    for record in _seals():
        for path in record.get("paths") or []:
            if isinstance(path, str) and path:
                out[os.path.realpath(path)] = record
    return out


def measured_sources() -> set[str]:
    """The files a run recorded by a sealing owner measures."""
    return {p for record in _seals() for p in record.get("measured") or []
            if isinstance(p, str) and p}

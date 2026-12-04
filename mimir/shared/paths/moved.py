"""Paths carried from one tree to another: a registration, a suite or a command template
set up again in a copy of the project."""
from __future__ import annotations

import os


def _move_one(text: str, src: str, here: str) -> str:
    return here if text == src else text.replace(src + os.sep, here + os.sep)


def moved(value, src_root: str, here: str):
    """*value* with every path under *src_root* moved under *here*, wherever it is in it
    (strings, lists and dicts alike; a command template names several). The root's
    resolved spelling is moved too, so a path recorded through a symlink follows."""
    if isinstance(value, str):
        for root in dict.fromkeys((src_root, os.path.realpath(src_root))):
            value = _move_one(value, root, here)
        return value
    if isinstance(value, list):
        return [moved(v, src_root, here) for v in value]
    if isinstance(value, dict):
        return {k: moved(v, src_root, here) for k, v in value.items()}
    return value

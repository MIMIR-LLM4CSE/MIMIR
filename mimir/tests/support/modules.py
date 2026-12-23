"""Loading a fresh copy of a module of this repository, inside its package.

``load(path)`` runs the module at *path* under its dotted name, as its own subprocess
would: its relative imports resolve, and the copy in ``sys.modules`` stays.
"""
from __future__ import annotations

import importlib.util
import os
from types import ModuleType

_PACKAGE_PARENT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))


def dotted_name(path: str | os.PathLike) -> str:
    rel = os.path.relpath(os.path.abspath(path), _PACKAGE_PARENT)[:-3]
    return rel.replace(os.sep, ".")


def load(path: str | os.PathLike) -> ModuleType:
    spec = importlib.util.find_spec(dotted_name(path))
    if spec is None or spec.loader is None:
        raise ImportError(f"no module at {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module

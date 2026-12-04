"""How a bundled server or helper script is started: through ``servers/_launch.py``.

``launch_argv(module, *args)`` is the argv after the interpreter. Starting by module
through the launcher keeps the current directory (the user's workspace) off
``sys.path`` and gives the module its package, so its relative imports resolve.
*parent* is the directory holding the ``mimir`` package to run: the installation, or
a copy staged for the compute nodes (``cluster.node_runtime``).
"""
from __future__ import annotations

import os

_PACKAGE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# The directory holding the ``mimir`` package, for a generated script that imports it.
PACKAGE_PARENT = os.path.dirname(_PACKAGE_DIR)


def launch_argv(module: str, *args: str, parent: str = PACKAGE_PARENT) -> list[str]:
    return [os.path.join(parent, "mimir", "servers", "_launch.py"), module, *args]

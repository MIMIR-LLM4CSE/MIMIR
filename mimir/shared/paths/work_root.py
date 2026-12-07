"""The tree this process works in (the workspace, or a sub-agent's copy) and the proxy
store a tree has.

The servers read the work root from their environment; the session's own state (its
transcript, memory, preferences) stays the workspace's.
"""
from __future__ import annotations

import os

from .protected import PROXY_STORE_DIRNAME


def workspace_root() -> str:
    """The folder the agent operates on: ``MCP_FILES_ROOT``, else the process cwd.

    The client resolves this once at startup and puts it in the server subprocesses'
    environment, so both ends resolve ``.mimir`` to the same place.
    """
    return os.path.abspath(os.environ.get("MCP_FILES_ROOT") or os.getcwd())


def store_dir_of(root: str) -> str:
    """The proxy store of the tree *root*: its own ``proxy_bench/``."""
    return os.path.join(os.path.abspath(os.path.expanduser(root)), PROXY_STORE_DIRNAME)


def work_root_env(root: str, store_dir: str = "") -> dict[str, str]:
    """What a server started for work in *root* is told: the root itself, and the proxy
    store (*root*'s own unless *store_dir* says otherwise)."""
    return {
        "MCP_FILES_ROOT": root,
        "SEARCH_ROOT": root,
        "MIMIR_PROXY_BENCH_DIR": store_dir or store_dir_of(root),
    }


def current_store_dir() -> str:
    """This process's proxy store: the one it was given, else its work root's."""
    return (os.environ.get("MIMIR_PROXY_BENCH_DIR")
            or store_dir_of(workspace_root()))


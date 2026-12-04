"""The tree a session works in, when it is not the workspace it was opened in: a copy of
the project on a filesystem the compute nodes see (``cluster_workspace(op='adopt')``),
or a sub-agent's copy.

The servers read the work root from their environment; the session's own state (its
transcript, memory, preferences) stays the workspace's. A session's choice is its own:
it is recorded in that session's directory and no other session reads it.
"""
from __future__ import annotations

import os

from ..atomic import read_json, write_json
from .protected import PROXY_STORE_DIRNAME
from .state import session_dir

WORK_ROOT_FILE = "work_root.json"

# Set by the client on a tool result to have the current session work in another tree.
WORK_ROOT_SWITCH = "work_root_switch"


def work_root_env(root: str, store_dir: str = "") -> dict[str, str]:
    """What a server started for work in *root* is told: the root itself, and the proxy
    store (*root*'s own unless *store_dir* says otherwise)."""
    return {
        "MCP_FILES_ROOT": root,
        "SEARCH_ROOT": root,
        "MIMIR_PROXY_BENCH_DIR": store_dir or os.path.join(root, PROXY_STORE_DIRNAME),
    }


def current_store_dir() -> str:
    """This process's proxy store: the one it was given, else its work root's."""
    return (os.environ.get("MIMIR_PROXY_BENCH_DIR")
            or os.path.join(os.path.abspath(os.environ.get("MCP_FILES_ROOT") or os.getcwd()),
                            PROXY_STORE_DIRNAME))


def saved_work_root(session_id: str | None) -> dict | None:
    """``{path, origin}`` when session *session_id* works in another tree that still exists."""
    if not session_id:
        return None
    found = read_json(os.path.join(session_dir(session_id), WORK_ROOT_FILE))
    if isinstance(found, dict) and os.path.isdir(found.get("path") or ""):
        return found
    return None


def save_work_root(session_id: str | None, path: str, origin: str) -> None:
    """Record that *session_id* works in *path*; back at *origin* the record goes."""
    if not session_id:
        return
    record = os.path.join(session_dir(session_id), WORK_ROOT_FILE)
    if os.path.realpath(path) == os.path.realpath(origin):
        try:
            os.remove(record)
        except OSError:
            pass
        return
    write_json(record, {"path": path, "origin": origin}, indent=2)

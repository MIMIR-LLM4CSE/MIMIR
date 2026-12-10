"""The tree this process works in (the workspace, or a sub-agent's copy).

The servers read the work root from their environment; the session's own state (its
transcript, memory, preferences, benches) stays the workspace's.
"""
from __future__ import annotations

import os

# The store of the proxy server benches replace, in a project that still holds one:
# ``/bench import`` reads it, the code map leaves its outputs out.
PROXY_STORE_DIRNAME = "proxy_bench"


def workspace_root() -> str:
    """The folder the agent operates on: ``MCP_FILES_ROOT``, else the process cwd.

    The client resolves this once at startup and puts it in the server subprocesses'
    environment, so both ends resolve ``.mimir`` to the same place.
    """
    return os.path.abspath(os.environ.get("MCP_FILES_ROOT") or os.getcwd())


def work_root_env(root: str) -> dict[str, str]:
    """What a server started for work in *root* is told: the root itself."""
    return {"MCP_FILES_ROOT": root, "SEARCH_ROOT": root}


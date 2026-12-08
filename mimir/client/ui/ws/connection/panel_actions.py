"""The calls the panel may run: those a state or a section offered, and no other.

A state offers a call as an action, ``{"id", "tool", "args"}``, at any depth of its
data; a section's row offers one as its ``call``. The webview names a button; this end
runs it only if the last report carried it, exactly as offered.
"""

from __future__ import annotations

import json
from typing import Any


def call_key(tool: str, args: dict) -> str:
    """One offered call, as compared: ``[tool, args]`` JSON with sorted keys."""
    return json.dumps([tool, args], sort_keys=True)


def offered_calls(*trees: Any) -> set[str]:
    """Every call offered anywhere in *trees*, as ``call_key``s."""
    out: set[str] = set()
    for tree in trees:
        _collect(tree, out)
    return out


def _collect(node: Any, out: set[str]) -> None:
    if isinstance(node, list):
        for item in node:
            _collect(item, out)
        return
    if not isinstance(node, dict):
        return
    offered = [node.get("call"), *(node.get("actions") if isinstance(node.get("actions"), list) else [])]
    for call in offered:
        if isinstance(call, dict) and isinstance(call.get("tool"), str) and call["tool"]:
            args = call.get("args") if isinstance(call.get("args"), dict) else {}
            out.add(call_key(call["tool"], args))
    for value in node.values():
        if isinstance(value, (dict, list)):
            _collect(value, out)

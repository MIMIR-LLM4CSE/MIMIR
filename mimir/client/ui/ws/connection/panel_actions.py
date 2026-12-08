"""The calls the panel may run: those a state offered, and no other.

A state offers a call as an action, ``{"id", "tool", "args"}``, at any depth of its
data. The webview names a button; this end runs it only if the last report carried it,
exactly as offered.
"""

from __future__ import annotations

import json
from typing import Any


def call_key(tool: str, args: dict) -> str:
    """One offered call, as compared: ``[tool, args]`` JSON with sorted keys."""
    return json.dumps([tool, args], sort_keys=True)


def offered_calls(tree: Any) -> set[str]:
    """Every call an ``actions`` list offers anywhere in *tree*, as ``call_key``s.

    An action with no ``tool`` (an ``ask``, a request to the model) is no call."""
    out: set[str] = set()
    _collect(tree, out)
    return out


def _collect(node: Any, out: set[str]) -> None:
    if isinstance(node, list):
        for item in node:
            _collect(item, out)
        return
    if not isinstance(node, dict):
        return
    actions = node.get("actions")
    for action in actions if isinstance(actions, list) else []:
        if isinstance(action, dict) and isinstance(action.get("tool"), str) and action["tool"]:
            args = action.get("args") if isinstance(action.get("args"), dict) else {}
            out.add(call_key(action["tool"], args))
    for value in node.values():
        if isinstance(value, (dict, list)):
            _collect(value, out)

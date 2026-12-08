"""The calls the panel may run and the prompts it may ask: those a state offered, and no other.

A state offers a call as an action, ``{"id", "tool", "args"}``, at any depth of its
data. The webview names a button; this end runs it only if the last report carried it,
exactly as offered. A prompt, ``{"id", "prompt", "args"}``, keeps the args the state
fixed and takes the reader's for the rest.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any


def call_key(tool: str, args: dict) -> str:
    """One offered call, as compared: ``[tool, args]`` JSON with sorted keys."""
    return json.dumps([tool, args], sort_keys=True)


def offered_calls(tree: Any) -> set[str]:
    """Every call an ``actions`` list offers anywhere in *tree*, as ``call_key``s.

    An action with no ``tool`` (an ``ask``, a prompt) is no call."""
    return {call_key(a["tool"], _args(a)) for a in _actions(tree)
            if isinstance(a.get("tool"), str) and a["tool"]}


def offered_prompts(tree: Any) -> list[dict]:
    """Every prompt an ``actions`` list offers anywhere in *tree*: ``{prompt, args}``."""
    return [{"prompt": a["prompt"], "args": _args(a)} for a in _actions(tree)
            if isinstance(a.get("prompt"), str) and a["prompt"]]


def prompt_offered(offers: list[dict], name: str, args: dict) -> bool:
    """Whether *name* asked with *args* is one of *offers*, every arg it fixed unchanged."""
    return any(o["prompt"] == name and all(args.get(k) == v for k, v in o["args"].items())
               for o in offers)


def _args(action: dict) -> dict:
    return action["args"] if isinstance(action.get("args"), dict) else {}


def _actions(node: Any) -> Iterator[dict]:
    """Every action of an ``actions`` list anywhere in *node*."""
    if isinstance(node, list):
        for item in node:
            yield from _actions(item)
        return
    if not isinstance(node, dict):
        return
    actions = node.get("actions")
    yield from (a for a in (actions if isinstance(actions, list) else []) if isinstance(a, dict))
    for value in node.values():
        if isinstance(value, (dict, list)):
            yield from _actions(value)

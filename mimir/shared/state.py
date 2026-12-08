"""MIMIR's state as MCP resources: what a server publishes of its domain, for any client.

A state resource is ``mimir://<name>``, read with parameters as ``mimir://<name>/<args>``:
``args`` is one URL-encoded query string, since a FastMCP template matches one path
segment. Its JSON is data only, versioned by ``schema`` (in the resource's meta and in
the payload): no label, no layout, no word for the screen. How it is shown is the
frontend's; the harness carries it unread.
"""
from __future__ import annotations

import asyncio
import json
from typing import Any, Callable
from urllib.parse import parse_qs, quote, urlencode

SCHEME = "mimir"
# The meta key naming a resource's schema; the harness finds the state resources by it.
SCHEMA_META = "schema"


def uri(name: str, **args: Any) -> str:
    """The URI that reads *name* with *args*; empty, false and None args are left out."""
    kept: dict[str, Any] = {}
    for key, value in sorted(args.items()):
        if value is None or value is False or value == "" or value == [] or value == ():
            continue
        kept[key] = ("1" if value is True
                     else [str(v) for v in value] if isinstance(value, (list, tuple))
                     else str(value))
    if not kept:
        return f"{SCHEME}://{name}"
    # One level of encoding: "/" escaped, so the args stay one path segment.
    return f"{SCHEME}://{name}/" + urlencode(kept, doseq=True, quote_via=quote, safe="")


def args_of(segment: str) -> dict[str, Any]:
    """The args a URI's last segment carries: a value per key, a list for a repeated key."""
    parsed = parse_qs(segment or "", keep_blank_values=False)
    return {key: values[0] if len(values) == 1 else values for key, values in parsed.items()}


def name_of(resource_uri: str) -> str:
    """The state's name in *resource_uri* (``mimir://cluster/...`` -> ``cluster``), or ""."""
    prefix = f"{SCHEME}://"
    if not resource_uri.startswith(prefix):
        return ""
    return resource_uri[len(prefix):].split("/", 1)[0]


def flag(args: dict, key: str) -> bool:
    """Whether *args* sets *key*, as ``uri`` writes a true flag."""
    return str(args.get(key) or "").lower() in ("1", "true", "yes")


def many(args: dict, key: str) -> list[str]:
    """*key* of *args* as a list: one value comes back from ``args_of`` as a string."""
    value = args.get(key)
    return [] if value in (None, "") else [str(v) for v in value] if isinstance(value, list) else [str(value)]


def publish(mcp: Any, name: str, schema: str, description: str) -> Callable:
    """Register ``fn(args) -> dict`` as the state resource *name* of *schema* on *mcp*.

    Read off the server's loop: a state may wait on a probe or a scheduler, and a
    blocked loop would hold every other call to this server.
    """
    from mcp.types import Annotations

    meta = {SCHEMA_META: schema}
    common = {"name": name, "description": description, "mime_type": "application/json",
              "annotations": Annotations(audience=["user"]), "meta": meta}

    def deco(fn: Callable[[dict], dict]) -> Callable[[dict], dict]:
        async def read(args: dict) -> str:
            data = await asyncio.to_thread(fn, args)
            return json.dumps({"schema": schema, **data}, ensure_ascii=False, default=str)

        async def plain() -> str:
            return await read({})

        async def with_args(args: str) -> str:
            return await read(args_of(args))

        plain.__name__ = f"state_{name}"
        with_args.__name__ = f"state_{name}_with_args"
        mcp.resource(uri(name), **common)(plain)
        mcp.resource(f"{SCHEME}://{name}/{{args}}", **common)(with_args)
        return fn
    return deco


__all__ = ["SCHEMA_META", "SCHEME", "args_of", "flag", "many", "name_of", "publish", "uri"]

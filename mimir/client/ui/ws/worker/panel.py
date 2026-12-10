"""What the side panel shows of an agent: the resources it can attach and the states its
servers publish."""
from __future__ import annotations

import asyncio
import concurrent.futures
import json
import logging
from typing import Any, Callable

from pydantic import AnyUrl

from .....shared import state
from ....context.resource_context import attachable
from ..runtime import (
    augment_query_with_resources,
)

logger = logging.getLogger(__name__)

# The state the map tab draws its steps from, which offers what it asks the model.
STEPS = "optimisation.steps"


class Panel:
    """What the side panel reads of one worker's agent, on that agent's loop.

    *agent* and *loop* answer None until the worker has built them.
    """

    def __init__(self, agent: Callable[[], Any],
                 loop: Callable[[], asyncio.AbstractEventLoop | None]) -> None:
        self._agent = agent
        self._loop = loop

    def resources(self) -> list[dict]:
        """List attachable MCP resources for the frontend picker.

        The registry (``agent.resources``) is populated once at connect and never
        mutated afterward, so this read-only snapshot is safe to take directly from
        the WS event loop without hopping to the worker loop.
        """
        agent = self._agent()
        if agent is None:
            return []
        out: list[dict] = []
        for uri, info in sorted(attachable(agent.resources).items()):
            out.append({
                "uri": uri,
                "name": info.get("name", uri),
                "description": info.get("description", ""),
                "mimeType": info.get("mimeType"),
            })
        return out

    def resolve_resources(self, text: str) -> Any:
        """Resolve @-mentions by reading resources on the worker's OWN loop.

        The MCP ``ClientSession`` objects are bound to this worker's event loop, so the
        read must run there — we schedule it via ``run_coroutine_threadsafe`` and return
        a ``concurrent.futures.Future`` the caller awaits with ``asyncio.wrap_future``.
        """
        agent, loop = self._agent(), self._loop()
        if agent is None or loop is None:
            fut: Any = concurrent.futures.Future()
            fut.set_result((text, []))
            return fut
        return asyncio.run_coroutine_threadsafe(
            augment_query_with_resources(agent, text), loop)

    def state(self, *, force: bool = False, reads: dict[str, dict] | None = None,
              skip: list[str] | None = None) -> Any:
        """Every state the servers publish (``shared.state``) but those *skip* names, as a
        future of a list of ``{uri, name, schema, data}``, carried unread.

        *reads* are the frontend's args per state name (which proxy, which tree); *force*
        adds ``refresh``, for a user's ⟳. One that cannot answer costs its own entry.
        """
        agent, loop = self._agent(), self._loop()
        if agent is None or loop is None:
            fut: Any = concurrent.futures.Future()
            fut.set_result([])
            return fut
        names = [n for n in published_states(agent) if n not in set(skip or [])]

        async def _run() -> list[dict]:
            # Together: each state is another process's, and one may wait on a scheduler.
            found = await asyncio.gather(*(
                read_state(agent, n, {**((reads or {}).get(n) or {}), **({"refresh": True} if force else {})})
                for n in names))
            return [entry for entry in found if entry]

        return asyncio.run_coroutine_threadsafe(_run(), loop)

    def code_map(self, steps_args: dict | None = None, root: str = "") -> Any:
        """The code map of *root* (else the workspace), the state ``code_map``, and the
        steps of the proxies living there, the state ``optimisation.steps``, as a future of
        ``{"map": …, "session": …}``; ``{}`` while there is no agent or no map. *steps_args*
        (which proxy's steps) are passed through unread.
        """
        agent, loop = self._agent(), self._loop()
        if agent is None or loop is None:
            fut: Any = concurrent.futures.Future()
            fut.set_result({})
            return fut

        async def _run() -> dict:
            # Asked together: the map is a walk of the tree, the steps a read of snapshots.
            where = {"root": root} if root else {}
            found, steps = await asyncio.gather(
                read_state(agent, "code_map", where),
                read_state(agent, STEPS, {**(steps_args or {}), **where}))
            data = (found or {}).get("data") or {}
            session = (steps or {}).get("data") or {}
            if "files" not in data:
                # Another tree that cannot be mapped (moved, deleted) is said apart from
                # no map at all: the tab goes back to the workspace's.
                return {"unmapped": root} if root else {}
            return {"map": data, **({"session": session} if session else {})}

        return asyncio.run_coroutine_threadsafe(_run(), loop)

    def prompt(self, of: str, name: str, args: dict) -> Any:
        """The text of the prompt *name* with *args*, asked of the server publishing the
        state *of*, as a future; None when there is no agent or the server cannot answer."""
        agent, loop = self._agent(), self._loop()
        if agent is None or loop is None:
            fut: Any = concurrent.futures.Future()
            fut.set_result(None)
            return fut
        return asyncio.run_coroutine_threadsafe(get_prompt(agent, of, name, args), loop)


def published_states(agent: Any) -> list[str]:
    """The names of the states *agent*'s servers publish (``shared.state``)."""
    return sorted({state.name_of(uri) for uri, info in (agent.resources or {}).items()
                   if info.get("state") and not info.get("template")})


async def read_state(agent: Any, name: str, args: dict) -> dict | None:
    """``{uri, name, schema, data}`` of the state *name* read with *args*, unread; None
    when no server publishes it or the one that does cannot answer."""
    info = (agent.resources or {}).get(state.uri(name))
    if not info or not info.get("state"):
        return None
    session = agent.sessions.get(info.get("session", ""))
    if session is None:
        return None
    args = {str(k): v for k, v in (args or {}).items() if isinstance(v, (str, bool, int, float, list))}
    target = state.uri(name, **args)
    try:
        result = await session.read_resource(AnyUrl(target))
        data = json.loads("\n".join(c.text for c in getattr(result, "contents", [])
                                    if getattr(c, "text", None) is not None))
    except Exception as exc:
        logger.debug("state %r failed: %s", target, exc)
        return None
    if not isinstance(data, dict):
        return None
    return {"uri": target, "name": name, "schema": info["state"], "data": data}


async def get_prompt(agent: Any, of: str, name: str, args: dict) -> str | None:
    """The prompt *name* of the server publishing the state *of*, its messages' text
    joined; MCP's arguments are strings, so any other value goes as JSON."""
    info = (agent.resources or {}).get(state.uri(of))
    session = agent.sessions.get((info or {}).get("session", "")) if info and info.get("state") else None
    if session is None:
        return None
    sent = {str(k): v if isinstance(v, str) else json.dumps(v) for k, v in args.items() if v is not None}
    try:
        result = await session.get_prompt(name, sent)
    except Exception as exc:
        logger.debug("prompt %r of %r failed: %s", name, of, exc)
        return None
    texts = [m.content.text for m in result.messages if getattr(m.content, "text", None)]
    return "\n\n".join(texts) or None

"""The person's answer to a gate, awaited without holding the event loop when it can be."""
from __future__ import annotations

from typing import Any, Callable, TypeVar

from ...core.ports import PolicyAgent
from ...protocol.human_pause import wait_for_person

_T = TypeVar("_T")


async def ask_person(agent: PolicyAgent, ask: Callable[..., _T], *args: Any) -> _T:
    """*ask*'s answer: off the loop when the front-end answers from another thread
    (``HumanIO.answers_off_loop``), so the step's other calls and the run watchers go on."""
    if agent.host.human.answers_off_loop:
        return await wait_for_person(ask, *args)
    return ask(*args)

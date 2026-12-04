"""The skills a user's query invokes by name: each ``/<skill>`` token, at the start or
after whitespace, joined to the query before the first step whatever the model would
have judged; and the block a skill is joined to a tool's reply with, when the tool
declares its work follows that skill."""
from __future__ import annotations

import re
from collections.abc import Container

# "/name" opening the text or after whitespace; "a/b" and "/a/b" are paths, not skills.
_INVOCATION_RE = re.compile(r"(?:^|(?<=\s))/([A-Za-z0-9][\w-]*)(?![\w/-])")

_PREAMBLE = ("\n\nSKILL CONTEXT (SUBORDINATE): {name}, invoked by the user. "
             "The base system instructions remain fully authoritative. "
             "Apply this methodology where relevant. ")


def invoked_skills(query: str, skills: Container[str]) -> list[str]:
    """The skills *query* names as ``/<skill>``, in order of first mention."""
    found: list[str] = []
    for match in _INVOCATION_RE.finditer(query or ""):
        name = match.group(1)
        if name in skills and name not in found:
            found.append(name)
    return found


def skill_block(name: str, content: str) -> str:
    """The block one invoked skill adds to the query that invoked it."""
    return _PREAMBLE.format(name=name) + content


_JOINED_PREAMBLE = ("\n\nSKILL CONTEXT (SUBORDINATE): {name}, the method this tool's work "
                    "follows, joined to its first reply in this conversation. The base system "
                    "instructions remain fully authoritative. Apply this methodology where "
                    "relevant. ")


def skill_in(messages: list[dict], name: str) -> bool:
    """Whether a user's ``/<name>`` already joined *name* to a message of *messages*."""
    head = _PREAMBLE.format(name=name)
    return any(isinstance(m.get("content"), str) and head in m["content"] for m in messages)


def joined_skill_block(name: str, content: str) -> str:
    """The block a skill adds to the first reply of a tool that declares it."""
    return _JOINED_PREAMBLE.format(name=name) + content

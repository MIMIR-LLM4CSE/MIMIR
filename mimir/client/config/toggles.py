"""The servers, skills and nudges the user switched off, kept in the preferences file.

Only what is off is stored, so anything new starts on. A server switched off keeps its
process, but its tools are not offered to the model; a skill switched off is hidden
from ``/<name>`` and from the model; a nudge switched off is skipped by the cascade.
Policies have no switch.
"""
from __future__ import annotations

from .preferences import load_disabled, save_disabled

TOGGLE_KINDS = ("server", "skill", "nudge")


class Toggles:
    def __init__(self) -> None:
        servers, skills, nudges = load_disabled()
        self.disabled: dict[str, set[str]] = {
            "server": set(servers), "skill": set(skills), "nudge": set(nudges)}

    def enabled(self, kind: str, name: str) -> bool:
        return name not in self.disabled[kind]

    def set_enabled(self, kind: str, name: str, enabled: bool) -> None:
        if kind not in TOGGLE_KINDS:
            raise ValueError(f"unknown toggle kind {kind!r}; expected one of {TOGGLE_KINDS}")
        if enabled:
            self.disabled[kind].discard(name)
        else:
            self.disabled[kind].add(name)
        save_disabled(self.disabled["server"], self.disabled["skill"], self.disabled["nudge"])

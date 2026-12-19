"""A profiler found and tried on this machine, by the script the nodes run too
(``node/tool.sh``): on PATH, where its suite installs it, or in the site's modules."""
from __future__ import annotations

import os
import subprocess

SCRIPT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "node", "tool.sh")
_FOUND: dict[tuple[str, str], str] = {}


def find(name: str) -> tuple[str, str]:
    """``(its path, "")`` when *name* works here, else ``("", why not)``. A tool found is
    kept; one that is not is looked for again, since it may be installed meanwhile."""
    key = (name, os.environ.get("PATH", ""))
    if key in _FOUND and os.path.exists(_FOUND[key]):
        return _FOUND[key], ""
    try:
        done = subprocess.run(["bash", SCRIPT, name], capture_output=True, text=True, timeout=240)
    except (OSError, subprocess.SubprocessError) as exc:
        return "", f"{name} could not be looked for: {exc}"
    path = done.stdout.strip()
    if done.returncode or not path:
        return "", done.stderr.strip().splitlines()[-1] if done.stderr.strip() else f"{name} does not work here"
    _FOUND[key] = path
    return path, ""


def first(names: tuple[str, ...]) -> tuple[str, str, dict[str, str]]:
    """The first of *names* that works here as ``(name, path, passed over)``, *passed over*
    saying why for each one tried before it; names and paths empty when none does."""
    passed: dict[str, str] = {}
    for name in names:
        path, why = find(name)
        if path:
            return name, path, passed
        passed[name] = why
    return "", "", passed

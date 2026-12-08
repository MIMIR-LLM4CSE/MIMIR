"""The workspace's code map as this server reports it: whole for the editor's map tab,
summed up for the model, and its architecture in figures; the map of another tree (a
proxy's living elsewhere) likewise."""
from __future__ import annotations

import time
from collections import Counter

from ...shared import code_map

# The drawer asks every few seconds while it is open; a walk of a large tree is not free,
# and the code it reports moves at the pace of edits.
_PANEL_TTL_SECS = 30.0
# Per tree, the last few: the drawer maps the workspace while the tab may draw another.
_KEPT_TREES = 4
_LAST: dict[str, tuple[float, dict]] = {}


def current(root: str, *, refresh: bool = False) -> dict:
    """The map of *root*, rescanned at most once per TTL unless *refresh*."""
    now = time.monotonic()
    at, found = _LAST.pop(root, (0.0, None))
    if refresh or found is None or now - at > _PANEL_TTL_SECS:
        at, found = now, code_map.scan(root)
    _LAST[root] = (at, found)
    while len(_LAST) > _KEPT_TREES:
        _LAST.pop(next(iter(_LAST)))
    return found


def architecture(root: str, *, refresh: bool = False) -> dict:
    """What the code of *root* is made of and what to look at in it (``mimir.architecture/1``)."""
    m = current(root, refresh=refresh)
    langs = Counter(f["lang"] for f in m["files"])
    breaks = [e for e in m["edges"] if e["breaks"]]
    return {
        "files": len(m["files"]),
        "modules": len(m["modules"]),
        "languages": [{"lang": lang, "files": n} for lang, n in langs.most_common()],
        "rule_breaks": len(breaks),
        "first_break": breaks[0]["from"] if breaks else "",
        "cycles": len(m["cycles"]),
        "bindings": sum(1 for e in m["edges"] if e["kind"] == "binding"),
        "unresolved": sum(m["unresolved"].values()),
        "truncated": bool(m["truncated"]),
        "max_files": code_map.MAX_FILES,
        **(components(m) if m["files"] else {"components": [], "links": []}),
    }


def components(m: dict) -> dict:
    """The components and the links between them, tests aside: the code at a glance."""
    shown = {c["id"] for c in m["components"] if not c["tests"]}
    comp_of = {f["id"]: f["component"] for f in m["files"]}
    mod_comp = {mod["id"]: mod["component"] for mod in m["modules"]}
    files = Counter(f["component"] for f in m["files"])
    breaks = Counter(comp_of[e["from"]] for e in m["edges"] if e["breaks"])
    cycles = Counter(mod_comp[c[0]] for c in m["cycles"] if c)
    links: dict[tuple[str, str], dict] = {}
    for e in m["edges"]:
        a, b = comp_of[e["from"]], comp_of[e["to"]]
        if a != b and a in shown and b in shown and e["sure"] == "exact":
            link = links.setdefault((a, b), {"from": a, "to": b, "n": 0, "breaks": 0})
            link["n"] += 1
            link["breaks"] += bool(e["breaks"])
    return {
        "components": [{"id": c["id"], "name": c["name"], "tier": c["tier"], "files": files[c["id"]],
                        "breaks": breaks[c["id"]], "cycles": cycles[c["id"]]}
                       for c in sorted(m["components"], key=lambda c: (-c["tier"], -files[c["id"]]))
                       if c["id"] in shown],
        "links": sorted(links.values(), key=lambda link: (link["from"], link["to"])),
    }

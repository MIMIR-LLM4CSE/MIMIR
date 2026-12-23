"""What an edit of a file compiles again, read from the dependencies the build tools wrote.

Ninja keeps them in its log (``ninja -t deps``); make, CMake and Cargo leave make-format
files (``*.d`` from gcc, clang and Cargo, ``.deps/*.Po``, ``depend.make``,
``compiler_depend.make``). A header every translation unit includes costs a whole rebuild
at each edit: said at the baseline, it is a cost the campaign can avoid.
"""
from __future__ import annotations

import os
import shutil
import subprocess

from ..paths.work_root import PROXY_STORE_DIRNAME
from .workspace import SKIPPED_DIRS

_MAKE_DEPS = (".d", ".Po")
_MAKE_DEP_FILES = ("depend.make", "compiler_depend.make")
_MAX_FILES = 20_000
_SKIP_DIRS = SKIPPED_DIRS | {PROXY_STORE_DIRNAME}


def _make_rules(text: str) -> dict[str, set[str]]:
    """``target: deps`` rules of a make-format file, continuation lines joined."""
    rules: dict[str, set[str]] = {}
    for line in text.replace("\\\n", " ").splitlines():
        if ":" not in line or line.startswith(("\t", "#")):
            continue
        target, _, deps = line.partition(": ")
        if not deps and line.endswith(":"):
            continue  # a phony rule for a header, which -MP writes
        rules.setdefault(target.strip(), set()).update(d for d in deps.split() if d)
    return rules


def _ninja_rules(build_dir: str) -> dict[str, set[str]]:
    ninja = shutil.which("ninja")
    if not ninja or not os.path.isfile(os.path.join(build_dir, "build.ninja")):
        return {}
    try:
        out = subprocess.run([ninja, "-C", build_dir, "-t", "deps"], capture_output=True,
                             text=True, errors="replace", timeout=60).stdout
    except (OSError, subprocess.SubprocessError):
        return {}
    rules: dict[str, set[str]] = {}
    target = ""
    for line in out.splitlines():
        if line and not line.startswith(" ") and ":" in line:
            target = line.split(":", 1)[0].strip()
            rules[target] = set()
        elif line.strip() and target:
            rules[target].add(line.strip())
    return rules


def _resolved(dep: str, where: str, root: str) -> str:
    """A relative *dep* of a file in *where*: relative to the directory the compiler ran in,
    which is *where* or one of its parents up to *root*; the first that holds it."""
    base = where
    while True:
        candidate = os.path.normpath(os.path.join(base, dep))
        if os.path.exists(candidate):
            return candidate
        if os.path.realpath(base) == os.path.realpath(root) or os.path.dirname(base) == base:
            return os.path.normpath(os.path.join(where, dep))
        base = os.path.dirname(base)


def rules_under(root: str) -> dict[str, set[str]]:
    """Every dependency rule the build left under *root*: target -> the files it reads."""
    rules: dict[str, set[str]] = {}
    seen = 0
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in _SKIP_DIRS]
        if "build.ninja" in filenames:
            rules.update(_ninja_rules(dirpath))
        for name in filenames:
            seen += 1
            if seen > _MAX_FILES:
                return rules
            if name.endswith(_MAKE_DEPS) or name in _MAKE_DEP_FILES:
                try:
                    with open(os.path.join(dirpath, name), encoding="utf-8", errors="replace") as fh:
                        found = _make_rules(fh.read())
                except OSError:
                    continue
                for target, deps in found.items():
                    rules.setdefault(target, set()).update(
                        d if os.path.isabs(d) else _resolved(d, dirpath, root) for d in deps)
    return rules


def dependents(rules: dict[str, set[str]], path: str) -> list[str]:
    """The targets an edit of *path* compiles again."""
    real = os.path.realpath(path)
    return sorted(t for t, deps in rules.items()
                  if any(d == path or os.path.realpath(d) == real for d in deps))


def rebuild_note(root: str, paths: list[str], build_s: float) -> str | None:
    """What to say, at the baseline, when an edit of a file in *paths* recompiles much; None
    when nothing does or the build is short."""
    if build_s < 60:
        return None
    rules = rules_under(root)
    if not rules:
        return None
    costly = sorted(((len(dependents(rules, p)), p) for p in paths), reverse=True)
    costly = [(n, p) for n, p in costly if n > 5]
    if not costly:
        return None
    said = ", ".join(f"{os.path.relpath(p, root)} recompiles {n} files" for n, p in costly[:3])
    return (f"the build took {build_s:.0f} s, and an edit of {said}: before the first trial, make "
            "each edit cheap (build the measured target alone, move what changes out of the headers "
            "everything includes, or turn off what the measured case does not run), then rebaseline")

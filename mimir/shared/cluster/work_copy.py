"""A copy of the project where the compute nodes see it, for work the original cannot host.

The work is done in the copy: a clone on a branch of its own, with the original as its
remote, so the work goes back as a branch for the user to merge. Without git it is copied
as files. Which session works in the copy (a new one through ``MIMIR.md``, or this one
through ``adopt``) has no bearing on any of this.
"""
from __future__ import annotations

import os
import shutil
import time

from ..atomic import read_json, write_json
from ..git_project import PUT_UNDER_GIT, git
from ..paths.extensions import MIMIR_DIRNAME, MIMIR_MD_FILENAME
from ..paths.moved import moved
from ..paths.protected import PROXY_STORE_DIRNAME
from ..paths.state import ensure_private_dir, workspace_id
from .node_runtime import RUNTIME_DIRNAME

MARKER = os.path.join(MIMIR_DIRNAME, "work_copy.json")

# What a store's copy leaves behind: runs and sessions belong to where they ran, an
# optimisation's baseline measured elsewhere describes elsewhere, and the staged node
# code is staged again where the copy submits.
_STORE_SKIPPED = ("runs", "opt_runs", "history", RUNTIME_DIRNAME)

_CLONE_TIMEOUT = 1800


def copies_base(root: str) -> str:
    """The per-user directory under *root* that holds the copies."""
    return os.path.join(root, f"mimir-copies-{os.getuid()}")


def marker(work_root: str) -> dict | None:
    """What *work_root* says it is a copy of, or None when it is no copy."""
    found = read_json(os.path.join(work_root, MARKER))
    return found if isinstance(found, dict) else None


def _copy_store(origin: str, work: str) -> list[str]:
    """Copy the proxy store, its paths moved to the copy; the names of what it holds."""
    src, dst = os.path.join(origin, PROXY_STORE_DIRNAME), os.path.join(work, PROXY_STORE_DIRNAME)
    if not os.path.isdir(src):
        return []
    shutil.copytree(src, dst, dirs_exist_ok=True, symlinks=True,
                    ignore=lambda d, names: [n for n in names if n.endswith(".lock") or (
                        os.path.realpath(d) == os.path.realpath(src) and n in _STORE_SKIPPED)])
    for here, _dirs, files in os.walk(dst):
        for name in files:
            if name.endswith(".json"):
                path = os.path.join(here, name)
                data = read_json(path)
                if data is not None:
                    write_json(path, moved(data, origin, work), indent=2)
    registry = read_json(os.path.join(dst, "registry.json")) or {}
    return sorted(registry) if isinstance(registry, dict) else []


def _exclude(copy_top: str, *rel_paths: str) -> None:
    """Keep the copy's own records out of its commits (``.git/info/exclude``)."""
    path = os.path.join(copy_top, ".git", "info", "exclude")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a", encoding="utf-8") as fh:
        for rel in rel_paths:
            fh.write("/" + rel.replace(os.sep, "/") + "\n")


def _tracked(copy_top: str, rel: str) -> bool:
    found, _ = git(["ls-files", "--error-unmatch", rel], copy_top)
    return found


def _note_copy(work: str, record: dict) -> None:
    """Add to the copy's MIMIR.md what the copy is, for whichever session opens there."""
    if record["git"]:
        made = (f"a clone on branch {record['branch']} (from {record['base_commit'][:12]}) "
                "with the original as its remote 'origin'; the work goes back by committing "
                f"and pushing that branch (git push origin {record['branch']}), for the user "
                "to merge")
    else:
        made = ("a copy of the files, without git; the work goes back by copying the "
                "changed files to the original, where it has not changed since")
    lines = [f"## This directory is a work copy of {record['origin']}",
             f"Made {record['created_at']} so the compute nodes see the work: {made}."]
    if record["purged"]:
        lines.append("The site purges this directory: bring the work back before it goes"
                     + (" (each new best of an optimisation is pushed to the original's "
                        "branch as it is found)." if record["git"] else "."))
    if record.get("proxies"):
        lines.append("Proxies registered here: " + ", ".join(record["proxies"]) + ".")
    path = os.path.join(work, MIMIR_MD_FILENAME)
    lead = ""
    if os.path.isfile(path) and os.path.getsize(path):
        with open(path, encoding="utf-8", errors="replace") as fh:
            text = fh.read()
        lead = "\n" * (2 - (len(text) - len(text.rstrip("\n"))))
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(lead + "\n".join(lines) + "\n")


def copy_project(origin: str, root: str, *, purged: bool) -> tuple[dict | None, str]:
    """Copy the project at *origin* under *root*: ``(record, "")`` or ``(None, why not)``.

    A git project is cloned (with its uncommitted changes and untracked files) onto a
    branch of its own; without git installed it is copied as files. A project git could
    hold but does not is refused, with the way to put it under git.
    """
    origin = os.path.realpath(origin)
    base = copies_base(root)
    if not ensure_private_dir(base):
        return None, (f"{base} is not safely this user's (another owner, a symlink, or not "
                      "a directory), so a copy there could be read or changed by someone else.")
    top = ""
    if shutil.which("git"):
        found, out = git(["rev-parse", "--show-toplevel"], origin)
        top = os.path.realpath(out) if found and out else ""
        if not top:
            return None, "The project is not under git, so there is no clone to make. " + PUT_UNDER_GIT
        has_head, _ = git(["rev-parse", "--verify", "--quiet", "HEAD"], top)
        if not has_head:
            return None, "The repository has no commit yet, so there is nothing to clone. " + PUT_UNDER_GIT
    dest_top = os.path.join(base, workspace_id(top or origin))
    if os.path.exists(dest_top):
        return None, (f"{dest_top} already exists: a copy made before. Work there "
                      "(cluster_workspace(op='adopt')), or remove it to copy afresh.")
    rel = os.path.relpath(origin, top) if top else "."
    work = os.path.normpath(os.path.join(dest_top, rel))
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    record: dict = {"origin": origin, "copy": work, "root": root, "purged": purged,
                    "created_at": time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime()),
                    "git": bool(top)}
    try:
        if top:
            cloned, out = git(["clone", "--quiet", "--no-hardlinks", top, dest_top], base,
                              timeout=_CLONE_TIMEOUT)
            if not cloned:
                shutil.rmtree(dest_top, ignore_errors=True)
                return None, f"git clone failed: {out.splitlines()[-1] if out else 'no output'}"
            branch = f"mimir/copy-{stamp}"
            git(["checkout", "--quiet", "-b", branch], dest_top)
            _, base_commit = git(["rev-parse", "HEAD"], dest_top)
            patch = os.path.join(base, f".{os.path.basename(dest_top)}.patch")
            git(["diff", "HEAD", "--binary", f"--output={patch}"], top)
            if os.path.isfile(patch):
                if os.path.getsize(patch):
                    applied, out = git(["apply", "--binary", patch], dest_top)
                    if not applied:
                        record["uncommitted_not_carried"] = (out.splitlines()[-1] if out
                                                             else "git apply failed")
                os.remove(patch)
            listed, out = git(["ls-files", "--others", "--exclude-standard", "-z"], top)
            for name in (out.split("\0") if listed else []):
                if name and os.path.isfile(os.path.join(top, name)):
                    dst = os.path.join(dest_top, name)
                    os.makedirs(os.path.dirname(dst), exist_ok=True)
                    shutil.copy2(os.path.join(top, name), dst)
            record.update(branch=branch, base_commit=base_commit, copy_top=dest_top,
                          origin_top=top)
        else:
            skipped = {os.path.join(origin, PROXY_STORE_DIRNAME)}
            shutil.copytree(origin, work, symlinks=True, ignore=lambda d, names: [
                n for n in names if os.path.join(d, n) in skipped])
        record["proxies"] = _copy_store(origin, work)
        write_json(os.path.join(work, MARKER), record, indent=2)
        _note_copy(work, record)
        if top:
            # The copy's records and its MIMIR.md speak of the copy, not of the project:
            # they stay out of what goes back, a tracked MIMIR.md included.
            notes = os.path.relpath(os.path.join(work, MIMIR_MD_FILENAME), dest_top)
            records = os.path.relpath(os.path.join(work, MARKER), dest_top)
            if _tracked(dest_top, notes):
                git(["update-index", "--skip-worktree", notes], dest_top)
                _exclude(dest_top, records)
            else:
                _exclude(dest_top, records, notes)
    except OSError as exc:
        shutil.rmtree(dest_top, ignore_errors=True)
        return None, f"The copy failed and was removed: {exc}"
    return record, ""


def _commit_all(copy_top: str, message: str) -> None:
    git(["add", "-A"], copy_top)
    listed, changed = git(["diff", "--cached", "--name-only"], copy_top)
    if listed and changed.strip():
        git(["-c", "user.name=MIMIR", "-c", "user.email=mimir@localhost",
             "commit", "--quiet", "-m", message], copy_top)


def checkpoint(work_root: str, message: str) -> str:
    """Push the copy's branch to the original when the copy lies on a filesystem the
    site purges: "" when done or not needed, else why not. Only a branch moves there."""
    rec = marker(work_root)
    if not rec or not rec.get("purged") or not rec.get("git"):
        return ""
    _commit_all(rec["copy_top"], message)
    pushed, out = git(["push", "--quiet", "origin", rec["branch"]], rec["copy_top"])
    return "" if pushed else (out.splitlines()[-1] if out else "git push failed")

"""A copy of the repository for a sub-agent's own axis: a git worktree on a branch of
its own, committed and handed back when the child ends, and swept when abandoned.

The repository is the workspace's, or the one holding a tree the caller names (a proxy
living elsewhere). A copy's descriptor says where its child works (``subdir``, the tree's
place in the repository) and which proxy store it shares (``store``, the tree's).
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import shutil
import threading
import time
from ....shared.atomic import write_json
from ....shared.jobs import SLURM_JOB_ID, recorded_terminal_state
from ....shared.paths.state import ensure_private_dir, scratch_home, site_scratch
from ....shared.cluster import shared_roots
from ....shared.cluster.site import LOCAL_NAME
from ....shared.git_project import PUT_UNDER_GIT, git
from ....shared.paths.work_root import current_store_dir, store_dir_of


def _copies_root() -> tuple[str, bool]:
    """Where copies go, and whether the compute nodes see it: the user's choice, else a
    scratch directory a probe saw the nodes write to (``shared_roots``), else the site's
    scratch (``state_paths.site_scratch``)."""
    # Not the workspace or the state dir: a root under quota cannot hold a checkout plus
    # everything a build writes. Deliberately NOT under the scratchpad either — that path
    # is writable without approval (state_paths.standing_roots), and a copy placed there
    # would take every edit the child makes out of the approval layer.
    chosen = os.environ.get("MIMIR_SUBAGENT_COPIES_DIR", "").strip()
    if chosen:
        return os.path.abspath(os.path.expanduser(chosen)), True
    for candidate in shared_roots.candidates():
        if (candidate["purged"] and os.path.isdir(candidate["path"])
                and shared_roots.node_view(LOCAL_NAME, "", candidate["path"]) == shared_roots.VISIBLE):
            return candidate["path"], True
    return site_scratch()


_ROOT, WORKTREE_BASE_SHARED = _copies_root()
WORKTREE_BASE = os.path.join(_ROOT, f"mimir-worktrees-{os.getuid()}")


# How many *finished* copies one session keeps, the copy being made not counted. A
# finished copy is worth keeping — it holds the build tree, which git never had and
# which cost the axis its compile — but nothing reclaims /tmp on its own, so this count
# is the bound: making the next copy drops the oldest beyond it.
SUBAGENT_WORKTREES_KEPT = 3

# The branches a child of this process is continuing, from the moment it is resolved
# until its thread ends: two calls continuing one branch at once would share its copy,
# and its card says "running" only once the child has started.
_CONTINUED: set[str] = set()
_CONTINUED_LOCK = threading.Lock()


def repo_root(root: str = "") -> str:
    """The git repository holding *root* (else the tree this agent works in), or "" when
    there is none."""
    root = root or os.environ.get("MCP_FILES_ROOT") or os.getcwd()
    if not os.path.isdir(root):
        return ""
    ok, out = git(["rev-parse", "--show-toplevel"], root)
    return out if ok and out else ""


def copies_dir(repo: str) -> str:
    """Where the copies of *repo* go: one directory per repository, two of the same name
    (a project and its clone on a shared filesystem) kept apart."""
    digest = hashlib.sha256(os.path.realpath(repo).encode()).hexdigest()[:8]
    return os.path.join(WORKTREE_BASE, f"{os.path.basename(repo)}-{digest}")


def work_tree(wt: dict) -> str:
    """Where a copy's child works: the copy, at the place its tree has in the repository."""
    return os.path.join(wt["path"], wt["subdir"]) if wt.get("subdir") else wt["path"]


def sibling_cards(session: str) -> tuple[str, list[dict]]:
    """``(parent dir, cards)`` of every child of this session's parent, newest first; best-effort."""
    parent = session.rsplit("/subagents/", 1)[0] if "/subagents/" in session else ""
    if not parent:
        return "", []
    try:
        from ....shared.paths.state import subagents_dir
        base = subagents_dir(parent)
        names = sorted(os.listdir(base))
    except Exception:
        return "", []
    # Newest first, by the card's own clock and then by when it was last written. The
    # timestamp has second resolution and a fan-out starts its children inside one
    # second, so on its own it would leave the order of a tie to the filesystem.
    rows = []
    for name in names:
        card_path = os.path.join(base, name, "subagent.json")
        try:
            with open(card_path, encoding="utf-8") as fh:
                card = json.load(fh)
            rows.append((card.get("started_at", ""), os.path.getmtime(card_path), card))
        except Exception:
            continue
    rows.sort(key=lambda row: (row[0], row[1]), reverse=True)
    return base, [row[2] for row in rows]


def runs_slurm_jobs(session: str) -> bool:
    """Whether a Slurm job this child submitted may still be running: one not settled.

    Its job reads and writes its copy, so the copy must outlive the child. A submission
    with no terminal state recorded counts, up to the horizon past which the client
    stops counting it too (``MIMIR_SLURM_STALE_AFTER``).
    """
    if not session:
        return False
    try:
        from ....shared.paths.state import session_dir
        root = os.path.join(session_dir(session), "hpc_jobs")
        names = os.listdir(root)
    except Exception:
        return False
    try:
        horizon = max(3600.0, float(os.environ.get("MIMIR_SLURM_STALE_AFTER") or 7 * 24 * 3600))
    except ValueError:
        horizon = 7 * 24 * 3600.0
    now = time.time()
    for name in names:
        job_dir = os.path.join(root, name)
        try:
            submitted = os.path.getmtime(os.path.join(job_dir, SLURM_JOB_ID))
        except OSError:
            continue
        if not recorded_terminal_state(job_dir) and now - submitted < horizon:
            return True
    return False


def card_is_live(card: dict) -> bool:
    """Whether a "running" card's process still exists (no pid, or another user's, counts as live)."""
    if card.get("state") != "running":
        return False
    pid = card.get("pid")
    if not isinstance(pid, int):
        return True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    return True


def commit_copy(path: str, message: str) -> tuple[list[str], str]:
    """Stage and commit whatever the copy holds; ``(files, diffstat)``.

    Called when the child finishes and before a copy is reclaimed, so no work is dropped.
    A pick, merge or revert left half done (a merge stopped on a conflict) is undone first:
    committed, its conflict markers would pass for work.
    """
    for head, op in (("CHERRY_PICK_HEAD", "cherry-pick"), ("MERGE_HEAD", "merge"), ("REVERT_HEAD", "revert")):
        found, where = git(["rev-parse", "--git-path", head], path)
        if found and os.path.exists(os.path.join(path, where)):
            git([op, "--abort"], path)
    git(["add", "-A"], path)
    ok, changed = git(["diff", "--cached", "--name-only"], path)
    files = [f for f in changed.splitlines() if f] if ok else []
    ok, stat = git(["diff", "--cached", "--stat"], path)
    diffstat = stat if ok else ""
    if files:
        git(["-c", "user.name=MIMIR", "-c", "user.email=mimir@localhost",
              "commit", "-m", message], path)
    return files, diffstat


def drop_branch_if_empty(repo: str, branch: str, base: str) -> bool:
    """Delete *branch* if it is still at the *base* commit it was cut from; whether it went."""
    if not branch or not base:
        return False
    ok, tip = git(["rev-parse", branch], repo)
    if not ok or tip != base:
        return False
    deleted, _ = git(["branch", "-D", branch], repo)
    return deleted


def marker_path(repo: str, child_key: str) -> str:
    """Where a copy's marker lives: beside the copy, never inside it.

    Inside, ``git add -A`` would commit it into the axis. Beside, it survives the copy
    being emptied and stays out of every diff.
    """
    return os.path.join(copies_dir(repo), f"{child_key}.mimir.json")


def write_marker(path: str, marker: dict) -> None:
    """Record who a copy belongs to, before it can be used. Best effort."""
    try:
        write_json(path, marker)
    except OSError:
        pass


def drop_copy(wt: dict, child_key: str = "") -> bool:
    """Commit whatever the copy holds, remove it, and drop a branch that carries nothing.

    The single way a copy ever goes, so the commit can never be skipped by one caller
    and not the other: a copy taken with uncommitted work in it is work destroyed.
    """
    path, repo = wt.get("path", ""), wt.get("repo", "")
    if not path or not repo:
        return False
    commit_copy(path, f"sub-agent {os.path.basename(path)}: reclaimed unfinished work")
    removed, _ = git(["worktree", "remove", "--force", path], repo)
    git(["worktree", "prune"], repo)
    if not removed:
        return False
    drop_branch_if_empty(repo, wt.get("branch") or "", wt.get("base") or "")
    with contextlib.suppress(OSError):
        os.remove(marker_path(repo, child_key or os.path.basename(path)))
    return True


def sweep_orphan_copies(repo: str) -> None:
    """Drop copies of this repository whose owner process and card are both gone.

    A copy without a marker is judged by git: one it does not register is unused.
    """
    base = copies_dir(repo)
    if not os.path.isdir(base):
        return
    ok, listed = git(["worktree", "list", "--porcelain"], repo)
    registered = {line.split(" ", 1)[1] for line in listed.splitlines()
                  if ok and line.startswith("worktree ")}
    try:
        from ....shared.paths.state import sessions_root
        sessions = sessions_root()
    except Exception:
        return
    for name in sorted(os.listdir(base)):
        path = os.path.join(base, name)
        if not os.path.isdir(path):
            continue
        marker = marker_path(repo, name)
        try:
            with open(marker, encoding="utf-8") as fh:
                owner = json.load(fh)
        except (OSError, json.JSONDecodeError):
            if os.path.realpath(path) not in {os.path.realpath(p) for p in registered}:
                shutil.rmtree(path, ignore_errors=True)
            continue
        if card_is_live({"state": "running", "pid": owner.get("pid")}):
            continue
        if runs_slurm_jobs(owner.get("session", "")):
            continue
        if os.path.isdir(os.path.join(sessions, owner.get("session", ""))):
            continue          # its session still holds its card; the per-session rule owns it
        drop_copy(owner, name)


def reclaim_worktrees(session: str, keep: int) -> None:
    """Drop this session's finished copies on disk beyond the *keep* most recent.

    Running children (by the pid on their card) and copies a Slurm job of theirs may
    still be using are never counted or removed.
    """
    _, cards = sibling_cards(session)
    # A continued child works in the copy of the card it continues: that older card is
    # finished, but the copy is not, so whoever holds a path keeps it from every card.
    held = {os.path.realpath(w["path"]) for w in (
                (c.get("workspace") or {}) for c in cards
                if card_is_live(c) or runs_slurm_jobs(c.get("session", "")))
            if w.get("path")}
    with _CONTINUED_LOCK:
        continued = set(_CONTINUED)
    copies: list[dict] = []
    seen: set[str] = set()
    for card in cards:
        w = card.get("workspace") or {}
        if not (w.get("path") and w.get("repo") and os.path.isdir(w["path"])):
            continue
        real = os.path.realpath(w["path"])
        if real in held or real in seen or w.get("branch") in continued:
            continue
        seen.add(real)
        copies.append(w)
    for wt in copies[keep:]:
        drop_copy(wt)


def _within(path: str, root: str) -> bool:
    path, root = os.path.realpath(path), os.path.realpath(root)
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def create_worktree(child_key: str, session: str = "", root: str = "") -> tuple[dict | None, str]:
    """Add a worktree for this child, of the repository holding *root* (else the
    workspace's). Returns (descriptor, error message)."""
    tree = os.path.abspath(os.path.expanduser(root or os.environ.get("MCP_FILES_ROOT") or os.getcwd()))
    if root and not os.path.isdir(tree):
        return None, f"{root} is not a directory: there is no tree to copy."
    repo = repo_root(tree)
    if not repo:
        where = f"{tree} is not in" if root else "this workspace is not"
        return None, (
            f"a sub-agent that writes needs a copy of the repository, and {where} a git "
            "repository — so there is none to make. " + PUT_UNDER_GIT + " If "
            "they decline, delegate the reading and do the writing yourself."
        )
    branch = f"mimir/{child_key}"
    path = os.path.join(copies_dir(repo), child_key)
    if _within(path, scratch_home()):
        return None, (
            f"the copies directory ({WORKTREE_BASE}) is inside the scratchpad, which is "
            f"writable without approval, so a copy there would take the sub-agent's edits "
            f"out of the approval layer. Ask the user to point mimir.subagents.copiesDir "
            f"elsewhere.")
    # The per-user directory is what others cannot enter; the repository's under it
    # inherits that.
    if not ensure_private_dir(WORKTREE_BASE):
        return None, (
            f"the copies directory {WORKTREE_BASE} is not safely this user's (another "
            f"owner, a symlink, or not a directory), so a copy there could be read or "
            f"changed by someone else. Ask the user to remove it or to point "
            f"mimir.subagents.copiesDir elsewhere.")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    # Before adding one, not after: the copies this session is done with are what makes
    # room for this one, and reclaiming them later would mean nothing ever did.
    if session:
        reclaim_worktrees(session, SUBAGENT_WORKTREES_KEPT)
    # A copy whose directory went without git being told still holds its registration,
    # and those accumulate in .git/worktrees/ where only this ever looks.
    git(["worktree", "prune"], repo)
    # And the ones no session remembers any more: a deleted conversation takes its cards
    # with it, and the per-session rule above can no longer see what it left behind.
    sweep_orphan_copies(repo)
    # From HEAD, not from the working tree: a worktree cannot carry uncommitted changes,
    # and saying so beats a child hunting for code it cannot find.
    ok, out = git(["worktree", "add", "-b", branch, path, "HEAD"], repo)
    if not ok:
        return None, f"could not create the working copy: {out.splitlines()[-1] if out else 'git failed'}"
    # The commit it was cut from, kept as long as the copy is: it is what later tells a
    # branch carrying an axis from one carrying nothing, whatever the repository's HEAD
    # has moved on to by then.
    based, base = git(["rev-parse", "HEAD"], path)
    subdir = os.path.relpath(os.path.realpath(tree), os.path.realpath(repo))
    descriptor = {"repo": repo, "branch": branch, "path": path,
                  "base": base if based else "",
                  "subdir": "" if subdir == os.curdir else subdir,
                  # The tree's proxy store, shared with the caller: its references and
                  # suites are keyed by their own names, a fork's session by the fork's.
                  "store": store_dir_of(tree) if root else current_store_dir()}
    # Written before the copy is handed over, so no sweep can ever find it unowned: the
    # card that says the same thing lands a moment later, in the child's own thread.
    write_marker(marker_path(repo, child_key),
                  {**descriptor, "session": session, "pid": os.getpid()})
    return descriptor, ""


def finish_worktree(wt: dict, task: str, succeeded: bool) -> dict:
    """Commit the axis on its branch and keep the copy (its build tree); drop an empty branch."""
    path, branch, repo = wt["path"], wt["branch"], wt["repo"]
    base = wt.get("base", "")
    report = {"branch": branch, "path": path, "repo": repo, "base": base,
              "subdir": wt.get("subdir", ""), "store": wt.get("store", ""),
              "files_changed": [], "diffstat": "", "kept": True}

    if not succeeded:
        # Staged, not committed: a run that stopped early is continued in its copy, and
        # a commit taken mid-edit would have to be undone before that could start.
        git(["add", "-A"], path)
        ok, changed = git(["diff", "--cached", "--name-only"], path)
        report["files_changed"] = [f for f in changed.splitlines() if f] if ok else []
        ok, stat = git(["diff", "--cached", "--stat"], path)
        report["diffstat"] = stat if ok else ""
        report["note"] = (
            f"The run did not finish. Its copy is at {path}, with its uncommitted state "
            f"left as it was — that state is the only place that work exists. Spawn a "
            f"sub-agent with continue_from=<its session> to carry it on there.")
        return report

    files, diffstat = commit_copy(
        path, f"sub-agent {os.path.basename(path)}: {task[:120]}")
    report["files_changed"], report["diffstat"] = files, diffstat
    if files:
        report["committed"] = True
        report["note"] = (
            f"Its work is committed on {branch}, and the copy is still at {path}. Git "
            f"refuses to check that branch out anywhere else while the copy holds it, "
            f"so bring the work over with merge or cherry-pick, not checkout. Compare the "
            f"axes and merge the one you keep yourself; axes measured on optimisation "
            f"proxies are merged and measured together with proxy_merge, unasked, once "
            f"two or more are back.")
        return report

    # Nothing written: the branch is still at the commit it was cut from and carries
    # nothing. Detaching first is what lets it go — git will not delete a branch a
    # worktree has checked out, and the copy itself is worth keeping either way. If
    # either step fails the branch is still there, and the report has to keep saying so.
    git(["checkout", "--detach"], path)
    if drop_branch_if_empty(repo, branch, base):
        report["branch"] = ""
        report["note"] = f"It changed no file, so it has no branch. Its copy is at {path}."
    else:
        report["note"] = (f"It changed no file. Its copy is at {path}, and {branch} is "
                          f"still where it was cut from.")
    return report


def _refuse(branch: str, message: str) -> tuple[None, None, str]:
    release_continued(branch)
    return None, None, message


def release_continued(branch: str) -> None:
    """Let *branch* be continued again: its child has ended (or never started)."""
    with _CONTINUED_LOCK:
        _CONTINUED.discard(branch)


def _branch_holder(repo: str, branch: str) -> str:
    """The worktree that has *branch* checked out, or ""."""
    ok, listed = git(["worktree", "list", "--porcelain"], repo)
    path = ""
    for line in listed.splitlines() if ok else []:
        if line.startswith("worktree "):
            path = line.split(" ", 1)[1]
        elif line == f"branch refs/heads/{branch}":
            return path
    return ""


def _marked(child_key: str) -> dict:
    """The copy *child_key*'s marker names, whichever repository it is of: a child killed
    before its card named its copy left only that."""
    try:
        bases = sorted(os.listdir(WORKTREE_BASE))
    except OSError:
        return {}
    for base in bases:
        try:
            with open(os.path.join(WORKTREE_BASE, base, f"{child_key}.mimir.json"), encoding="utf-8") as fh:
                marker = json.load(fh)
        except (OSError, json.JSONDecodeError):
            continue
        return {k: v for k, v in marker.items() if k in ("repo", "branch", "path", "base", "subdir", "store")}
    return {}


def continue_worktree(previous: str, child_key: str,
                      session: str) -> tuple[dict | None, dict | None, str]:
    """The copy a new child continues *previous*'s work in: ``(descriptor, card, error)``.

    Its branch, in the repository it was cut from, so one axis stays one line of commits;
    its copy while it stands (build tree, staged work), else a new copy of that branch.
    Claimed until ``release_continued``.
    """
    key = os.path.basename(previous.strip().rstrip("/"))
    base, cards = sibling_cards(session)
    card = next((c for c in cards
                 if os.path.basename(c.get("session", "")) == key), None)
    if card is None:
        return None, None, (f"no sub-agent {key!r} in this conversation; continue_from takes "
                            f"the session of one of its sub-agents (sub-…).")
    if card_is_live(card):
        return None, None, (f"{key} is still running (a child stopped on its budget finishes "
                            f"its step first). Wait for it to land, then continue it.")
    ws = dict(card.get("workspace") or {}) or _marked(key)
    branch = ws.get("branch") or ""
    if not branch:
        return None, None, (f"{key} changed no file, so it has no branch to continue. "
                            f"Start a new sub-agent instead.")
    repo = ws.get("repo") or ""
    if not repo or os.path.realpath(repo_root(repo) or "") != os.path.realpath(repo):
        return None, None, (f"{key}'s repository ({repo or 'not recorded'}) is no longer a git "
                            "repository, so its branch cannot be continued.")
    with _CONTINUED_LOCK:
        if branch in _CONTINUED:
            return None, None, f"{key}'s branch {branch} is already being continued by another sub-agent."
        _CONTINUED.add(branch)
    for other in cards:
        if (card_is_live(other) and other is not card
                and (other.get("workspace") or {}).get("branch") == branch):
            return _refuse(branch, (f"{branch} is already being continued by "
                                    f"{os.path.basename(other.get('session', ''))}."))
    ok, _ = git(["rev-parse", "--verify", "--quiet", f"refs/heads/{branch}"], repo)
    if not ok:
        return _refuse(branch, f"{key}'s branch {branch} no longer exists; nothing to continue.")

    git(["worktree", "prune"], repo)
    holder = _branch_holder(repo, branch)
    path = ws.get("path") or ""
    if holder and os.path.realpath(holder) == os.path.realpath(path):
        pass                                   # its own copy, still standing: reuse it
    elif holder:
        return _refuse(branch, (f"{branch} is checked out at {holder}, which is not {key}'s "
                                f"copy; free it there first."))
    else:
        if not ensure_private_dir(WORKTREE_BASE):
            return _refuse(branch, (f"the copies directory {WORKTREE_BASE} is not safely "
                                    f"this user's, so no copy can be made there."))
        path = os.path.join(copies_dir(repo), child_key)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        added, out = git(["worktree", "add", path, branch], repo)
        if not added:
            return _refuse(branch, "could not check out "
                           f"{branch}: {out.splitlines()[-1] if out else 'git failed'}")
    descriptor = {"repo": repo, "branch": branch, "path": path, "base": ws.get("base") or "",
                  "subdir": ws.get("subdir") or "", "store": ws.get("store") or current_store_dir()}
    write_marker(marker_path(repo, os.path.basename(path)),
                 {**descriptor, "session": session, "pid": os.getpid()})
    # The older card says who took its copy over, so the panel and a later reader do
    # not take it for an axis left as it was.
    if base:
        with contextlib.suppress(OSError):
            write_json(os.path.join(base, key, "subagent.json"),
                       {**card, "continued_by": child_key}, ensure_ascii=False, indent=2)
    return descriptor, card, ""

"""Atomic snapshots of the file set under optimization, taken and restored as one.

A shadow git repository in the store (never the user's ``.git``), shared by every proxy
and every copy of the workspace that keeps this store, each git call with an index of its
own; a copy-per-snapshot fallback without git. A restore writes only the files whose
content differs. Paths are compared once resolved (a tree reached through a symbolic link
is one tree), and a failure raises ``SnapshotError`` with git's stderr or the ``OSError``.
"""

from __future__ import annotations

import hashlib
import difflib
import os
import shutil
import subprocess
import tempfile
import uuid

from ....shared.bench import proc_run  # noqa: E402  (kills the whole process group on timeout)

# Long enough for a large tree on a slow filesystem, short enough that a hung git can
# never become a hung optimisation run.
_GIT_TIMEOUT_S = 120

# How often a snapshot tries to move HEAD that another copy moved under it.
_HEAD_TRIES = 8
_NO_REF = "0" * 40  # update-ref's "must not exist yet"

_IDENTITY = (
    "-c", "user.name=MIMIR proxy ratchet",
    "-c", "user.email=ratchet@mimir.invalid",
    "-c", "commit.gpgsign=false",
    "-c", "gc.auto=0",
)


class SnapshotError(Exception):
    """A snapshot that could not be taken or restored; the message says why."""


def _why(r: subprocess.CompletedProcess, what: str) -> str:
    """What a failed git call said: its stderr's last lines, else its exit code."""
    said = (r.stderr or "").strip().splitlines()[-3:] if isinstance(r.stderr, str) else []
    return f"git {what} failed: " + ("; ".join(said) if said else f"exit {r.returncode}")


def git_available() -> bool:
    try:
        out = proc_run.run(["git", "--version"], timeout=10,
                           stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        return out.returncode == 0
    except Exception:
        return False


def _git(git_dir: str, work_tree: str, *args: str, index: str = "") -> subprocess.CompletedProcess:
    """git on the shadow repository, with *index* as its index, else one of its own that
    is gone once it returns."""
    argv = ["git", "--git-dir", git_dir, "--work-tree", work_tree, *_IDENTITY, *args]
    with tempfile.TemporaryDirectory(prefix="mimir-index-") as tmp:
        env = {**os.environ, "GIT_INDEX_FILE": index or os.path.join(tmp, "index")}
        return proc_run.run(argv, timeout=_GIT_TIMEOUT_S, cwd=work_tree, env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


def _resolved(path: str) -> str:
    """*path* with its directories resolved and its last component kept: a tracked file
    that is itself a link stays that link."""
    path = os.path.abspath(path)
    return os.path.join(os.path.realpath(os.path.dirname(path)), os.path.basename(path))


def _rel(work_tree: str, paths: list[str]) -> list[str]:
    """Tracked paths as work-tree-relative pathspecs, which is what git wants. A path
    outside the work tree raises: git would refuse it, and a copy would land outside the
    snapshot."""
    root = os.path.realpath(work_tree)
    out = []
    for p in paths:
        rp = os.path.relpath(_resolved(p), root)
        if rp == os.pardir or rp.startswith(os.pardir + os.sep) or os.path.isabs(rp):
            raise SnapshotError(f"{p} is outside the work tree {root}")
        out.append(rp)
    return out


# ── git-backed implementation ────────────────────────────────────────────────

def _git_snapshot(git_dir: str, work_tree: str, paths: list[str], message: str) -> str:
    rels = _rel(work_tree, paths)
    if not os.path.isdir(git_dir):
        r = proc_run.run(["git", "init", "--bare", "--quiet", git_dir], timeout=_GIT_TIMEOUT_S,
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        if r.returncode != 0:
            raise SnapshotError(_why(r, f"init {git_dir}"))
    # Only the paths that exist: a fresh index has no entry for a deleted one, which the
    # snapshot then lacks.
    rels = [r for r in rels if os.path.lexists(os.path.join(work_tree, r))]
    with tempfile.TemporaryDirectory(prefix="mimir-index-") as tmp:
        index = os.path.join(tmp, "index")
        if rels and (added := _git(git_dir, work_tree, "add", "-f", "--", *rels, index=index)).returncode != 0:
            raise SnapshotError(_why(added, "add"))
        tree = _git(git_dir, work_tree, "write-tree", index=index)
    if tree.returncode != 0:
        raise SnapshotError(_why(tree, "write-tree"))
    # Chained on HEAD, which keeps every snapshot reachable; compare-and-swap, so two copies
    # snapshotting at once each land, one after the other.
    for _ in range(_HEAD_TRIES):
        head = _git(git_dir, work_tree, "rev-parse", "-q", "--verify", "HEAD").stdout.strip()
        c = _git(git_dir, work_tree, "commit-tree", tree.stdout.strip(), *(["-p", head] if head else []), "-m", message)
        if c.returncode != 0:
            raise SnapshotError(_why(c, "commit-tree"))
        sid = c.stdout.strip()
        if _git(git_dir, work_tree, "update-ref", "HEAD", sid, head or _NO_REF).returncode == 0:
            return sid
    raise SnapshotError(f"git update-ref lost the race for HEAD {_HEAD_TRIES} times")


def _snapshot_blobs(git_dir: str, work_tree: str, snapshot_id: str,
                    rels: list[str]) -> dict[str, str] | None:
    """Each tracked path's blob sha *in the snapshot*, or None if git would not say.

    ``ls-tree`` reads the commit and nothing else, so no index is consulted and a
    stale one in the shadow repository cannot colour the answer.
    """
    r = _git(git_dir, work_tree, "ls-tree", "-r", "-z", snapshot_id, "--", *rels)
    if r.returncode != 0:
        return None
    out: dict[str, str] = {}
    for record in r.stdout.split("\0"):
        if not record:
            continue
        # "<mode> <type> <sha>\t<path>"
        meta, _, path = record.partition("\t")
        fields = meta.split()
        if len(fields) == 3 and path:
            out[path] = fields[2]
    return out


def _worktree_blobs(git_dir: str, work_tree: str,
                    rels: list[str]) -> dict[str, str] | None:
    """Each existing path's blob sha *on disk*, hashed from its bytes.

    ``hash-object`` is a pure function of the file's content — it touches neither the
    index nor the object store — so comparing these to the snapshot's is a content
    comparison and never a stat comparison.
    """
    present = [rel for rel in rels if os.path.isfile(os.path.join(work_tree, rel))]
    if not present:
        return {}
    r = _git(git_dir, work_tree, "hash-object", "--", *present)
    if r.returncode != 0:
        return None
    shas = r.stdout.split()
    if len(shas) != len(present):
        return None
    return dict(zip(present, shas))


def _git_restore(git_dir: str, work_tree: str, paths: list[str],
                 snapshot_id: str) -> list[str]:
    """Check out only the tracked paths whose content differs from the snapshot (or is missing).

    A failed probe falls back to checking out everything.
    """
    rels = _rel(work_tree, paths)
    snapshot = _snapshot_blobs(git_dir, work_tree, snapshot_id, rels)
    current = _worktree_blobs(git_dir, work_tree, rels) if snapshot is not None else None
    stale = (list(rels) if snapshot is None or current is None
             else [rel for rel, sha in snapshot.items() if current.get(rel) != sha])
    if not stale:
        return []
    if (out := _git(git_dir, work_tree, "checkout", snapshot_id, "--", *stale)).returncode != 0:
        raise SnapshotError(_why(out, f"checkout {snapshot_id}"))
    return stale


def _git_diff(git_dir: str, work_tree: str, a: str, b: str) -> str:
    r = _git(git_dir, work_tree, "diff", "--stat", a, b)
    return r.stdout if r.returncode == 0 else ""


# ── copy-backed fallback ─────────────────────────────────────────────────────

def _copy_root(git_dir: str) -> str:
    """Snapshots live beside the git dir so one `clean` removes both."""
    return os.path.join(os.path.dirname(git_dir), "tree_snapshots")


def _copy_snapshot(git_dir: str, work_tree: str, paths: list[str], message: str) -> str:
    snap_id = uuid.uuid4().hex[:12]
    dest_root = os.path.join(_copy_root(git_dir), snap_id)
    rels = _rel(work_tree, paths)
    try:
        for rel in rels:
            src = os.path.join(work_tree, rel)
            if not os.path.isfile(src):
                continue
            dst = os.path.join(dest_root, rel)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copy2(src, dst)
        os.makedirs(dest_root, exist_ok=True)
        with open(os.path.join(dest_root, ".message"), "w", encoding="utf-8") as fh:
            fh.write(message)
    except OSError as exc:
        shutil.rmtree(dest_root, ignore_errors=True)
        raise SnapshotError(f"copying into {dest_root} failed: {exc}") from exc
    return snap_id


def _same_bytes(p1: str, p2: str) -> bool:
    """Whether two files hold the same bytes. False if either cannot be read."""
    try:
        if os.path.getsize(p1) != os.path.getsize(p2):
            return False
        with open(p1, "rb") as f1, open(p2, "rb") as f2:
            while True:
                b1, b2 = f1.read(65536), f2.read(65536)
                if b1 != b2:
                    return False
                if not b1:
                    return True
    except OSError:
        return False


def _copy_restore(git_dir: str, work_tree: str, paths: list[str],
                  snapshot_id: str) -> list[str]:
    src_root = os.path.join(_copy_root(git_dir), snapshot_id)
    if not os.path.isdir(src_root):
        raise SnapshotError(f"snapshot {snapshot_id} is not in {_copy_root(git_dir)}")
    rels = _rel(work_tree, paths)
    # Two passes: stage every file beside its target first, then rename them all. A
    # restore that fails halfway would leave a tree that was never measured — the exact
    # thing this module exists to prevent.
    staged: list[tuple[str, str, str]] = []
    try:
        for rel in rels:
            src = os.path.join(src_root, rel)
            if not os.path.isfile(src):
                continue
            final = os.path.join(work_tree, rel)
            # Compared by reading both files, never by stat and never through
            # ``filecmp``: its module-level cache is keyed on (size, mtime), and an edit
            # landing in the same filesystem tick as a restore leaves that key unchanged
            # while the content differs — so a cached "identical" would skip a file that
            # genuinely needs restoring. Editing immediately after reset_to_best is the
            # normal loop, not a corner case.
            if _same_bytes(src, final):
                continue
            os.makedirs(os.path.dirname(final), exist_ok=True)
            tmp = final + ".mimir_restore_tmp"
            shutil.copy2(src, tmp)
            staged.append((tmp, final, rel))
        for tmp, final, _rel_name in staged:
            os.replace(tmp, final)
            # Stamped as new, so the build system recompiles it; only files whose content differed
            # reach this loop.
            os.utime(final, None)
    except OSError as exc:
        for tmp, _final, _rel_name in staged:
            try:
                os.remove(tmp)
            except OSError:
                pass
        raise SnapshotError(f"restoring from {src_root} failed: {exc}") from exc
    return [rel for _tmp, _final, rel in staged]


# ── public API ───────────────────────────────────────────────────────────────

def snapshot(git_dir: str, work_tree: str, paths: list[str], message: str) -> str:
    """Record the current state of *paths* as an opaque id; git first, else copies.
    Raises ``SnapshotError`` with each backend's cause when neither can."""
    if not paths:
        raise SnapshotError("no paths to snapshot")
    git_why = "git is not available"
    if git_available():
        try:
            return _git_snapshot(git_dir, work_tree, paths, message)
        except SnapshotError as exc:
            git_why = str(exc)
    try:
        return _copy_snapshot(git_dir, work_tree, paths, message)
    except SnapshotError as exc:
        raise SnapshotError(f"{git_why}; the copy fallback: {exc}") from exc


def restore(git_dir: str, work_tree: str, paths: list[str],
            snapshot_id: str) -> list[str]:
    """Put *paths* back to *snapshot_id*: the paths rewritten ([] when none differed).
    Raises ``SnapshotError`` with the cause when it cannot."""
    if not snapshot_id or not paths:
        raise SnapshotError("no snapshot or no paths to restore")
    # A copy-backed id is a short hex tag with a directory to match; anything else is a
    # git object. Checked by existence rather than by shape, so the two never disagree.
    if os.path.isdir(os.path.join(_copy_root(git_dir), snapshot_id)):
        return _copy_restore(git_dir, work_tree, paths, snapshot_id)
    return _git_restore(git_dir, work_tree, paths, snapshot_id)


def diff(git_dir: str, work_tree: str, a: str, b: str) -> str:
    """A stat diff between two snapshots; empty when unavailable (copy fallback)."""
    if not (a and b) or not git_available():
        return ""
    return _git_diff(git_dir, work_tree, a, b)


def patch(git_dir: str, work_tree: str, a: str, b: str) -> str:
    """The unified diff from snapshot *a* to snapshot *b*, on either backend; "" unread."""
    if not (a and b):
        return ""
    if git_available():
        r = _git(git_dir, work_tree, "diff", a, b)
        if r.returncode == 0:
            return r.stdout
    before, after = read_all(git_dir, work_tree, a), read_all(git_dir, work_tree, b)
    out: list[str] = []
    for rel in sorted(set(before) | set(after)):
        out.extend(difflib.unified_diff(
            (before.get(rel) or "").splitlines(keepends=True),
            (after.get(rel) or "").splitlines(keepends=True),
            fromfile=f"a/{rel}", tofile=f"b/{rel}"))
    return "".join(out)


def apply_patch(git_dir: str, work_tree: str, paths: list[str], a: str, b: str) -> tuple[list[str], str]:
    """Put the edit from snapshot *a* to snapshot *b* onto the files as they stand.

    ``(files changed, "")``, or ``([], why)`` when it cannot: no git, or a hunk that no longer
    fits. All or nothing, so a refusal leaves the files as they were.
    """
    if not (a and b) or not git_available():
        return [], "the snapshots are copies, not git commits: there is no patch to take"
    try:
        rels = _rel(work_tree, paths)
    except SnapshotError as exc:
        return [], str(exc)
    patch = _git(git_dir, work_tree, "diff", "--binary", a, b, "--", *rels)
    if patch.returncode != 0:
        return [], (patch.stderr or "git diff failed").strip()
    if not patch.stdout.strip():
        return [], "the run changed none of the tracked files"
    with tempfile.NamedTemporaryFile("w", suffix=".patch", delete=False) as fh:
        fh.write(patch.stdout)
    try:
        applied = _git(git_dir, work_tree, "apply", "--whitespace=nowarn", fh.name)
    finally:
        os.unlink(fh.name)
    if applied.returncode != 0:
        return [], (applied.stderr or "git apply failed").strip()
    files = _git(git_dir, work_tree, "diff", "--name-only", a, b, "--", *rels)
    return [line for line in files.stdout.splitlines() if line], ""


def _copy_dir(git_dir: str, snapshot_id: str) -> str | None:
    """The directory of a copy-backed snapshot, or None for a git one."""
    d = os.path.join(_copy_root(git_dir), snapshot_id) if snapshot_id else ""
    return d if d and os.path.isdir(d) else None


def listing(git_dir: str, work_tree: str, snapshot_id: str) -> list[str] | None:
    """The paths a snapshot holds, relative to the work tree; None when it cannot be read."""
    copy = _copy_dir(git_dir, snapshot_id)
    if copy:
        out = []
        for d, _dirs, names in os.walk(copy):
            out += [os.path.relpath(os.path.join(d, n), copy).replace(os.sep, "/")
                    for n in names if n != ".message"]
        return sorted(out)
    if not snapshot_id or not git_available():
        return None
    r = _git(git_dir, work_tree, "ls-tree", "-r", "--name-only", "-z", snapshot_id)
    return sorted(p for p in r.stdout.split("\0") if p) if r.returncode == 0 else None


def read(git_dir: str, work_tree: str, snapshot_id: str, rel: str) -> str | None:
    """One file's text as *snapshot_id* holds it; None when it does not hold it."""
    copy = _copy_dir(git_dir, snapshot_id)
    if copy:
        try:
            with open(os.path.join(copy, rel), encoding="utf-8", errors="replace") as fh:
                return fh.read()
        except OSError:
            return None
    if not snapshot_id or not git_available():
        return None
    r = _git(git_dir, work_tree, "show", f"{snapshot_id}:{rel}")
    return r.stdout if r.returncode == 0 else None


def read_all(git_dir: str, work_tree: str, snapshot_id: str) -> dict[str, str]:
    """Every file *snapshot_id* holds, by path, read in one git call (``cat-file --batch``)
    rather than one per file; {} when it cannot be read."""
    rels = listing(git_dir, work_tree, snapshot_id) or []
    if not rels or _copy_dir(git_dir, snapshot_id):
        return {rel: text for rel in rels if (text := read(git_dir, work_tree, snapshot_id, rel)) is not None}
    argv = ["git", "--git-dir", git_dir, "--work-tree", work_tree, "cat-file", "--batch"]
    r = proc_run.run(argv, timeout=_GIT_TIMEOUT_S, cwd=work_tree, stdout=subprocess.PIPE,
                     stderr=subprocess.PIPE, input="".join(f"{snapshot_id}:{rel}\n" for rel in rels).encode())
    if r.returncode != 0:
        return {}
    out: dict[str, str] = {}
    data, at = r.stdout, 0
    for rel in rels:
        end = data.index(b"\n", at)
        head = data[at:end]
        at = end + 1
        if not head.endswith(b"blob " + head.rsplit(b" ", 1)[-1]):    # "<name> missing"
            continue
        size = int(head.rsplit(b" ", 1)[-1])
        out[rel] = data[at:at + size].decode("utf-8", errors="replace")
        at += size + 1
    return out


def changed(git_dir: str, work_tree: str, a: str, b: str) -> list[str] | None:
    """The paths whose content differs between two snapshots, added and removed ones
    included; None when either cannot be read."""
    if not _copy_dir(git_dir, a) and not _copy_dir(git_dir, b) and a and b and git_available():
        r = _git(git_dir, work_tree, "diff", "--name-only", "-z", a, b)
        return sorted(p for p in r.stdout.split("\0") if p) if r.returncode == 0 else None
    la, lb = listing(git_dir, work_tree, a), listing(git_dir, work_tree, b)
    if la is None or lb is None:
        return None
    return sorted(rel for rel in set(la) | set(lb)
                  if read(git_dir, work_tree, a, rel) != read(git_dir, work_tree, b, rel))


def fingerprint(work_tree: str, paths: list[str]) -> str:
    """Content hash of the tracked paths, independent of the snapshot backend.

    Used to answer "is the tree still what this run measured?" without asking git — a
    question the ledger needs even when the snapshot backend is the fallback.
    """
    h = hashlib.sha256()
    root = os.path.realpath(work_tree)
    # Each path relative to the resolved tree, so two spellings of one file hash alike.
    rels = [os.path.relpath(_resolved(p), root) for p in paths]
    for rel in sorted(rels):
        h.update(rel.encode("utf-8"))
        try:
            with open(os.path.join(root, rel), "rb") as fh:
                h.update(fh.read())
        except OSError:
            h.update(b"<missing>")
    return h.hexdigest()[:16]

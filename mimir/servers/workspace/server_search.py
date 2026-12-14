"""MCP Search Server: reading, listing and searching text (read_file_lines, list_directory,
tree_summary, search_text). Writes are server_files'.
"""

import fnmatch
import os
import re
import shutil
import subprocess
import time
from datetime import datetime


from mcp.server.fastmcp import FastMCP
from ...shared.capabilities import tool_caps, CACHEABLE, INSPECT_DIR, READ, SEARCH, SEARCH_WITH_PATH
from ...shared.responses import err, ok
from .root_paths import require_absolute, resolve_path_in_root
from ...shared.paths.approved_roots import approved_roots
from ...shared.paths.trusted_read_roots import trusted_read_roots
from ...shared.paths.state import standing_roots

# Sandbox root — restrict all operations to this tree
SEARCH_ROOT = os.environ.get(
    "SEARCH_ROOT",
    os.path.abspath(
        os.path.join(os.path.dirname(__file__), "..", "..", "..")  # codes/
    ),
)


def _extra_read_roots() -> list[str]:
    """Trusted read roots outside the workspace, plus ``MIMIR_EXTRA_FILE_ROOTS``."""
    roots = trusted_read_roots()   # the state dir and the bench store (shared source of truth)
    extra = os.environ.get("MIMIR_EXTRA_FILE_ROOTS", "")
    roots.extend(p for p in extra.split(os.pathsep) if p.strip())
    # Out-of-workspace paths the user approved this session (read/write/run).
    roots.extend(approved_roots())
    # The scratchpad: server_files lets the agent write there without approval, so a
    # file it just wrote must be readable back, or the refusal reads as "can't edit".
    roots.extend(standing_roots())
    return roots

mcp = FastMCP(
    "SearchServer",
    debug=False,
    log_level="ERROR",
)

_MAX_FILE_SIZE = 2 * 1024 * 1024   # 2 MB — larger files are skipped
# Hard ceiling on one read, whatever range is asked for. Reading is targeted: a whole
# large file in the context is what stops the next read from fitting in the window.
_MAX_READ_LINES = 400
_TREE_CACHE: dict[str, dict] = {}
_TREE_CACHE_TTL = 60  # seconds
_SKIP_DIRS = {
    ".git", "__pycache__", ".pytest_cache", ".mypy_cache",
    ".ruff_cache", ".tox", ".eggs", "node_modules",
    ".venv", "venv", "env", ".env",
    "dist", "build", "site-packages",
    ".mcp_backups", ".continue",
}


# ── helpers ───────────────────────────────────────────────────────────────────

def _safe_root(path: str) -> str:
    """Resolve path inside SEARCH_ROOT or a trusted extra read root."""
    return resolve_path_in_root(path, SEARCH_ROOT, "search root",
                                extra_roots=_extra_read_roots())


def _tree_cache_key(path: str, max_depth: int, max_entries: int) -> str:
    # Normalize the path to avoid duplicate cache entries for equivalent paths
    # such as ".", "./", or an absolute path resolving to the same directory.
    try:
        normalized = _safe_root(path)
    except ValueError:
        normalized = path
    return f"{normalized}|{int(max_depth)}|{int(max_entries)}"


def _prune_tree_cache() -> None:
    """Best-effort removal of expired tree cache entries."""
    now = time.monotonic()
    expired = [
        key for key, value in _TREE_CACHE.items()
        if now - value.get("_mono", 0) >= _TREE_CACHE_TTL
    ]
    for key in expired:
        _TREE_CACHE.pop(key, None)
def _compute_tree_summary(root: str, max_depth: int, max_entries: int) -> tuple[str, int, bool]:
    lines = []
    truncated = False
    # Absolute, not a bare basename: rendered as a name, the root is
    # indistinguishable from a subdirectory, and a model asked to stay *out* of a
    # directory reads its own root as somewhere else. Same fix as
    # the client-side prompt builder.
    root_name = os.path.abspath(root.rstrip(os.sep)) or "."
    for dirpath, dirnames, filenames in os.walk(root):
        rel_to_root = os.path.relpath(dirpath, root)
        depth = 0 if rel_to_root == "." else rel_to_root.count(os.sep) + 1
        if depth > max_depth:
            dirnames[:] = []
            continue

        dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIRS)
        indent = "  " * depth
        label = root_name if rel_to_root == "." else os.path.basename(dirpath)
        lines.append(f"{indent}{label}/ ({len(dirnames)} dirs, {len(filenames)} files)")
        if len(lines) >= max_entries:
            truncated = True
            break

        for fn in sorted(filenames):
            fp = os.path.join(dirpath, fn)
            # os.walk lists a dangling symlink among the filenames, and sizing one
            # raises — which took the whole summary down rather than the one entry.
            # A venv whose base interpreter moved leaves a directory full of them, so
            # this is the ordinary case, not the exotic one. Reported without a size,
            # the way list_files already reports what it cannot size.
            try:
                size = f"[{round(os.path.getsize(fp) / 1024, 1)} KB]"
            except OSError:
                size = "[broken link]" if os.path.islink(fp) else "[unreadable]"
            lines.append(f"{indent}  {fn} {size}")
            if len(lines) >= max_entries:
                truncated = True
                break
            if truncated:
                break

    return "\n".join(lines), len(lines), truncated


def _number_lines(text: str, first_line: int) -> str:
    """*text* with every line prefixed by its number in the file (``N: ``)."""
    return "\n".join(
        f"{first_line + offset}: {line}"
        for offset, line in enumerate(text.splitlines())
    )


# ── tools ─────────────────────────────────────────────────────────────────────

@mcp.tool(**tool_caps(kind="read",
    caps=[CACHEABLE, READ],
    path_args=['path'],
    label="Reading file: {path}",
))
def read_file_lines(path: str, start_line: int = 1, end_line: int = 200) -> dict:
    """Read a range of lines from a file inside the sandbox.

    At most _MAX_READ_LINES lines are returned per call, whatever the range asks for:
    reading is targeted here, and a whole large file in the context is what stops the
    next read from fitting. A window that stops short says so (`truncated`) and names
    where to resume (`next_start_line`).

    Every returned line carries its own number as a ``N: `` prefix, so the line to edit
    can be named from this reply alone. The prefix is not part of the file: strip it
    before copying text into an anchor.

    Args:
        path:       ABSOLUTE path to the file (required; a relative path is rejected).
        start_line: First line to return (1-based).
        end_line:   Last line to return (inclusive). Default 200. Pass end_line=0
                    (or negative) to read from start_line to the end of the file,
                    up to the per-call cap.
    """
    try:
        abs_err = require_absolute(path, SEARCH_ROOT)
        if abs_err is not None:
            return abs_err
        fpath = _safe_root(path)
    except ValueError as e:
        return err(str(e))
    if not os.path.isfile(fpath):
        return err(f"'{path}' is not a file.")
    if os.path.getsize(fpath) > _MAX_FILE_SIZE:
        return err("File is too large to read.",
                   hint="Search it with bash_run (grep -rn / rg) or read a narrower range.")
    try:
        with open(fpath, "r", encoding="utf-8", errors="replace") as f:
            lines = f.readlines()
        # SS-1: clamp start_line so 0/negative values don't index from the end.
        # end_line <= 0 is a sentinel meaning "read to EOF".
        start_line = max(1, start_line)
        requested_end = len(lines) if end_line <= 0 else max(start_line, end_line)
        capped_end = min(requested_end, start_line + _MAX_READ_LINES - 1)
        selected = lines[start_line - 1: capped_end]
        actual_end_line = start_line + len(selected) - 1 if selected else start_line - 1
        payload = {
            "path": fpath,
            "start_line": start_line,
            "end_line": actual_end_line,
            "total_lines": len(lines),
            "content": _number_lines("".join(selected), start_line),
            "lines_returned": len(selected),
        }
        # Say so when the window stops short of the end. The default window makes
        # "read the file" mean "read its first 200 lines", and a caller that is not
        # told cannot tell the two apart — it just gets a header and reads again.
        if actual_end_line < len(lines):
            payload["truncated"] = True
            payload["next_start_line"] = actual_end_line + 1
        if capped_end < requested_end:
            payload["line_cap"] = _MAX_READ_LINES
        return ok(payload)
    except Exception as e:
        return err(str(e))


# The most entries one listing returns; past it the total is said.
LIST_DIRECTORY_MAX = 500


@mcp.tool(**tool_caps(kind="list", caps=[CACHEABLE, INSPECT_DIR], path_args=['path'],
                      label="Listing directory: {path}"))
def list_directory(path: str = ".") -> dict:
    """List the contents of a directory inside the sandbox.

    Args:
        path: Directory path relative to sandbox root.
    """
    try:
        full = _safe_root(path)
    except ValueError as e:
        return err(str(e))
    if not os.path.isdir(full):
        return err(f"'{path}' is not a directory.")
    names = sorted(os.listdir(full))
    entries = []
    for name in names[:LIST_DIRECTORY_MAX]:
        fp = os.path.join(full, name)
        entries.append({
            "name": name,
            "path": fp,
            "type": "dir" if os.path.isdir(fp) else "file",
            "size_kb": round(os.path.getsize(fp) / 1024, 1) if os.path.isfile(fp) else None,
        })
    payload: dict = {"entries": entries, "count": len(names), "path": full}
    if len(names) > LIST_DIRECTORY_MAX:
        # A directory of a hundred thousand outputs would fill the whole context.
        payload["truncated"] = True
        payload["note"] = (f"First {LIST_DIRECTORY_MAX} of {len(names)} entries, by name. "
                           "Narrow with search_files or a glob.")
    return ok(payload)


@mcp.tool(**tool_caps(kind="list", caps=[CACHEABLE, INSPECT_DIR], path_args=['path'],
                      label="Summarizing tree: {path}"))
def tree_summary(path: str = ".", max_depth: int = 2, max_entries: int = 120, use_cache: bool = True) -> dict:
    """Return a compact tree summary of a directory.

    Useful before creating a new file to understand the existing structure.

    Args:
        path: Directory path relative to sandbox root.
        max_depth: Maximum recursion depth from the requested path.
        max_entries: Maximum number of tree lines to return.
        use_cache: When true, return a cached summary if available; pass
            ``use_cache=False`` to force a fresh scan (e.g. after the structure changed).
    """
    try:
        root = _safe_root(path)
    except ValueError as e:
        return err(str(e))
    if not os.path.isdir(root):
        return err(f"'{path}' is not a directory.")

    _prune_tree_cache()
    key = _tree_cache_key(path, max_depth, max_entries)
    if use_cache and key in _TREE_CACHE:
        cached = _TREE_CACHE[key]
        if time.monotonic() - cached.get("_mono", 0) < _TREE_CACHE_TTL:
            return ok({
                "path": root,
                "tree": cached["tree"],
                "lines": cached["lines"],
                "truncated": cached["truncated"],
                "cached": True,
                "scanned_at": cached["scanned_at"],
            })
        else:
            del _TREE_CACHE[key]

    tree, lines_count, truncated = _compute_tree_summary(root, max_depth=max_depth, max_entries=max_entries)
    scanned_at = datetime.utcnow().isoformat() + "Z"
    _TREE_CACHE[key] = {
        "tree": tree,
        "lines": lines_count,
        "truncated": truncated,
        "scanned_at": scanned_at,
        "_mono": time.monotonic(),
    }

    return ok({
        "path": root,
        "tree": tree,
        "lines": lines_count,
        "truncated": truncated,
        "cached": False,
        "scanned_at": scanned_at,
    })



# ── searching text ────────────────────────────────────────────────────────────

# The most matching lines one search returns, and how long it may take: a recursive grep
# over a large tree on a parallel filesystem ran past the shell's minute and returned
# nothing at all.
SEARCH_MAX_MATCHES = 200
SEARCH_TIME_BUDGET_S = 45.0
# What a walk without ripgrep or git skips: build trees, environments, caches.
_SKIP_DIRS = frozenset({".git", ".hg", ".svn", "node_modules", "__pycache__", ".venv", "venv",
                        ".mypy_cache", ".pytest_cache", "build", "dist", ".tox", ".cache"})


def _rg_argv(pattern: str, root: str, glob: str, ignore_case: bool, fixed: bool) -> list[str] | None:
    rg = shutil.which("rg")
    if not rg:
        return None
    argv = [rg, "--line-number", "--no-heading", "--color", "never", "--max-columns", "300",
            "--max-filesize", "2M"]
    argv += ["-i"] if ignore_case else []
    argv += ["-F"] if fixed else []
    argv += ["-g", glob] if glob else []
    return argv + ["-e", pattern, "--", root]


def _git_grep_argv(pattern: str, root: str, glob: str, ignore_case: bool, fixed: bool) -> list[str] | None:
    if not shutil.which("git"):
        return None
    inside = subprocess.run(["git", "-C", root, "rev-parse", "--is-inside-work-tree"],
                            capture_output=True, text=True, timeout=15)
    if inside.returncode != 0 or inside.stdout.strip() != "true":
        return None
    argv = ["git", "-C", root, "grep", "-n", "-I", "--no-color", "--full-name"]
    argv += ["-i"] if ignore_case else []
    argv += ["-F"] if fixed else ["-E"]
    argv += ["-e", pattern, "--"]
    return argv + ([glob] if glob else ["."])


def _run_search(argv: list[str], root: str, git: bool) -> tuple[list[str], bool, str]:
    """Matching lines as ``path:line: text`` (absolute paths), whether the budget cut them,
    and an error when the engine failed."""
    try:
        res = subprocess.run(argv, capture_output=True, text=True, errors="replace",
                             timeout=SEARCH_TIME_BUDGET_S)
    except subprocess.TimeoutExpired as exc:
        out = exc.stdout.decode(errors="replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
        return _shape(out.splitlines(), root, git), True, ""
    if res.returncode not in (0, 1):
        return [], False, (res.stderr or "").strip()[:400] or f"exit {res.returncode}"
    return _shape(res.stdout.splitlines(), root, git), False, ""


def _shape(lines: list[str], root: str, git: bool) -> list[str]:
    out = []
    top = ""
    if git:
        found = subprocess.run(["git", "-C", root, "rev-parse", "--show-toplevel"],
                               capture_output=True, text=True, timeout=15)
        top = found.stdout.strip()
    for line in lines:
        path, sep, rest = line.partition(":")
        if not sep:
            continue
        if top:
            path = os.path.join(top, path)
        number, sep, text = rest.partition(":")
        if not sep or not number.isdigit():
            continue
        out.append(f"{path}:{number}: {text[:300]}")
    return out


def _walk_search(regex: re.Pattern, root: str, glob: str) -> tuple[list[str], bool]:
    """The search without ripgrep or git: skips build trees, binaries and files over the cap."""
    deadline = time.monotonic() + SEARCH_TIME_BUDGET_S
    out: list[str] = []
    for d, dirs, files in os.walk(root):
        dirs[:] = sorted(x for x in dirs if x not in _SKIP_DIRS and not x.startswith("."))
        for name in sorted(files):
            if time.monotonic() > deadline:
                return out, True
            if glob and not fnmatch.fnmatch(name, glob):
                continue
            path = os.path.join(d, name)
            try:
                if os.path.getsize(path) > _MAX_FILE_SIZE:
                    continue
                with open(path, "rb") as fh:
                    data = fh.read()
            except OSError:
                continue
            if b"\0" in data[:4096]:
                continue
            for k, line in enumerate(data.decode("utf-8", errors="replace").splitlines(), 1):
                if regex.search(line):
                    out.append(f"{path}:{k}: {line[:300]}")
                    if len(out) > SEARCH_MAX_MATCHES:
                        return out, False
    return out, False


@mcp.tool(**tool_caps(kind="search", caps=[CACHEABLE, SEARCH, SEARCH_WITH_PATH], path_args=['path'],
                      label="Searching text: {pattern}"))
def search_text(pattern: str, path: str = ".", glob: str = "", ignore_case: bool = False,
                fixed: bool = False) -> dict:
    """Find the lines matching *pattern* under *path*, as ``path:line: text``.

    Fast on a large tree: ripgrep when this machine has it, else ``git grep`` over the
    tracked files of a repository, else a walk that skips build trees, binaries and files
    over 2 MB. Bounded in time and in matches, and says so when either cut the answer —
    narrow *path* or *glob* then. Read the lines around a match with read_file_lines.

    Args:
        pattern: A regular expression (extended), or plain text with fixed=True.
        path: The directory or file to search; the workspace by default.
        glob: Only files whose name matches, e.g. "*.cu" or "*.f90".
        ignore_case: Match case-insensitively.
        fixed: Take *pattern* as plain text, not a regular expression.
    """
    if not pattern:
        return err("pattern is required.")
    try:
        root = _safe_root(path)
    except ValueError as e:
        return err(str(e))
    if not os.path.exists(root):
        return err(f"'{path}' does not exist.")
    started = time.monotonic()
    engine, cut, failure = "", False, ""
    matches: list[str] = []
    argv = _rg_argv(pattern, root, glob, ignore_case, fixed)
    if argv:
        engine = "ripgrep"
        matches, cut, failure = _run_search(argv, root, git=False)
    if not engine or failure:
        argv = _git_grep_argv(pattern, root, glob, ignore_case, fixed) if os.path.isdir(root) else None
        if argv:
            engine, failure = "git grep", ""
            matches, cut, failure = _run_search(argv, root, git=True)
    if not engine or failure:
        try:
            regex = re.compile(re.escape(pattern) if fixed else pattern, re.I if ignore_case else 0)
        except re.error as exc:
            return err(f"pattern is not a valid regular expression: {exc}",
                       hint="Pass fixed=True to search it as plain text.")
        engine, failure = "walk", ""
        if os.path.isfile(root):
            matches, cut = _walk_search(regex, os.path.dirname(root), os.path.basename(root))
        else:
            matches, cut = _walk_search(regex, root, glob)
    if failure:
        return err(f"{engine} failed: {failure}")
    payload: dict = {"matches": matches[:SEARCH_MAX_MATCHES], "count": min(len(matches), SEARCH_MAX_MATCHES),
                     "engine": engine, "path": root, "elapsed_s": round(time.monotonic() - started, 2)}
    if len(matches) > SEARCH_MAX_MATCHES:
        payload["truncated"] = True
        payload["note"] = f"First {SEARCH_MAX_MATCHES} matches: narrow path or glob for the rest."
    if cut:
        payload["truncated"] = True
        payload["note"] = (f"Stopped after {SEARCH_TIME_BUDGET_S:.0f}s: these are the matches found by then. "
                           "Narrow path or glob.")
    return ok(payload)


if __name__ == "__main__":
    mcp.run()

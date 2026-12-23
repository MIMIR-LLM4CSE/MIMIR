"""A runnable copy of one version of the code as it was built, so that two versions run by
turns while the project's files stay where they are. The tracked files, the programs and
every small file are copied; a large file, an environment or an object file is a link to the
project's. Such a copy is refused when what it runs would lead back to the project."""

from __future__ import annotations

import os
import re
import shutil
import subprocess

from ..atomic import read_json, write_json
from . import runner, snapshots
from .config import BenchConfig
from .errors import BenchError
from .workspace import SKIPPED_DIRS, Workspace

# A file up to this size is copied whatever it is; past it, only code and programs are.
_SMALL = 4 * 1024**2
_FILES_AT_MOST = 20_000
_BYTES_AT_MOST = 2 * 1024**3
_SCRIPT_BYTES = 512 * 1024
# What a build leaves for its next run and no program reads.
_OF_THE_BUILD = (".o", ".obj", ".a", ".lo", ".la", ".d", ".mod", ".smod", ".gch", ".pch", ".gcno", ".gcda")
# What marks an installed environment's directory.
_ENVIRONMENT = ("pyvenv.cfg", "conda-meta")
_PYTHON = re.compile(r"python[0-9.]*")
_SYS_PATH = "import sys; print(*(p for p in sys.path if p), sep='\\n')"


class _Refused(Exception):
    """Why no copy can be made."""


def keep(ws: Workspace, cfg: BenchConfig, files: dict, to: str, began: float) -> str:
    """Copy the workspace, holding the version *files* built, to *to*: "" once it runs there, else
    why it cannot. What was written after *began*, the run's start, is the run's own."""
    shutil.rmtree(to, ignore_errors=True)
    try:
        if moved := snapshots.differing(ws, files):
            raise _Refused(f"{', '.join(moved[:3])} changed since it was built")
        copy = _Copy(ws, files, to, began)
        copy.lay("")
        _stays_in(ws, cfg, to, copy.programs)
    except (_Refused, BenchError, OSError, subprocess.SubprocessError) as exc:
        shutil.rmtree(to, ignore_errors=True)
        write_json(f"{to}.json", {"why_not": str(exc)})
        return str(exc)
    write_json(f"{to}.json", {"linked": copy.linked})
    return ""


def unusable(ws: Workspace, to: str) -> str:
    """Why the copy at *to* does not run its version any more, "" when it does: it was refused, is
    gone, or a file of the project it links to was written since."""
    note = read_json(f"{to}.json", {}) or {}
    if note.get("why_not") or not os.path.isdir(to):
        return note.get("why_not") or "no copy of it was kept"
    for rel, stat in note.get("linked", {}).items():
        if _dated(ws.path(rel)) != stat:
            return f"{rel}, which its copy shares with the project, changed since"
    return ""


def _dated(path: str) -> list[int]:
    try:
        st = os.stat(path)
    except OSError:
        return []
    return [st.st_size, st.st_mtime_ns]


def _is_program(path: str) -> bool:
    try:
        with open(path, "rb") as fh:
            return fh.read(4) == b"\x7fELF"
    except OSError:
        return False


class _Copy:
    """One copy under way: the ``programs`` it holds, and the large files it shares
    (``linked``) as they are dated."""

    def __init__(self, ws: Workspace, files: dict, to: str, began: float) -> None:
        self.ws, self.to, self.began = ws, to, began
        self.tracked = {rel for rel, sha in files.items() if sha}
        self.programs: list[str] = []
        self.linked: dict[str, list[int]] = {}
        self.count = self.bytes = 0

    def lay(self, rel: str) -> None:
        """Lay the directory *rel* of the workspace out in the copy."""
        os.makedirs(os.path.join(self.to, rel))
        with os.scandir(os.path.join(self.ws.root, rel)) as entries:
            for e in entries:
                at = f"{rel}/{e.name}" if rel else e.name
                dst = os.path.join(self.to, at)
                self.count += 1
                if self.count > _FILES_AT_MOST or self.bytes > _BYTES_AT_MOST:
                    raise _Refused(f"the project holds too much to copy (over {_FILES_AT_MOST} files, or "
                                   f"{_BYTES_AT_MOST // 1024**3} GB of programs and small files)")
                if e.is_symlink():
                    os.symlink(self._led_to(at, os.readlink(e.path)), dst)
                elif e.is_dir():
                    self._directory(e, at, dst)
                elif e.is_file():
                    self._file(e, at, dst)

    def _led_to(self, rel: str, target: str) -> str:
        """Where the link *rel* leads from the copy: to the copy's file when it was the project's."""
        full = os.path.normpath(os.path.join(self.ws.root, os.path.dirname(rel), target))
        inside = os.path.relpath(full, self.ws.root)
        if inside == os.pardir or inside.startswith(os.pardir + os.sep):
            return full
        return target if not os.path.isabs(target) else os.path.join(self.to, inside)

    def _directory(self, e: os.DirEntry, rel: str, dst: str) -> None:
        environment = any(os.path.exists(os.path.join(e.path, mark)) for mark in _ENVIRONMENT)
        # Its bytecode is a version's own: shared, each turn would compile it again.
        if environment or e.name in SKIPPED_DIRS - {"__pycache__"}:
            os.symlink(e.path, dst)
        else:
            self.lay(rel)

    def _file(self, e: os.DirEntry, rel: str, dst: str) -> None:
        st = e.stat()
        if rel not in self.tracked and e.name.endswith(_OF_THE_BUILD):
            os.symlink(e.path, dst)
            return
        program = (os.access(e.path, os.X_OK) or ".so" in e.name or st.st_size > _SMALL) and _is_program(e.path)
        if program or rel in self.tracked or st.st_size <= _SMALL:
            shutil.copy2(e.path, dst)
            self.bytes += st.st_size
            self.programs += [dst] if program else []
            return
        os.symlink(e.path, dst)
        if st.st_mtime <= self.began:
            self.linked[rel] = [st.st_size, st.st_mtime_ns]


# ── a copy to build again ────────────────────────────────────────────────────

# The files a build reads its paths in.
_BUILD_FILE = re.compile(r"(GNU)?[Mm]akefile.*|.*\.(mk|mak|cmake|ninja)|CMakeLists\.txt|config\.status|configure")


def to_build(ws: Workspace, cfg: BenchConfig, files: dict, version: str, to: str) -> str:
    """Lay at *to* the version whose runnable copy is at *version*, without what its build left, so
    that building there compiles it again and writes nothing in the project: "" once done, else
    why not."""
    shutil.rmtree(to, ignore_errors=True)
    try:
        if cfg.build is None:
            raise _Refused("nothing builds the code")
        if os.path.isabs(cfg.build.cwd):
            raise _Refused("build.cwd is an absolute path")
        _lay_sources(version, to, version, to)
        for rel in (r for r, sha in files.items() if sha):
            os.utime(os.path.join(to, rel))
        there = Workspace(to, ws.files)
        argv = runner.render(cfg.build.cmd, runner.build_values(there))
        for text in [*argv, *cfg.build.env.values(), *map(runner.read_text, scripts(ws, argv))]:
            if named := _back(ws, to, text):
                raise _Refused(f"its build names {named} by its absolute path")
        for d, _dirs, names in os.walk(to):
            for path in (os.path.join(d, n) for n in names if _BUILD_FILE.fullmatch(n)):
                if named := _back(ws, to, runner.read_text(path)):
                    raise _Refused(f"{os.path.relpath(path, to)} names {named} by its absolute path")
    except (_Refused, BenchError, OSError) as exc:
        shutil.rmtree(to, ignore_errors=True)
        return str(exc)
    return ""


def _lay_sources(top: str, dst: str, version: str, to: str) -> None:
    """Copy *top*, a directory of *version*, to *dst*, in *to*: no object file, no CMake build
    tree, and an archive as a file of its own, which a build may write to."""
    os.makedirs(dst)
    with os.scandir(top) as entries:
        for e in entries:
            at = os.path.join(dst, e.name)
            if e.is_dir(follow_symlinks=False):
                if not os.path.isfile(os.path.join(e.path, "CMakeCache.txt")):
                    _lay_sources(e.path, at, version, to)
            elif not e.is_symlink() or e.name.endswith(".a"):
                shutil.copy2(e.path, at)
            elif not e.name.endswith(_OF_THE_BUILD):
                led = os.readlink(e.path)
                os.symlink(to + led[len(version):] if led.startswith(version + os.sep) else led, at)


# ── what would lead back to the project ──────────────────────────────────────

def _stays_in(ws: Workspace, cfg: BenchConfig, to: str, programs: list[str]) -> None:
    """Refuse the copy at *to* when its command, a script it starts, a program's libraries or its
    Python's modules are the project's own by their absolute path, or when a program it runs
    is built outside the project, where every version is the last one built."""
    there = Workspace(to, ws.files)
    commands = [runner.render(cfg.run.cmd, runner.case_values(there, case, "")) for case in runner.cases_of(cfg)]
    for argv in commands:
        for arg in argv:
            if _back(ws, to, arg):
                raise _Refused(f"run.cmd names {arg} by its absolute path: write {{workspace}}, or a path relative to it")
    words = [a for argv in commands for a in argv]
    if shared := _built_elsewhere(ws, words):
        raise _Refused(f"{shared} is built outside the project, where one version replaces the other: build it "
                       "in the project")
    for path in scripts(ws, words):
        if named := _back(ws, to, runner.read_text(path)):
            raise _Refused(f"{os.path.basename(path)} names {named} by its absolute path: the run starts at the "
                           "project's root, write paths relative to it")
    if any(".so" in os.path.basename(p) for p in programs):
        _own_libraries(ws, to, programs)
    if any(rel.endswith(".py") for rel in ws.expand(list(cfg.code_paths))):
        _own_modules(ws, to, commands[0])


def _back(ws: Workspace, to: str, text: str) -> str:
    """The first absolute path in *text* to a file of the project the copy holds as its own."""
    own = os.path.realpath(to) + os.sep
    for found in re.finditer(re.escape(ws.root) + r"(?![\w.-])((?:/[\w.+-]+)*)", text):
        if (os.path.realpath(to + found.group(1)) + os.sep).startswith(own) and os.path.lexists(to + found.group(1)):
            return found.group(0)
    return ""


def scripts(ws: Workspace, words: list[str]) -> list[str]:
    """The scripts among *words*, and those they name in turn, in the workspace or the bench's files."""
    roots = tuple(os.path.realpath(r) + os.sep for r in (ws.root, ws.files) if r)
    seen: dict[str, bool] = {}
    todo = [os.path.join(ws.root, w) for w in words]
    while todo:
        path = os.path.realpath(todo.pop())
        if path in seen or not path.startswith(roots) or not os.path.isfile(path):
            continue
        seen[path] = os.path.getsize(path) <= _SCRIPT_BYTES and not _is_program(path)
        if seen[path]:
            named = {w for w in re.findall(r"[\w./+-]+", runner.read_text(path)) if "/" in w or "." in w}
            todo += [os.path.join(at, w) for w in named for at in (ws.root, os.path.dirname(path))]
    return [path for path, is_script in seen.items() if is_script]


# Where a program that is no build of the bench's is installed.
_INSTALLED = ("/usr/", "/bin/", "/sbin/", "/lib/", "/lib64/", "/opt/")


def _built_elsewhere(ws: Workspace, words: list[str]) -> str:
    """The first program *words*, or a script they name, run by its path out of the project and
    that this user can write, "" for none; an environment's own programs are not."""
    texts = [runner.read_text(p) for p in scripts(ws, words)]
    named = [w for w in words if "/" in w] + [w for text in texts for w in re.findall(r"/[\w./+-]+", text)]
    for word in named:
        path = os.path.realpath(os.path.join(ws.root, word.replace("{bench.dir}", ws.files)))
        home = os.path.dirname(os.path.dirname(path))
        if (os.path.isfile(path) and os.access(path, os.W_OK) and os.access(path, os.X_OK) and _is_program(path)
                and not path.startswith((os.path.realpath(ws.root) + os.sep, *_INSTALLED))
                and not _PYTHON.fullmatch(os.path.basename(path))
                and not any(os.path.exists(os.path.join(home, mark)) for mark in _ENVIRONMENT)):
            return path
    return ""


def _own_libraries(ws: Workspace, to: str, programs: list[str]) -> None:
    if not shutil.which("readelf"):
        raise _Refused("nothing here (readelf) tells where its programs look for the project's libraries")
    for path in programs:
        said = subprocess.run(["readelf", "-d", path], capture_output=True, text=True, timeout=60).stdout
        if any("PATH" in row and _back(ws, to, row) for row in said.splitlines()):
            raise _Refused(f"{os.path.relpath(path, to)} looks for its libraries by the project's absolute path: link it "
                           "with an rpath from $ORIGIN (CMake: CMAKE_BUILD_RPATH_USE_ORIGIN=ON)")


def _own_modules(ws: Workspace, to: str, argv: list[str]) -> None:
    """Refuse an interpreter that finds the project's modules wherever it starts (an editable
    install, PYTHONPATH)."""
    at = next((i for i, a in enumerate(argv) if _PYTHON.fullmatch(os.path.basename(a))), None)
    if at is None:
        return
    before = argv[:at] if os.path.basename(argv[0]) == "env" else []
    said = subprocess.run([*before, argv[at], "-c", _SYS_PATH], cwd=to, capture_output=True, text=True, timeout=60).stdout
    if named := next((p for p in said.splitlines() if _back(ws, to, p)), ""):
        raise _Refused(f"its Python imports from {named} wherever it starts (an editable install, PYTHONPATH): run it "
                       "from the project's root, its modules found from there")

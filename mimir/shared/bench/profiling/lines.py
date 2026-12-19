"""Line tables for a build that asks none, so that a profile names lines and not only
functions: the compilers found on PATH are put behind ``node/compiler.sh``, which adds the
flag that gives them and changes no generated code, and the sources a binary has no lines
for are compiled again. A build that names its compilers by their full path is left as it is.
"""
from __future__ import annotations

import os
import shlex
import shutil
import struct
from dataclasses import replace

from .. import runner
from ..config import BenchConfig
from ..workspace import SKIPPED_DIRS, Workspace

_SCRIPT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "node", "compiler.sh")
_NAMES = ("cc", "gcc", "clang", "c++", "g++", "clang++", "CC", "gfortran", "flang", "flang-new", "f77", "f90", "f95",
          "ftn", "mpicc", "mpicxx", "mpic++", "mpiCC", "mpifort", "mpif77", "mpif90")
_COMPILED = (".c", ".cc", ".cpp", ".cxx", ".c++", ".f", ".for", ".f77", ".f90", ".f95", ".f03", ".f08")
VAR = "MIMIR_LINE_TABLES"
_LINE_SECTIONS = (".debug_line", ".debug_line_str")


def _compilers(lab_dir: str) -> str:
    """*lab_dir*/compilers, the compilers compiler.sh stands for; they stay there, since a
    build may remember the path of its compiler."""
    where = os.path.join(lab_dir, "compilers")
    os.makedirs(where, exist_ok=True)
    shutil.copy(_SCRIPT, os.path.join(where, "compiler.sh"))
    for name in _NAMES:
        if not os.path.lexists(path := os.path.join(where, name)):
            os.symlink("compiler.sh", path)
    return where


def node_env(lab_dir: str) -> dict[str, str]:
    """The environment of a build on a node that gives line tables, each value as shell words
    (its PATH extends the node's own)."""
    where = _compilers(lab_dir)
    return {"PATH": f'{shlex.quote(where)}:"$PATH"', VAR: shlex.quote(os.path.join(where, "ran"))}


def _with_lines(cfg: BenchConfig, lab_dir: str) -> BenchConfig:
    """*cfg* whose build here gives line tables."""
    assert cfg.build is not None
    where = _compilers(lab_dir)
    path = cfg.build.env.get("PATH") or os.environ.get("PATH", "")
    return replace(cfg, build=replace(cfg.build, env={**cfg.build.env, "PATH": f"{where}{os.pathsep}{path}",
                                                      VAR: os.path.join(where, "ran")}))


def _sections(path: str, wanted: tuple[str, ...]) -> bytes:
    """The bytes of the sections *wanted* of the ELF file *path*; b"" for any other file."""
    with open(path, "rb") as fh:
        head = fh.read(64)
        if head[:4] != b"\x7fELF":
            return b""
        wide, order = head[4] == 2, "<" if head[5] == 1 else ">"
        offset, = struct.unpack_from(order + ("Q" if wide else "I"), head, 0x28 if wide else 0x20)
        size, count, names_at = struct.unpack_from(order + "HHH", head, 0x3A if wide else 0x2E)
        fh.seek(offset)
        table = fh.read(size * count)
        shape = order + ("IIQQQQ" if wide else "IIIIII")      # name, type, flags, address, offset, size
        rows = [struct.unpack_from(shape, table, i * size) for i in range(count)]
        if names_at >= len(rows):
            return b""

        def content(row: tuple) -> bytes:
            fh.seek(row[4])
            return fh.read(row[5])
        names = content(rows[names_at])
        return b"\0".join(content(r) for r in rows
                          if names[r[0]:names.find(b"\0", r[0])].decode("ascii", "replace") in wanted)


def _binaries(ws: Workspace, argv: list[str]) -> list[str]:
    """What *argv* runs that a build of the workspace makes: the programs it names, else the
    shared libraries a Python command may load."""
    named = [p for p in (os.path.join(ws.root, a) for a in argv) if os.path.isfile(p) and _is_elf(p)]
    if named:
        return named
    found = []
    for d, dirs, names in os.walk(ws.root):
        dirs[:] = [x for x in dirs if x not in SKIPPED_DIRS]
        found += [p for n in names if n.endswith(".so") and _is_elf(p := os.path.join(d, n))]
    return found


def _is_elf(path: str) -> bool:
    try:
        with open(path, "rb") as fh:
            return fh.read(4) == b"\x7fELF"
    except OSError:
        return False


def lacking(ws: Workspace, argv: list[str], code: list[str]) -> list[str]:
    """The compiled sources among *code* (relative) that no line table of what *argv* runs names."""
    sources = [f for f in code if f.lower().endswith(_COMPILED)]
    binaries = _binaries(ws, argv) if sources else []
    if not binaries:
        return []
    try:
        known = b"\0".join(_sections(p, _LINE_SECTIONS) for p in binaries)
    except (OSError, struct.error):
        return []
    return [f for f in sources if os.path.basename(f).encode() not in known]


def outdate(ws: Workspace, cfg: BenchConfig, lab_dir: str, argv: list[str], code: list[str]) -> bool:
    """Date now the sources that have no line table, so that the next build compiles them
    again: whether there were any, and no build showed that it names its compilers itself."""
    if cfg.build is None or runner.read_text(os.path.join(lab_dir, "compilers", "unreached")) == cfg.build.cmd:
        return False
    found = lacking(ws, argv, code)
    if found and os.path.exists(ran := os.path.join(lab_dir, "compilers", "ran")):
        os.remove(ran)
    for rel in found:
        os.utime(ws.path(rel))
    return bool(found)


def learn(cfg: BenchConfig, lab_dir: str) -> None:
    """Remember a build that compiled what was outdated without the compilers it was given."""
    where = os.path.join(lab_dir, "compilers")
    if cfg.build is not None and not os.path.exists(os.path.join(where, "ran")):
        with open(os.path.join(where, "unreached"), "w", encoding="utf-8") as fh:
            fh.write(cfg.build.cmd)


def build(ws: Workspace, cfg: BenchConfig, out_dir: str, lab_dir: str, argv: list[str], code: list[str]) -> dict:
    """The build of a profile here, its record as ``runner.build``'s: with line tables, the
    sources that lack them compiled again, once."""
    if cfg.build is None:
        return runner.build(ws, cfg, out_dir)
    lined = _with_lines(cfg, lab_dir)
    built = runner.build(ws, lined, out_dir)
    if built["status"] != "ok" or not outdate(ws, cfg, lab_dir, argv, code):
        return built
    built = runner.build(ws, lined, out_dir)
    learn(cfg, lab_dir)
    return built

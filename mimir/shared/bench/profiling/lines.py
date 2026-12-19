"""Line tables for a build that asks none, so that a profile names lines and not only
functions: the compilers found on PATH are put behind ``node/compiler.sh``, which adds the
flag that gives them and changes no generated code, and the sources a binary has no lines
for are compiled again. A build that names its compilers by their full path is left as it is.
"""
from __future__ import annotations

import os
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


def with_lines(cfg: BenchConfig, lab_dir: str) -> BenchConfig:
    """*cfg* whose build runs the compilers of *lab_dir*/compilers, the ones compiler.sh
    stands for; they stay there, since a build may remember the path of its compiler."""
    if cfg.build is None:
        return cfg
    where = os.path.join(lab_dir, "compilers")
    os.makedirs(where, exist_ok=True)
    script = os.path.join(where, "compiler.sh")
    shutil.copy(_SCRIPT, script)
    for name in _NAMES:
        if not os.path.lexists(path := os.path.join(where, name)):
            os.symlink("compiler.sh", path)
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


def build(ws: Workspace, cfg: BenchConfig, out_dir: str, lab_dir: str, argv: list[str], code: list[str]) -> dict:
    """The build of a profile, its record as ``runner.build``'s: with line tables, the sources
    that lack them dated now and compiled again, once, unless an earlier one showed that the
    build does not take its compilers from PATH."""
    if cfg.build is None:
        return runner.build(ws, cfg, out_dir)
    lined = with_lines(cfg, lab_dir)
    built = runner.build(ws, lined, out_dir)
    unreached = os.path.join(lab_dir, "compilers", "unreached")
    if built["status"] != "ok" or (found := lacking(ws, argv, code)) == [] or \
            runner.read_text(unreached) == cfg.build.cmd:
        return built
    assert lined.build is not None
    ran = lined.build.env[VAR]
    if os.path.exists(ran):
        os.remove(ran)
    for rel in found:
        os.utime(ws.path(rel))
    built = runner.build(ws, lined, out_dir)
    if not os.path.exists(ran):
        with open(unreached, "w", encoding="utf-8") as fh:
            fh.write(cfg.build.cmd)
    return built

"""The CPU side of a profile: py-spy (``--native --subprocesses``) or cProfile for Python,
perf for compiled code and Python calling it (Python's frames named from 3.12), at a rate
that bounds a long run's samples, else
callgrind; each sample given to the deepest workspace frame of its stack; perf's hardware
counters on request. A py-spy profile that saw under half the run, or left it on the
harness, is taken again by perf, and the one with more seconds in the code is kept. perf
and callgrind record a marked region alone.
"""
from __future__ import annotations

import os
import pstats
import re
import select
import shlex
import shutil
import subprocess
from collections import Counter
from typing import Callable

from . import callgrind
from .session import Measured, Session, Took
from .target import Target, missing, python_exposes_frames
from .frames import Frame, fortran_name, outside

FUNCTIONS_KEPT, LINES_KEPT = 50, 200

_PYSPY_FRAME_RE = re.compile(r"^(?P<name>.*?) \((?P<where>[^()]*)\)$")
# The root frames ``--subprocesses`` gives each stack: the process, then its parents'.
_PYSPY_PROCESS_RE = re.compile(r'^(?:process \d+:"(?:[^"\\]|\\.)*";)+')
PYSPY_HZ, PERF_HZ = 250, 499
# What perf is to record of a run at most: more samples say no more, and cost a long run
# gigabytes of stacks to unwind.
PERF_SAMPLES, PERF_HZ_LEAST = 20_000, 10
# A py-spy profile that saw less than this share of the run missed where it went.
SEEN_ENOUGH = 0.5
_HEX_RE = re.compile(r"^\s*([0-9a-f]+)\s+(?P<sym>\S.*?)?\s*\((?P<dso>[^()]*)\)\s*$")
_SRCLINE_RE = re.compile(r"^\s+(?P<file>[^\s:][^:]*):(?P<line>\d+|\?\?)\s*$")
_PERF_EVENTS = ("cycles", "instructions", "cache-references", "cache-misses", "branches", "branch-misses")
_LLC_EVENTS = ("LLC-loads", "LLC-load-misses")


_perf_checked: tuple[bool, str] | None = None


# What an admin runs to let perf profile a user's own processes here.
PERF_ADMIN = "sudo sysctl kernel.perf_event_paranoid=1"


def _paranoid() -> int | None:
    try:
        with open("/proc/sys/kernel/perf_event_paranoid") as fh:
            return int(fh.read().strip())
    except (OSError, ValueError):
        return None


def _root() -> bool:
    return hasattr(os, "geteuid") and os.geteuid() == 0


def perf_admin() -> str:
    """The command an admin runs so that perf may profile here, when the kernel's setting
    is what blocks it; "" otherwise."""
    level = _paranoid()
    return PERF_ADMIN if shutil.which("perf") and level is not None and level > 2 and not _root() else ""


def perf_allowed() -> tuple[bool, str]:
    """Whether perf may profile here, and why not when it may not: its events opened for
    real once (a container or a seccomp filter blocks what the kernel setting allows)."""
    global _perf_checked
    if not shutil.which("perf"):
        return False, missing("perf")
    if _perf_checked is not None:
        return _perf_checked
    if perf_admin():
        _perf_checked = (False, f"perf is blocked here (kernel.perf_event_paranoid = {_paranoid()}); an admin "
                                f"can allow it with `{PERF_ADMIN}`")
        return _perf_checked
    try:
        probe = subprocess.run(["perf", "stat", "-x,", "-e", "task-clock", "--", "true"],
                               capture_output=True, text=True, timeout=30)
        said = (probe.stderr or "").strip().splitlines()
        _perf_checked = (True, "") if probe.returncode == 0 else (
            False, "perf cannot open its events here" + (f": {said[-1]}" if said else ""))
    except (OSError, subprocess.SubprocessError) as exc:
        _perf_checked = (False, f"perf could not run: {exc}")
    return _perf_checked


# The sampling profilers a profile may be asked to use in place of the one chosen.
TOOLS = ("py-spy", "perf", "callgrind", "cprofile")


def usable(tool: str, target: Target) -> str:
    """Why *tool* cannot profile *target* here, or ""."""
    if tool == "py-spy" and not shutil.which("py-spy"):
        return missing("py-spy")
    if tool == "perf":
        ok, why = perf_allowed()
        return "" if ok else why
    if tool == "callgrind" and not shutil.which("valgrind"):
        return "valgrind (callgrind) is not installed"
    if tool == "cprofile" and not (target.interpreter and len(target.command) > 1
                                   and target.command[1] != "-c"):
        return "cProfile needs a Python interpreter and a script, which this command is not"
    return ""


def choose(target: Target) -> tuple[str, str]:
    """The profiler for *target* here, or "" with the reason none fits."""
    if target.python:
        if shutil.which("py-spy"):
            return "py-spy", ""
        ok, why = perf_allowed()
        if target.native and ok:
            return "perf", ""            # the code is native: perf sees it, py-spy is missing
        if target.interpreter and len(target.command) > 1 and target.command[1] != "-c":
            return "cprofile", ""
        return "", f"{missing('py-spy')} and cProfile cannot run this command (no interpreter and script)"
    ok, why = perf_allowed()
    if ok:
        return "perf", ""
    if shutil.which("valgrind"):
        return "callgrind", ""
    return "", f"{why}; and valgrind (callgrind, which needs no privilege) is not installed either"


# ── reading what a profiler wrote ────────────────────────────────────────────

def pyspy_stacks(text: str) -> list[tuple[list[Frame], int]]:
    """py-spy raw output: each stack root first, as its frames, and its count."""
    out = []
    for line in text.splitlines():
        stack, _, count = line.rpartition(" ")
        stack = _PYSPY_PROCESS_RE.sub("", stack)
        if not stack or not count.isdigit():
            continue
        frames = []
        for frame in stack.split(";"):
            m = _PYSPY_FRAME_RE.match(frame.strip())
            name, where = (m.group("name"), m.group("where")) if m else ("", "")
            path, sep, lineno = where.rpartition(":")
            if not (sep and lineno.isdigit()):
                path, lineno = where, "0"
            frames.append(Frame(path, "" if name.startswith("0x") else fortran_name(name, path), int(lineno)))
        out.append((frames, int(count)))
    return out


def perf_stacks(text: str) -> list[tuple[list[Frame], int]]:
    """``perf script -F ip,sym,dso,srcline`` output: each sample's frames root first, each
    its source file and line when perf knew them, else its library."""
    out: list[tuple[list[Frame], int]] = []
    frames: list[Frame] = []
    for line in text.splitlines() + [""]:
        if not line.strip():
            if frames:
                out.append(([f._replace(func=fortran_name(f.func, f.where)) for f in reversed(frames)], 1))
                frames = []
            continue
        src = _SRCLINE_RE.match(line)
        if src and frames and not _HEX_RE.match(line):
            if "??" not in (src.group("file"), src.group("line")):
                frames[-1] = frames[-1]._replace(where=src.group("file"), line=int(src.group("line")))
            continue
        hexed = _HEX_RE.match(line)
        if hexed:
            sym = re.sub(r"\+0x[0-9a-f]+$", "", hexed.group("sym") or "")
            if sym.startswith("py::"):
                # Python's own frame, as 3.12's perf support names it: py::function:file.
                func, _, where = sym[4:].partition(":")
                frames.append(Frame(where, func))
            else:
                frames.append(Frame(hexed.group("dso"), "" if sym == "[unknown]" else sym))
    return out


def attribute(stacks: list[tuple[list[Frame], int]], resolve: Callable[[str], str | None]) -> dict:
    """Shares of the samples per workspace file, function and line (the deepest workspace
    frame; a function's total, and a file's ``reach``, count each stack it is on once),
    the rest per outside package or library; a native frame lands by its symbol
    (``resolve.symbol``). A stack through no workspace file stays outside, as a thread
    pool may be the code's."""
    files: Counter = Counter()
    reach: Counter = Counter()
    own: Counter = Counter()
    under: Counter = Counter()
    lines: Counter = Counter()
    at: Counter = Counter()
    out: Counter = Counter()
    defs: dict[str, int] = {}
    total = 0
    by_symbol = getattr(resolve, "symbol", None)

    def home_of(f: Frame) -> str | None:
        home = resolve(f.where)
        if home or not by_symbol:
            return home
        hit = by_symbol(f.func, f.where)
        if hit:
            defs[f"{hit[0]}::{f.func}"] = hit[1]
        return hit[0] if hit else None
    for frames, count in stacks:
        total += count
        homes = [(home, f) for f in frames if (home := home_of(f))]
        if not homes:
            out[outside(frames[-1].where if frames else "")] += count
            continue
        home, deepest = homes[-1]
        files[home] += count
        for h in {h for h, _ in homes}:
            reach[h] += count
        if deepest.func:
            own[f"{home}::{deepest.func}"] += count
            if deepest.line:
                at[(f"{home}::{deepest.func}", deepest.line)] += count
        if deepest.line:
            lines[f"{home}:{deepest.line}"] += count
        for key in {f"{h}::{f.func}" for h, f in homes if f.func}:
            under[key] += count
    if not total:
        return {"samples": 0, "files": {}, "outside": {}}
    return {"samples": total,
            "files": {f: round(n / total, 4) for f, n in files.most_common()},
            "reach": {f: round(n / total, 4) for f, n in reach.most_common() if n / total >= 5e-5},
            "functions": _functions(own, under, total, {**defs, **_costliest_lines(at)}),
            "lines": {k: round(n / total, 4) for k, n in lines.most_common(LINES_KEPT)},
            "outside": {k: round(n / total, 4) for k, n in out.most_common(12)}}


def cprofile_files(path: str, resolve: Callable[[str], str | None]) -> dict:
    """A cProfile dump's self time per workspace file and function (with its cumulative
    time), the rest per outside package.
    ``reach`` bounds a file's share from above: its functions' cumulative times added."""
    stats = pstats.Stats(path).stats  # type: ignore[attr-defined]
    files: Counter = Counter()
    reach: Counter = Counter()
    own: Counter = Counter()
    under: Counter = Counter()
    out: Counter = Counter()
    defs: dict[str, int] = {}
    for (filename, line, func), (_cc, _nc, tottime, cumtime, _callers) in stats.items():
        home = resolve(filename) if filename and filename[0] not in "<~" else None
        if home:
            files[home] += tottime
            reach[home] += cumtime
            own[f"{home}::{func}"] += tottime
            under[f"{home}::{func}"] += cumtime
            if line:
                defs[f"{home}::{func}"] = line
        else:
            out["built-ins" if filename == "~" else "python" if filename.startswith("<") else outside(filename)] += tottime
    total = sum(files.values()) + sum(out.values())
    if not total:
        return {"samples": 0, "files": {}, "outside": {}}
    return {"samples": len(stats),
            "files": {f: round(t / total, 4) for f, t in files.most_common() if t / total >= 5e-5},
            "reach": {f: round(min(t / total, 1.0), 4) for f, t in reach.most_common() if t / total >= 5e-5},
            "functions": _functions(own, under, total, defs),
            "outside": {k: round(t / total, 4) for k, t in out.most_common(12) if t / total >= 5e-5},
            "note": "cProfile: self time per file and function, without the native code it "
                    "calls, and no time per line"}


def _costliest_lines(at: Counter) -> dict[str, int]:
    """Each function's line that took the most samples."""
    best: dict[str, int] = {}
    for (fn, line), _n in sorted(at.items(), key=lambda kv: kv[1]):
        best[fn] = line
    return best


def _functions(own: Counter, under: Counter, total: float, lines: dict[str, int] | None = None) -> dict:
    """The costliest functions by self time and by total time, each with both, and the
    line to open it at when known."""
    keep = dict.fromkeys([k for k, _ in own.most_common(FUNCTIONS_KEPT)]
                         + [k for k, _ in under.most_common(FUNCTIONS_KEPT)])
    rows = {k: {"self": round(own[k] / total, 4), "total": round(under[k] / total, 4),
                **({"line": lines[k]} if lines and k in lines else {})} for k in keep}
    return {k: v for k, v in sorted(rows.items(), key=lambda kv: (-kv[1]["self"], -kv[1]["total"]))
            if v["self"] >= 5e-5 or v["total"] >= 5e-5}


def perf_counts(text: str) -> dict[str, tuple[float, str]]:
    """``perf stat -x,`` output: each event's count and unit, summed over the PMUs an
    uncore event spans; what perf could not count is left out."""
    seen: dict[str, tuple[float, str]] = {}
    for line in text.splitlines():
        cols = line.split(",")
        if len(cols) < 3:
            continue
        try:
            value = float(cols[0])
        except ValueError:
            continue                    # <not supported>, <not counted>, comments
        name = re.sub(r"^(uncore_imc)_\d+/", r"\1/", cols[2].split(":")[0])
        seen[name] = (seen.get(name, (0.0, ""))[0] + value, cols[1])
    return seen


def perf_stat(text: str) -> dict:
    """``perf stat -x,`` output read into instructions per cycle and miss rates."""
    seen = {k: v for k, (v, _unit) in perf_counts(text).items()}

    def ratio(a: str, b: str) -> float | None:
        return round(seen[a] / seen[b], 4) if seen.get(a) is not None and seen.get(b) else None
    counters = {"ipc": ratio("instructions", "cycles"),
                "cache_miss_rate": ratio("cache-misses", "cache-references"),
                "branch_miss_rate": ratio("branch-misses", "branches"),
                "llc_miss_rate": ratio("LLC-load-misses", "LLC-loads")}
    return {k: v for k, v in counters.items() if v is not None}


def bandwidth(core: str, uncore: str, elapsed_s: float, peak_gbytes_per_s: float | None) -> dict:
    """DRAM traffic per second: the memory controllers' bytes when *uncore* counted them
    (machine-wide), else last-level cache load misses times a 64-byte line, a lower
    bound; and its share of the declared peak."""
    ctrl = perf_counts(uncore)
    moved = sum(v * (2**20 if unit == "MiB" else 64) for name, (v, unit) in ctrl.items()
                if re.search(r"cas_count_(read|write)|data_(reads|writes)", name))
    if moved:
        how = "memory controllers, whole machine"
    else:
        misses = perf_counts(core).get("LLC-load-misses")
        if not misses or elapsed_s <= 0:
            return {}
        moved, how = misses[0] * 64, "last-level cache load misses x 64 B: a lower bound, without writes or prefetches"
    rate = moved / elapsed_s / 1e9
    return {"dram_gbytes_per_s": round(rate, 2), "dram_source": how,
            **({"bandwidth_fraction": round(rate / peak_gbytes_per_s, 3)} if peak_gbytes_per_s else {})}


def _uncore_events() -> tuple[str, ...]:
    """The memory controllers' read and write events, when perf may count the whole
    machine here (root, or kernel.perf_event_paranoid at 0 or below) and knows them."""
    level = _paranoid()
    if not ((level is not None and level <= 0) or _root()):
        return ()
    try:
        listing = subprocess.run(["perf", "list"], capture_output=True, text=True, timeout=30).stdout
    except (OSError, subprocess.SubprocessError):
        return ()
    for reads, writes in (("cas_count_read", "cas_count_write"), ("data_reads", "data_writes")):
        if reads in listing:
            return f"uncore_imc/{reads}/", f"uncore_imc/{writes}/"
    return ()


# ── taking one ───────────────────────────────────────────────────────────────

def sample(tool: str, target: Target, out_dir: str, resolve: Callable[[str], str | None],
           s: Session, measured: Measured = Measured()) -> dict:
    """Run *target* once under *tool* and attribute its samples. A py-spy profile that saw
    less than half of the run's busy time (*measured*, else as this run took), or left more
    than half of it on the harness (whose native callee it could not read), is taken again by
    perf, and the one that puts more seconds in the code is kept. A region the run marks is
    recorded alone by perf and callgrind."""
    if tool == "cprofile":
        dump = os.path.join(out_dir, "profile.pstats")
        if os.path.exists(dump):
            os.unlink(dump)
        s.recorded(s.program(target.wrap(cprofile_argv(target, dump), out_dir, inside=True)), tool)
        return cprofile_files(dump, resolve)
    if tool == "callgrind":
        return callgrind.sample(target, out_dir, resolve, s, measured.regions)
    if tool != "py-spy":
        return _perf_sample(target, out_dir, resolve, s, measured)
    found, took = _pyspy(target, out_dir, resolve, s)
    unseen = missed(found, target, resolve, measured, took)
    if not unseen:
        return found
    ok, why = perf_allowed()
    if not ok:
        return {**found, "note": f"{unseen}; perf would see it, but {why}"}
    return fuller(found, _perf_sample(target, out_dir, resolve, s, measured), target, resolve, unseen)


def missed(found: dict, target: Target, resolve: Callable[[str], str | None], measured: Measured, took: Took) -> str:
    """What the py-spy profile *found* did not see of the run, "" when it saw enough."""
    seen = found.get("samples", 0) / PYSPY_HZ
    left = (found.get("files") or {}).get((resolve(target.script) if target.script else None) or "", 0)
    wall_s = measured.wall_s or took.wall_s
    if seen < SEEN_ENOUGH * min(wall_s, measured.cpu_s or wall_s):
        return (f"py-spy saw {seen:.1f} s of the run's {wall_s:.1f} s: the rest ran in a process "
                "it cannot read (a compiled program the command starts)")
    if left > SEEN_ENOUGH:
        return (f"py-spy left {left:.0%} of the run on the harness: in native code it calls that "
                "py-spy could not place")
    return ""


def fuller(found: dict, native: dict, target: Target, resolve: Callable[[str], str | None], unseen: str) -> dict:
    """The one of py-spy's profile *found* and perf's *native* that puts more seconds in the
    code, *unseen* saying why perf was asked."""
    script = resolve(target.script) if target.script else None
    if _workspace_s(native, native.get("hz") or PERF_HZ, script) <= _workspace_s(found, PYSPY_HZ, script):
        return {**found, "note": f"{unseen}; perf saw no more of the workspace"}
    frames_ = ("Python's frames are named" if native.get("python_frames")
               else "Python's frames are the interpreter's there")
    return {**native, "tool": "perf",
            "note": "; ".join(filter(None, [f"{unseen}, so perf profiled it: {frames_}", native.get("note")]))}


def _workspace_s(found: dict, hz: int, but: str | None = None) -> float:
    """The seconds a sampled profile puts in the workspace's files, *but* one (the
    script that drives the run)."""
    return found.get("samples", 0) / hz * sum(v for k, v in (found.get("files") or {}).items() if k != but)


# --native is not supported everywhere, and an older py-spy lacks the others.
PYSPY_FLAGS = (("--native", "--subprocesses", "--full-filenames"), ("--subprocesses", "--full-filenames"), ())


def pyspy_argv(path: str, raw: str, flags: tuple[str, ...], code: str) -> list[str]:
    """py-spy in front of a program, its stacks in *raw*. It ends well whatever its program
    did: a shell under it keeps the program's exit code in *code*."""
    keep = ["sh", "-c", f'"$@"; echo $? > {shlex.quote(code)}', "sh"] if "--subprocesses" in flags else []
    return [path, "record", "--format", "raw", "--rate", str(PYSPY_HZ), "-o", raw, *flags, "--", *keep]


def cprofile_argv(target: Target, dump: str) -> list[str]:
    return [target.command[0], "-m", "cProfile", "-o", dump]


def _pyspy(target: Target, out_dir: str, resolve: Callable[[str], str | None],
           s: Session) -> tuple[dict, Took]:
    raw, code = os.path.join(out_dir, "profile.raw"), os.path.join(out_dir, "profile.code")
    for old in (raw, code):
        if os.path.exists(old):
            os.unlink(old)
    took = Took(0, 0.0)
    for flags in PYSPY_FLAGS:
        took = s.program(target.wrap(pyspy_argv("py-spy", raw, flags, code), out_dir), code_file=code)
        if os.path.isfile(raw):
            s.recorded(took, "py-spy")
            break
    return read_pyspy(raw, resolve), took


def read_pyspy(raw: str, resolve: Callable[[str], str | None]) -> dict:
    with open(raw, encoding="utf-8", errors="replace") as rf:
        return attribute(pyspy_stacks(rf.read()), resolve)


def perf_hz(cpu_s: float | None) -> int:
    """The rate at which perf takes ``PERF_SAMPLES`` of *cpu_s* seconds of work, within the
    one it has for a short run."""
    return PERF_HZ if not cpu_s else round(min(PERF_HZ, max(PERF_HZ_LEAST, PERF_SAMPLES / cpu_s)))


def _perf_sample(target: Target, out_dir: str, resolve: Callable[[str], str | None],
                 s: Session, measured: Measured = Measured()) -> dict:
    """perf's profile of *target* and the children it starts, its measured region alone
    when it marks one (and the whole run when perf cannot be switched on there)."""
    notes = []
    regions, hz = measured.regions, perf_hz(measured.cpu_s)
    python_frames = target.python and python_exposes_frames(target.interpreter or "python3")
    stacks = _perf(target, out_dir, s, "fp", hz, regions, python_frames)
    if regions and not stacks:
        notes.append("perf could not be limited to the measured region here: the whole run is profiled")
        regions = False
        stacks = _perf(target, out_dir, s, "fp", hz, False, python_frames)
    if stacks and shallow(stacks) > SHALLOW:
        # No frame pointers (an optimised build): unwind from the stack's own copy instead.
        stacks = deeper_of(stacks, _perf(target, out_dir, s, "dwarf", hz, regions, python_frames))
    return placed(stacks, target, resolve, hz, regions=regions, python_frames=python_frames, notes=notes)


def deeper_of(stacks: list, again: list) -> list:
    """The stacks unwound further: *stacks*, or those taken *again* from the stack's copy."""
    return again if again and (not stacks or shallow(again) < shallow(stacks)) else stacks


def placed(stacks: list, target: Target, resolve: Callable[[str], str | None], hz: int, *, regions: bool = False,
           python_frames: bool = False, notes: list[str] | None = None) -> dict:
    """perf's *stacks* as a profile, taken at *hz*, of the measured region alone with
    *regions*, with what it could not say."""
    notes = list(notes or [])
    result = {**attribute(stacks, resolve), "hz": hz}
    if regions:
        result["window"] = "measured region"
    if python_frames:
        result["python_frames"] = True
    if stacks and shallow(stacks) > SHALLOW:
        notes.append("stacks are cut short, so a function's total time is understated: build with "
                     "-fno-omit-frame-pointer")
    binary = os.path.basename(target.command[0]) if target.command else ""
    if binary and not target.python and (result.get("outside") or {}).get(binary, 0) > 0.3:
        notes.append(f"{binary} has no debug information, so its time is not on its source files: "
                     "add -g to the build (it does not change the generated code)")
    if notes:
        result["note"] = "; ".join(notes)
    return result


# A profile whose stacks are mostly a single frame was unwound without frame pointers.
SHALLOW = 0.8


def shallow(stacks: list[tuple[list[Frame], int]]) -> float:
    """The share of samples whose stack is a single frame."""
    total = sum(n for _, n in stacks)
    return sum(n for frames, n in stacks if len(frames) <= 1) / total if total else 0.0


class PerfControl:
    """perf's control FIFOs: perf starts with its events off (``-D -1``) and the region's
    marks turn them on and off (``--control``, perf 5.11 and later)."""

    def __init__(self, out_dir: str) -> None:
        self.ctl, self.ack = os.path.join(out_dir, "perf.ctl"), os.path.join(out_dir, "perf.ack")
        for path in (self.ctl, self.ack):
            if os.path.exists(path):
                os.unlink(path)
            os.mkfifo(path, 0o600)

    def args(self) -> list[str]:
        return ["-D", "-1", "--control", f"fifo:{self.ctl},{self.ack}"]

    def __call__(self, word: str, _pids: list[str] | None = None) -> None:
        try:
            fd = os.open(self.ctl, os.O_WRONLY | os.O_NONBLOCK)
        except OSError:
            return                       # perf is not reading: it did not start, or is gone
        try:
            ack = os.open(self.ack, os.O_RDONLY | os.O_NONBLOCK)
            try:
                os.write(fd, b"enable\n" if word == "begin" else b"disable\n")
                select.select([ack], [], [], 2.0)
            finally:
                os.close(ack)
        except OSError:
            pass
        finally:
            os.close(fd)


def _perf(target: Target, out_dir: str, s: Session, unwind: str, hz: int = PERF_HZ,
          regions: bool = False, python_frames: bool = False) -> list:
    """perf's stacks of one run of *target*, unwound by frame pointer ("fp") or DWARF;
    its measured region alone with *regions*; Python's frames named with *python_frames*."""
    data = os.path.join(out_dir, "perf.data")
    if os.path.exists(data):
        os.unlink(data)
    control = PerfControl(out_dir) if regions else None
    tool = perf_argv("perf", data, unwind, hz, control.args() if control else [], python_frames)
    took = s.program(target.wrap(tool, out_dir), region=control)
    if not os.path.isfile(data):
        return []
    s.recorded(took, "perf")
    script = s.run(perf_script_argv("perf", data), stdout=subprocess.PIPE, text=True)
    return perf_stacks(script.stdout or "")


def perf_argv(path: str, data: str, unwind: str, hz: int, control: list[str] | None = None,
              python_frames: bool = False) -> list[str]:
    """perf in front of a program, its samples in *data*."""
    graph = ["-g"] if unwind == "fp" else ["--call-graph", "dwarf,16384"]
    env = ["env", "PYTHONPERFSUPPORT=1"] if python_frames else []
    return [path, "record", *graph, "-F", str(hz), "-o", data, *(control or []), "--", *env]


def perf_script_argv(path: str, data: str) -> list[str]:
    return [path, "script", "-i", data, "-F", "ip,sym,dso,srcline"]


def stat_argv(path: str, stat: str) -> list[str]:
    """perf in front of a program, its hardware counters in *stat*."""
    return [path, "stat", "-x,", "-o", stat, "-e", ",".join(_PERF_EVENTS + _LLC_EVENTS), "--"]


def counters(target: Target, out_dir: str, s: Session,
             peak_gbytes_per_s: float | None = None) -> dict:
    """The hardware counters of one run of a compiled *target*, its DRAM traffic against
    *peak_gbytes_per_s*, or why there are none."""
    if why := uncounted(target):
        return {"unavailable": why}
    ok, why = perf_allowed()
    if not ok:
        return {"unavailable": why}
    stat, ustat = os.path.join(out_dir, "perf.stat"), os.path.join(out_dir, "perf.uncore")
    cmd = target.wrap(stat_argv("perf", stat), out_dir)
    uncore = _uncore_events()
    if uncore:
        # The memory controllers belong to the machine, not the process: an outer,
        # machine-wide perf around the per-process one, over the same single run.
        cmd = ["perf", "stat", "-a", "-x,", "-o", ustat, "-e", ",".join(uncore), "--", *cmd]
    took = s.program(cmd)
    s.recorded(took, "perf stat")
    return read_counters(stat, took, peak_gbytes_per_s, ustat if uncore else "")


def uncounted(target: Target) -> str:
    """Why hardware counters say nothing of *target*, or ""."""
    return "counters are for compiled code; this command runs Python" if target.python and not target.native else ""


def read_counters(stat: str, took: Took, peak_gbytes_per_s: float | None = None, uncore: str = "") -> dict:
    """The counters perf stat left in *stat*, and the memory controllers' in *uncore*."""
    with open(stat, encoding="utf-8", errors="replace") as fh:
        core = fh.read()
    found = perf_stat(core)
    if not found:
        return {"unavailable": "perf stat counted nothing (no hardware counters on that machine?)"}
    controllers = ""
    if uncore and os.path.isfile(uncore):
        with open(uncore, encoding="utf-8", errors="replace") as fh:
            controllers = fh.read()
    return {"tool": "perf stat", **found, **bandwidth(core, controllers, took.wall_s, peak_gbytes_per_s)}

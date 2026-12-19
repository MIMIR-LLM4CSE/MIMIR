"""The GPU side of a profile: whose GPU a run uses, its kernels and copies as shares of the
run's time under Nsight Systems, rocprofv3 or rocprof, each kernel given to the workspace
file and line that define it; how busy the GPUs were (``occupancy``) where no tracer works;
one kernel's hardware counters on request. What was not seen, and why, is always said.
"""
from __future__ import annotations

import csv
import glob
import os
import re
import shutil
import subprocess
from collections import Counter, defaultdict
from typing import Callable

from ... import code_map
from ...cluster.cpu_facts import NO_DEVICE
from ..device_memory import device_vendor, number
from . import occupancy, tools
from .frames import FORTRAN_EXT, fortran_name, is_fortran
from .session import Measured, Session, Took
from .target import Target

KERNELS_KEPT = 20
_AMD_RE = re.compile(r"amdhip|libhip|rocm|hsa-runtime|rocblas|miopen", re.I)
_NVIDIA_RE = re.compile(r"cudart|libcuda\b|nvrtc|cublas|cudnn|cufft|cusparse|nccl|_cuda|cudadevice|acccuda", re.I)
# OpenACC's and OpenMP's offload runtimes, whose device the machine says.
_OFFLOAD_RE = re.compile(r"accdevice|omptarget|gomp-plugin", re.I)
# The tools that see a run's GPU side, best first, and those that count one kernel's work.
TRACERS = {"nvidia": ("nsys", "nvidia-smi"), "amd": ("rocprofv3", "rocprof", "rocm-smi")}
COUNTERS = {"nvidia": ("ncu",), "amd": ("rocprofv3",)}
_GPU_EXT = (".c", ".cu", ".cuh", ".hip", ".cpp", ".cc", ".cxx", ".c++", ".h", ".hh", ".hpp", ".hxx")
_GLOBAL_RE = re.compile(r"__global__\b")
_FORTRAN_GLOBAL_RE = re.compile(r"attributes\s*\(\s*global\s*\)\s*subroutine\s+(?P<name>\w+)", re.I)
# A C or C++ function's definition: a name, its parameters, then its body.
_C_DEF_RE = re.compile(r"^[\w:<>,\*&\s]*?\b(\w+)\s*\([^;{}]*\)\s*(?:const\s*)?\{", re.M)
# Kernels a compiler makes of a loop: OpenACC (NVHPC), OpenMP (NVHPC), OpenMP offload
# (Clang, AMD flang, Cray), each naming the procedure and the loop's line.
_GENERATED = (
    re.compile(r"^(?P<proc>\w+?)_(?P<line>\d+)_gpu(?:__\w+)?$"),
    re.compile(r"^nvkernel_(?P<proc>\w+?)_F\d+L(?P<line>\d+)_\d+$"),
    re.compile(r"^__omp_offloading_[0-9a-f]+_[0-9a-f]+_(?P<proc>\w+?)_l(?P<line>\d+)(?:_\w+)?$"),
)


# ── which GPU, which tool ────────────────────────────────────────────────────

def _linked(target: Target) -> str:
    """The shared libraries a compiled *target*'s program links, as ldd prints them; ""
    otherwise."""
    if not target.command or target.python:
        return ""
    exe = shutil.which(target.command[0]) or target.command[0]
    if not os.path.isfile(exe) or not shutil.which("ldd"):
        return ""
    try:
        return subprocess.run(["ldd", exe], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def gpu_vendor(target: Target, seen_outside: list[str] | tuple[str, ...] = ()) -> str:
    """"nvidia" or "amd" when the run uses a GPU, else "": from the runtimes its measured
    run loaded, the libraries it links, those its CPU profile ran into; then, for Python,
    whose imports no link shows, the devices the job was given."""
    if target.gpu:
        return target.gpu
    hints = " ".join([_linked(target), *seen_outside])
    if _AMD_RE.search(hints):
        return "amd"
    if _NVIDIA_RE.search(hints):
        return "nvidia"
    if _OFFLOAD_RE.search(hints):
        return device_vendor()
    if not target.python:
        return ""
    if any(os.environ.get(v, "") not in NO_DEVICE for v in ("ROCR_VISIBLE_DEVICES", "HIP_VISIBLE_DEVICES")):
        return "amd"
    if os.environ.get("CUDA_VISIBLE_DEVICES", "") not in NO_DEVICE:
        return "amd" if shutil.which("rocm-smi") and not shutil.which("nvidia-smi") else "nvidia"
    return ""


def choose_counters(vendor: str) -> tuple[str, str, str]:
    """The kernel profiler for *vendor* as ``(name, path, "")``, or ``("", "", why not)``."""
    if vendor not in COUNTERS:
        return "", "", "the run uses no GPU this profiler knows"
    name, path, passed = tools.first(COUNTERS[vendor])
    return name, path, "; ".join(passed.values()) if not name else ""


# ── reading what a tracer wrote ──────────────────────────────────────────────

def csv_rows(path: str) -> list[dict[str, str]]:
    with open(path, encoding="utf-8", errors="replace", newline="") as fh:
        lines = [ln for ln in fh if ln.strip() and not ln.startswith(("==", "#"))]
    return list(csv.DictReader(lines))


def column(rows: list[dict[str, str]], *patterns: str) -> str:
    """The first header matching one of *patterns*, or ValueError naming them."""
    headers = list(rows[0]) if rows else []
    for pattern in patterns:
        hit = next((h for h in headers if h and re.fullmatch(pattern, h.strip(), re.I)), None)
        if hit:
            return hit
    raise ValueError(f"no column {' or '.join(patterns)} in {headers}")


def _direction(text: str) -> str:
    t = re.sub(r"[\s_-]", "", text.lower())
    if "memset" in t:
        return "memset"
    for key, words in (("HtoD", ("hosttodevice", "htod")), ("DtoH", ("devicetohost", "dtoh")),
                       ("DtoD", ("devicetodevice", "dtod")), ("PtoP", ("peertopeer", "ptop"))):
        if any(w in t for w in words):
            return key
    return "other"


def _kernel_table(rows: list[dict[str, str]]) -> dict[str, tuple[float, int]]:
    name = column(rows, r"Name", r"Kernel[_ ]?Name")
    ns = column(rows, r"Total ?Time \(ns\)", r"TotalDurationNs", r"Total Time")
    calls = column(rows, r"Instances", r"Calls", r"Count")
    table: dict[str, tuple[float, int]] = {}
    for r in rows:
        t, c = table.get(r[name], (0.0, 0))
        table[r[name]] = (t + number(r[ns]), c + int(number(r[calls])))
    return table


def _copy_table(rows: list[dict[str, str]]) -> dict[str, float]:
    op = column(rows, r"Operation", r"Name")
    ns = column(rows, r"Total ?Time \(ns\)", r"TotalDurationNs", r"Total Time")
    out: defaultdict[str, float] = defaultdict(float)
    for r in rows:
        out[_direction(r[op])] += number(r[ns])
    return dict(out)


# The unit a size column is in, by its header; nsys's older reports give KiB unlabelled.
_SIZE_UNITS = {"b": 1, "bytes": 1, "kb": 1e3, "kib": 2**10, "mb": 1e6, "mib": 2**20, "gb": 1e9, "gib": 2**30}


def _size_table(rows: list[dict[str, str]]) -> dict[str, float]:
    """Bytes copied per direction, from a column of sizes in the unit its header names."""
    op = column(rows, r"Operation", r"Direction", r"Name", r"Kind")
    size = column(rows, r"Total(?: \(\w+\))?", r"Bytes", r"Size(?: \(\w+\))?")
    unit = re.search(r"\((\w+)\)", size)
    scale = _SIZE_UNITS.get(unit.group(1).lower(), 1) if unit else (2**10 if size == "Total" else 1)
    out: defaultdict[str, float] = defaultdict(float)
    for r in rows:
        out[_direction(r[op])] += number(r[size]) * scale
    return {k: v for k, v in out.items() if k != "memset"}


def nsys_summary(prefix: str) -> dict:
    """``nsys stats`` CSVs written under *prefix*: kernels (ns, calls), copies (ns) and
    the bytes they moved."""
    kern = _first_file(prefix, ("cuda_gpu_kern_sum", "gpukernsum"))
    mem = _first_file(prefix, ("cuda_gpu_mem_time_sum", "gpumemtimesum"))
    size = _first_file(prefix, ("cuda_gpu_mem_size_sum", "gpumemsizesum"))
    if not kern:
        raise ValueError("it wrote no kernel summary (did the run launch any CUDA kernel?)")
    return {"kernels": _kernel_table(csv_rows(kern)), "memcpy": _copy_table(csv_rows(mem)) if mem and csv_rows(mem) else {},
            "memcpy_bytes": _size_table(csv_rows(size)) if size and csv_rows(size) else {}}


def rocprof_summary(out_dir: str) -> dict:
    """The ``--stats`` CSVs of rocprofv3, or of rocprof, anywhere under *out_dir* (one set per
    process), summed."""
    kernels: dict[str, tuple[float, int]] = {}
    copies: Counter = Counter()
    found = False
    stats = glob.glob(os.path.join(out_dir, "**", "*kernel_stats.csv"), recursive=True)
    # rocprof's own table of kernels is <name>.stats.csv, beside hip_stats and copy_stats.
    for path in stats or glob.glob(os.path.join(out_dir, "**", "*.stats.csv"), recursive=True):
        found = True
        for k, (t, c) in _kernel_table(csv_rows(path)).items():
            t0, c0 = kernels.get(k, (0.0, 0))
            kernels[k] = (t0 + t, c0 + c)
    for path in glob.glob(os.path.join(out_dir, "**", "*copy_stats.csv"), recursive=True):
        rows = csv_rows(path)
        if rows:
            copies.update(_copy_table(rows))
    moved: Counter = Counter()
    for path in glob.glob(os.path.join(out_dir, "**", "*memory_copy_trace.csv"), recursive=True):
        rows = csv_rows(path)
        try:
            moved.update(_size_table(rows) if rows else {})
        except ValueError:
            pass                        # a version without sizes: durations only
    if not found:
        raise ValueError("it wrote no kernel statistics (did the run launch any HIP kernel?)")
    return {"kernels": kernels, "memcpy": dict(copies), "memcpy_bytes": dict(moved)}


def _first_file(prefix: str, reports: tuple[str, ...]) -> str:
    for report in reports:
        hits = sorted(glob.glob(f"{prefix}*_{report}.csv"))
        if hits:
            return hits[0]
    return ""


# ── a kernel's home ──────────────────────────────────────────────────────────

def kernel_base(name: str) -> str:
    """A kernel's bare name: demangled, without return type, namespace, template
    arguments or parameters."""
    if name.startswith("_Z") and shutil.which("c++filt"):
        try:
            name = subprocess.run(["c++filt", name], capture_output=True, text=True, timeout=5).stdout.strip() or name
        except (OSError, subprocess.SubprocessError):
            pass
    name = re.sub(r"\s*\[clone [^\]]*\]$", "", name.strip())
    out, depth = [], 0
    for ch in name:                      # drop <...> however nested
        depth += ch == "<"
        if depth == 0:
            out.append(ch)
        depth -= ch == ">" and depth > 0
    bare = "".join(out).split("(")[0].strip()
    return re.split(r"::|\s", bare)[-1] if bare else ""


def kernel_index(root: str, files: list[str]) -> dict[str, dict[str, int]]:
    """Every kernel the workspace writes as one, by name, with its files and the line each
    defines it at: ``__global__`` (CUDA, HIP) and ``attributes(global)`` (CUDA Fortran, by
    lower-case name)."""
    index: dict[str, dict[str, int]] = {}
    for rel, text in _sources(root, files):
        fortran = is_fortran(rel)
        for m in (_FORTRAN_GLOBAL_RE if fortran else _GLOBAL_RE).finditer(text):
            if fortran:
                name, at = m.group("name").lower(), m.start("name")
            else:
                head = re.split(r"[;{]", text[m.end():m.end() + 400], maxsplit=1)
                fn = re.search(r"(\w+)\s*\(", re.sub(r"__launch_bounds__\s*\([^)]*\)",
                                                     lambda b: " " * len(b.group()), head[0]))
                if not fn:
                    continue
                name, at = fn.group(1), m.end() + fn.start(1)
                if text[m.end() + len(head[0]):][:1] == ";" and rel in index.get(name, {}):
                    continue             # a declaration after the definition
            index.setdefault(name, {})[rel] = text.count("\n", 0, at) + 1
    return index


def generated(name: str) -> tuple[str, int]:
    """The procedure and line a compiler-generated kernel (OpenACC, OpenMP offload) was
    made from, or ("", 0) for a kernel written as one."""
    for pattern in _GENERATED:
        m = pattern.match(name)
        if m:
            proc = m.group("proc")
            if proc.startswith("_Z"):
                proc = kernel_base(proc)
            return fortran_name(proc).split("::")[-1], int(m.group("line"))
    return "", 0


def kernel_homes(root: str, files: list[str]) -> Callable[[str], tuple[str, int]]:
    """A function giving a kernel's workspace file and line (the loop's for a generated one),
    or ("", 0) when no one file defines it."""
    index = kernel_index(root, files)
    procs: dict[str, list[str]] = {}
    for rel, text in _sources(root, files):
        if is_fortran(rel):
            names = {n.lower() for kind, n in code_map.parse(rel, text).exports if kind == "fproc"}
        else:
            names = set(_C_DEF_RE.findall(text))
        for n in names:
            procs.setdefault(n, []).append(rel)

    def home(name: str) -> tuple[str, int]:
        base = kernel_base(name)
        written = index.get(base) or index.get(base.lower()) or {}
        if len(written) == 1:
            return next(iter(written.items()))
        proc, line = generated(base or name)
        # A Fortran external procedure keeps the compiler's trailing underscore.
        where = next((procs[p] for p in (proc, proc.lower(), proc.rstrip("_").lower()) if p in procs), [])
        return (where[0], line) if len(where) == 1 else ("", 0)
    return home


def _sources(root: str, files: list[str]):
    """The workspace's C, C++, CUDA, HIP and Fortran files with their text."""
    for rel in files:
        if not rel.lower().endswith(_GPU_EXT + FORTRAN_EXT):
            continue
        try:
            with open(os.path.join(root, rel), encoding="utf-8", errors="replace") as fh:
                yield rel, fh.read()
        except OSError:
            continue


def vendor_of_tool(name: str) -> str:
    """Whose GPUs the tool *name* reads."""
    return next(v for v, names in TRACERS.items() if name in names)


def summarize(summary: dict, wall_s: float, home: Callable[[str], tuple[str, int]]) -> dict:
    """Kernels and copies as shares of *wall_s*, each kernel with its workspace file (see
    ``kernel_homes``), and the time the GPU did neither."""
    wall_ns = max(wall_s, 1e-9) * 1e9
    kernels = sorted(summary["kernels"].items(), key=lambda kv: -kv[1][0])
    busy_ns = sum(t for _, (t, _c) in kernels)
    copies = {k: round(t / wall_ns, 4) for k, t in summary.get("memcpy", {}).items() if t}
    files: Counter = Counter()
    shown: dict[str, dict] = {}
    for name, (t, calls) in kernels:
        where, line = home(name)
        if where:
            files[where] += t
        if len(shown) < KERNELS_KEPT:
            shown[name] = {"share": round(t / wall_ns, 4), "calls": calls,
                           **({"file": where} if where else {}), **({"line": line} if line else {})}
    busy = busy_ns / wall_ns
    result = {"wall_s": round(wall_s, 4), "busy": round(min(busy, 1.0), 4), "memcpy": copies,
              "idle": round(max(0.0, 1.0 - min(busy, 1.0) - sum(copies.values())), 4),
              "files": {f: round(t / wall_ns, 4) for f, t in files.most_common()},
              "kernels": shown,
              "outside": round((busy_ns - sum(files.values())) / wall_ns, 4)}
    if busy > 1.0:
        result["note"] = "kernels overlap (several streams or GPUs): their summed time exceeds the run's"
    return result


# ── taking one ───────────────────────────────────────────────────────────────

def marked(_word: str, _pids: list[str]) -> None:
    """A run given ``MIMIR_REGION``, so its helpers open the profiler's range."""


def nsys_argv(path: str, rep: str, window: bool = False) -> list[str]:
    """Nsight Systems in front of a program, its report under *rep*; the marked region alone
    with *window* (the helpers' cuProfilerStart/Stop)."""
    capture = ["--capture-range=cudaProfilerApi", "--capture-range-end=stop"] if window else []
    return [path, "profile", "-t", "cuda,osrt", "-s", "none", *capture, "--force-overwrite", "true", "-o", rep]


def nsys_stats_argv(path: str, rep: str, report: str) -> list[str]:
    return [path, "stats", "--report", "cuda_gpu_kern_sum,cuda_gpu_mem_time_sum,cuda_gpu_mem_size_sum",
            "--format", "csv", "--force-export", "true", "--output", rep, report]


def rocprof_argv(name: str, path: str, gpu_dir: str) -> list[str]:
    """rocprofv3, or its elder rocprof, in front of a program, its statistics under *gpu_dir*."""
    if name == "rocprofv3":
        return [path, "--kernel-trace", "--memory-copy-trace", "--stats", "--output-format", "csv", "-d", gpu_dir, "--"]
    return [path, "--stats", "--hip-trace", "-o", os.path.join(gpu_dir, "trace.csv")]


def fresh_dir(out_dir: str, name: str) -> str:
    """An empty directory for one run's files: what another run left there would be read too."""
    path = os.path.join(out_dir, "gpu", name)
    shutil.rmtree(path, ignore_errors=True)
    os.makedirs(path)
    return path


def read_trace(name: str, gpu_dir: str) -> dict:
    """What the tracer *name* left in *gpu_dir*: its kernels and copies."""
    return nsys_summary(os.path.join(gpu_dir, "trace")) if name == "nsys" else rocprof_summary(gpu_dir)


def idle_only(sampled: occupancy.Sampled, smi: str) -> dict:
    """The GPU section where no tracer works: how busy the devices were, and nothing of the
    kernels that kept them so."""
    if not sampled.readings:
        raise ValueError(f"{smi} read the GPUs no time while the run went on")
    busy = round(sum(sampled.busy.values()) / len(sampled.busy), 4) if sampled.busy else 0.0
    return {"busy": busy, "idle": round(1 - busy, 4), "kernels": {}, "files": {},
            **({"devices": sampled.busy} if len(sampled.busy) > 1 else {}),
            "note": f"{smi} says how long the GPU had a kernel on it: no kernel, copy or file is seen"}


def trace(name: str, path: str, target: Target, out_dir: str, home: Callable[[str], tuple[str, int]],
          s: Session, measured: Measured = Measured()) -> dict:
    """Run *target* once under the tool *name* at *path* and summarize its kernels and copies
    against the run's *measured* time (else the traced run's own); Nsight traces a region the
    run marks alone. A tool that gives nothing raises ValueError."""
    vendor = vendor_of_tool(name)
    gpu_dir = fresh_dir(out_dir, name)
    beside = os.path.join(gpu_dir, "sampled")
    smi = path if name == occupancy.SMI[vendor] else shutil.which(occupancy.SMI[vendor]) or ""
    notes: list[str] = []

    def run(tool: list[str], window: bool = False) -> Took:
        argv = target.wrap(tool, out_dir) if tool else list(target.argv)
        return s.program(occupancy.wrap(argv, beside, vendor, smi) if smi else argv, region=marked if window else None)
    if name == occupancy.SMI[vendor]:
        took = run([])
        result = idle_only(occupancy.read(beside), name)
    else:
        window = measured.regions and name == "nsys"
        summary: dict = {}
        if window:
            took, summary = _nsys(path, gpu_dir, run, s, True)
            if not summary.get("kernels"):
                window = False
                notes.append("the region could not be traced alone (the process holds no CUDA context at its "
                             "marks, or nsys predates --capture-range): the whole run is")
        if name == "nsys" and not window:
            took, summary = _nsys(path, gpu_dir, run, s, False)
            if not summary:
                raise ValueError("it wrote no report" + (f": the run {took.ending()}" if took.ending() else "")
                                 + " (see profile.log)")
        elif name != "nsys":
            took = run(rocprof_argv(name, path, gpu_dir))
            summary = rocprof_summary(gpu_dir)
            if measured.regions:
                notes.append(f"{name} traces the whole run, the harness's kernels included")
        result = shares(summary, took, home, measured, window)
        notes += result.pop("notes")
    s.recorded(took, name)
    return told(name, result, target, beside, notes)


def shares(summary: dict, took: Took, home: Callable[[str], tuple[str, int]], measured: Measured = Measured(),
           window: bool = False) -> dict:
    """A trace's *summary* as shares of the time measured of what it covers, the marked region
    with *window*, else of the traced run's own; ``notes`` says which."""
    # What a run cut short recorded is a share of its own time only.
    known = None if took.returncode else measured.region_s if window else measured.wall_s
    result = summarize(summary, known or (took.region_s if window else None) or took.wall_s, home)
    if window:
        result["window"] = "measured region"
    if summary.get("memcpy_bytes"):
        result["memcpy_mb"] = {k: round(v / 2**20, 1) for k, v in summary["memcpy_bytes"].items()}
    return {**result, "notes": [] if known or window else
            ["shares of the traced run's wall time, the tracer's start-up included"]}


def told(name: str, result: dict, target: Target, beside: str, notes: list[str]) -> dict:
    """*result* by the tool *name* with the memory read *beside* its run, and all it does not see."""
    held = occupancy.read(beside)
    if held.peak_mb is not None:
        result["peak_device_mb"] = held.peak_mb
        notes.append(held.note)
    if target.mpi:
        notes.append("the GPUs of the node that launched the MPI run" if name in occupancy.SMI.values()
                     else "rank 0 of the MPI run: the other ranks' kernels are not seen")
    note = "; ".join(filter(None, [result.get("note"), *notes]))
    return {**result, **({"note": note} if note else {})}


def _nsys(path: str, gpu_dir: str, run: Callable[..., Took], s: Session, window: bool) -> tuple[Took, dict]:
    """One run under Nsight Systems and its summary, {} when it wrote no report."""
    rep = os.path.join(gpu_dir, "trace")
    for old in glob.glob(rep + "*"):
        os.unlink(old)
    took = run(nsys_argv(path, rep, window), window)
    report = next((p for p in (rep + ".nsys-rep", rep + ".qdrep") if os.path.isfile(p)), "")
    if not report:
        return took, {}
    s.run(nsys_stats_argv(path, rep, report))
    try:
        return took, nsys_summary(rep)
    except ValueError:
        if not window:
            raise
        return took, {}


def profile(vendor: str, target: Target, out_dir: str, root: str, files: list[str], s: Session,
            measured: Measured = Measured()) -> dict:
    """The GPU section of a run on *vendor*'s GPU, by the first of its tools that works and
    sees something; ``missing`` names those not there, which a later profile tries again, and
    the note why each one before it was passed over."""
    home = kernel_homes(root, files)
    missing: list[str] = []
    passed: list[str] = []
    for name in TRACERS[vendor]:
        path, why = tools.find(name)
        if not path:
            missing.append(name)
            passed.append(why)
            continue
        try:
            found = trace(name, path, target, out_dir, home, s, measured)
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            passed.append(f"{name} was tried: {exc}")
            continue
        return {**section(name, vendor, found, passed), **({"missing": missing} if missing else {})}
    return {"vendor": vendor, "unavailable": "; ".join(passed), **({"missing": missing} if missing else {})}


def section(name: str, vendor: str, found: dict, passed: list[str]) -> dict:
    """The GPU section the tool *name* gave, its note ending with why each one before it was
    *passed* over."""
    note = "; ".join(filter(None, [found.get("note"), *passed]))
    return {"tool": name, "vendor": vendor, **found, **({"note": note} if note else {})}


def worth_retaking(section: dict | None) -> bool:
    """Whether a kept GPU section is to be taken again: it has nothing, or a better tool than
    the one it was made with works here now."""
    if not section:
        return False
    return bool(section.get("unavailable")) or any(tools.find(name)[0] for name in section.get("missing") or [])


_NCU_METRICS = {"sm_pct": "sm__throughput.avg.pct_of_peak_sustained_elapsed",
                "dram_pct": "dram__throughput.avg.pct_of_peak_sustained_elapsed",
                "occupancy_pct": "sm__warps_active.avg.pct_of_peak_sustained_active",
                # What the compute side is busy with: a kernel saturated by integer address
                # arithmetic reads as compute-bound on sm_pct alone, like one doing the maths.
                "instructions": "smsp__inst_executed.sum",
                "fma_pipe_pct": "sm__inst_executed_pipe_fma.avg.pct_of_peak_sustained_active",
                "alu_pipe_pct": "sm__inst_executed_pipe_alu.avg.pct_of_peak_sustained_active",
                "lsu_pipe_pct": "sm__inst_executed_pipe_lsu.avg.pct_of_peak_sustained_active",
                "registers": "launch__registers_per_thread",
                "spill_load_bytes": "l1tex__t_bytes_pipe_lsu_mem_local_op_ld.sum"}
# The pipes ``bound`` names, as ncu calls them.
_PIPES = {"fma_pipe_pct": "fma", "alu_pipe_pct": "alu", "lsu_pipe_pct": "lsu"}
_ROCPROF_COUNTERS = {"sm_pct": "VALUBusy", "dram_pct": "MemUnitBusy"}


def ncu_detail(csv_path: str, name: str) -> dict:
    """``ncu --csv --page raw`` output: the launch of the kernel it profiled."""
    if not os.path.isfile(csv_path):
        raise ValueError("ncu wrote nothing (see profile.log)")
    rows = [r for r in csv_rows(csv_path) if (r.get("ID") or "").strip().isdigit()]
    if not rows:
        with open(csv_path, encoding="utf-8", errors="replace") as fh:
            blocked = "ERR_NVGPUCTRPERM" in fh.read()
        raise ValueError("ncu may not read the GPU's counters here (ERR_NVGPUCTRPERM): an admin allows it with the "
                         "driver's option NVreg_RestrictProfilingToAdminUsers=0" if blocked else
                         f"ncu profiled no launch of {name}")
    row = rows[0]
    found = {k: round(number(row[m]), 2) for k, m in _NCU_METRICS.items() if row.get(m) not in (None, "")}
    return {"name": row.get("Kernel Name", name), **found}


def rocprof_detail(out_dir: str, name: str) -> dict:
    """rocprofv3 ``--pmc`` counter CSVs: each counter's mean over the launches of the kernel
    *name*, and of no other kernel counted beside it."""
    sums: defaultdict[str, float] = defaultdict(float)
    counts: Counter = Counter()
    kernel, wanted = name, kernel_base(name) or name
    for path in glob.glob(os.path.join(out_dir, "**", "*counter_collection.csv"), recursive=True):
        rows = csv_rows(path)
        if not rows:
            continue
        kcol, ccol, vcol = (column(rows, r"Kernel[_ ]?Name"), column(rows, r"Counter[_ ]?Name"),
                            column(rows, r"Counter[_ ]?Value"))
        for r in rows:
            if kernel_base(r[kcol]) != wanted:
                continue
            kernel = r[kcol]
            sums[r[ccol]] += number(r[vcol])
            counts[r[ccol]] += 1
    if not counts:
        raise ValueError(f"rocprofv3 counted nothing for {name}")
    return {"name": kernel, "launches": max(counts.values()),
            **{k: round(sums[c] / counts[c], 2) for k, c in _ROCPROF_COUNTERS.items() if counts[c]}}


def bound(detail: dict) -> str:
    """What limits a kernel, from its compute and memory throughput (% of peak): on the
    compute side, the busiest pipe when ncu counted them (``compute: alu`` is integer and
    address arithmetic, ``compute: fma`` the floating point)."""
    sm, dram = detail.get("sm_pct"), detail.get("dram_pct")
    if sm is None or dram is None:
        return "unknown"
    if max(sm, dram) < 40:
        return "latency"
    if dram > sm:
        return "memory"
    pipes = {name: detail[k] for k, name in _PIPES.items() if isinstance(detail.get(k), (int, float))}
    return f"compute: {max(pipes, key=lambda p: pipes[p])}" if pipes else "compute"


def ncu_argv(path: str, out: str, name: str, skip: int, window: bool = False) -> list[str]:
    """Nsight Compute in front of a program: the counters of one launch of the kernel *name*,
    after its first *skip*, in the marked region alone with *window*."""
    return [path, "--csv", "--page", "raw", "--log-file", out, *ncu_launch(name, skip), "--metrics",
            ",".join(_NCU_METRICS.values()), *(["--profile-from-start", "off"] if window else [])]


def ncu_launch(name: str, skip: int) -> list[str]:
    """Nsight Compute's options for one launch of the kernel *name*, after its first *skip*."""
    return ["--kernel-name", f"regex:^{re.escape(kernel_base(name) or name)}$",
            *(["--launch-skip", str(skip)] if skip else []), "--launch-count", "1"]


def rocprof_counters_argv(path: str, gpu_dir: str, name: str) -> list[str]:
    return [path, "--kernel-include-regex", re.escape(kernel_base(name) or name), "--pmc",
            *_ROCPROF_COUNTERS.values(), "--output-format", "csv", "-d", gpu_dir, "--"]


def launch_tries(regions: bool, skip: int) -> list[tuple[bool, int]]:
    """What to ask of Nsight Compute in turn until it profiles a launch: *skip* passed, then
    none, in the marked region when there is one, then in the whole run."""
    return [(window, n) for window in ([True, False] if regions else [False]) for n in dict.fromkeys((skip, 0))]


def middle_launch(section: dict | None, name: str) -> int:
    """How many launches of the kernel *name* to let pass to count one from the middle of the
    run, from the calls the GPU section saw: the first ones warm up."""
    wanted = kernel_base(name)
    calls = sum(int(row.get("calls") or 0) for k, row in ((section or {}).get("kernels") or {}).items()
                if kernel_base(k) == wanted)
    return calls // 2


def kernel_detail(name: str, path: str, target: Target, out_dir: str, kernel: str, s: Session,
                  regions: bool = False, skip: int = 0) -> dict:
    """The *kernel*'s counters under its vendor's kernel profiler: of one launch, after its
    first *skip*, in the marked region with *regions* (Nsight Compute, the whole run where
    the region has none), or of all its launches (rocprofv3)."""
    gpu_dir = fresh_dir(out_dir, f"{name}-kernel")
    if name != "ncu":
        s.recorded(s.program(target.wrap(rocprof_counters_argv(path, gpu_dir, kernel), out_dir)), name)
        found = rocprof_detail(gpu_dir, kernel)
        return {"tool": name, **found, "bound": bound(found)}
    out = os.path.join(gpu_dir, "ncu.csv")
    tries = launch_tries(regions, skip)
    for i, (window, n) in enumerate(tries):
        if os.path.exists(out):
            os.unlink(out)
        took = s.program(target.wrap(ncu_argv(path, out, kernel, n, window), out_dir), region=marked if window else None)
        try:
            found = ncu_detail(out, kernel)
        except ValueError:
            if i + 1 == len(tries):
                raise
            continue
        s.recorded(took, name)
        return {"tool": name, **found, "launch": n + 1, **({"window": "measured region"} if window else {}),
                "bound": bound(found)}
    raise ValueError(f"ncu profiled no launch of {kernel}")

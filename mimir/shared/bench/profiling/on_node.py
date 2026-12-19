"""A profile taken on a compute node: the steps ``node/profile.sh`` follows there, each
group's tools in the order this machine would try them, and what they left read back here by
the readers of a profile taken on this machine. Nothing but a shell runs on the node."""
from __future__ import annotations

import glob
import os
import shlex
import shutil
from typing import Callable

from . import callgrind, cpu, gpu, occupancy
from .session import Measured, Session, Took, ended_as
from .target import Target

# The views of the levels that a node's profile has; the others take a run on this machine.
CPU, GPU, COUNTERS, KERNEL = "cpu", "gpu", "counters", "kernel"
TOOL = "@tool@"
_HERE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "node")
SCRIPTS = ("profile.sh", "tool.sh", "sampled.sh")
# Says "deep" when at most four samples in five (``cpu.SHALLOW``) are a single frame: perf
# unwound the stacks, and they need not be taken again from a copy of the stack.
_DEEP = (r"function end() { if (n) { t++; if (n == 1) cut++ } n = 0 } "
         r"/^[ \t]*[0-9a-f]+ .*\)[ \t]*$/ { n++ } /^[ \t]*$/ { end() } "
         f"END {{ end(); if (t && cut <= {cpu.SHALLOW} * t) print \"deep\" }}")


class Steps:
    """The steps of one job, its tools' files under *run_dir*, which is emptied."""

    def __init__(self, run_dir: str, root: str, limit: float, target: Target) -> None:
        self.dir, self.root, self.limit, self.target = run_dir, root, limit, target
        self.lines: list[str] = []
        shutil.rmtree(run_dir, ignore_errors=True)
        os.makedirs(run_dir)
        for name in SCRIPTS:
            shutil.copyfile(os.path.join(_HERE, name), os.path.join(run_dir, name))

    def file(self, name: str) -> str:
        return os.path.join(self.dir, name)

    def take(self, group: str, tool: str, records: str, argv: list[str]) -> None:
        """Run *argv* (the whole command) unless an earlier tool of *group* recorded; it
        *records* what that glob names."""
        self._add("take", group, tool, os.path.join(glob.escape(self.dir), records), argv)

    def then(self, group: str, tool: str, out: str, argv: list[str]) -> None:
        """After *tool*'s run, run *argv*, its output to the file *out* when one is named."""
        self._add("then", group, tool, self.file(out) if out else "-", argv)

    def _add(self, kind: str, group: str, tool: str, file: str, argv: list[str]) -> None:
        self.lines.append("\t".join((kind, group, tool, self.root, str(int(self.limit)), file, shlex.join(argv))))

    def script(self) -> list[str]:
        """The command that follows them, written beside their files."""
        path = self.file("profile.steps")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("\n".join(self.lines) + "\n")
        return ["bash", self.file("profile.sh"), self.dir, path]


def plan(steps: Steps, views: list[str], measured: Measured, *, vendors: tuple[str, ...] = (), sampler: str = "",
         kernel: str = "", skip: int = 0) -> None:
    """Add to *steps* what the *views* need: the CPU side by *sampler* or the tools that fit,
    the GPU side by those of *vendors*, *kernel*'s counters after its first *skip* launches."""
    if CPU in views:
        _plan_cpu(steps, measured, sampler)
    if GPU in views:
        _plan_gpu(steps, vendors)
    if COUNTERS in views:
        steps.take(COUNTERS, "perf", "perf.stat", steps.target.wrap(cpu.stat_argv(TOOL, steps.file("perf.stat")), steps.dir))
    if KERNEL in views:
        _plan_kernel(steps, vendors, kernel, skip)


def _plan_cpu(steps: Steps, measured: Measured, sampler: str) -> None:
    target, python = steps.target, steps.target.python

    def wants(tool: str, fits: bool) -> bool:
        return tool == sampler if sampler else fits
    if wants("py-spy", python):
        raw, code = steps.file("profile.raw"), steps.file("profile.code")
        for variant, flags in zip(("py-spy", "py-spy:plain"), cpu.PYSPY_FLAGS):
            steps.take(CPU, variant, "profile.raw", target.wrap(cpu.pyspy_argv(TOOL, raw, flags, code), steps.dir))
    if wants("cprofile", python) and not cpu.usable("cprofile", target):
        steps.take(CPU, "cprofile", "profile.pstats", target.wrap(
            cpu.cprofile_argv(target, steps.file("profile.pstats")), steps.dir, inside=True))
    if wants("perf", not python or bool(target.native)):
        # Beside py-spy's, since only its reading here says whether it saw the run.
        _plan_perf(steps, "perf" if python and not sampler else CPU, cpu.perf_hz(measured.cpu_s))
    if wants("callgrind", not python):
        steps.take(CPU, "valgrind", "callgrind.out.*", target.wrap(callgrind.argv(TOOL, steps.dir), steps.dir))


def _plan_perf(steps: Steps, group: str, hz: int) -> None:
    """perf by frame pointer, then from a copy of the stack when the first cut its stacks short."""
    for tool, unwind in (("perf", "fp"), ("perf:dwarf", "dwarf")):
        data, text = steps.file(f"perf-{unwind}.data"), f"perf-{unwind}.txt"
        steps.take(group, tool, "perf.deep" if unwind == "fp" else text, steps.target.wrap(
            cpu.perf_argv(TOOL, data, unwind, hz, python_frames=steps.target.python), steps.dir))
        steps.then(group, tool, text, cpu.perf_script_argv(TOOL, data))
        if unwind == "fp":
            steps.then(group, tool, "perf.deep", ["awk", _DEEP, steps.file(text)])


def _chain(vendors: tuple[str, ...]) -> list[str]:
    """The GPU tools of *vendors* in the order to try them: the tracers first."""
    named = [name for v in vendors for name in gpu.TRACERS[v]]
    return sorted(named, key=lambda name: name in occupancy.SMI.values())


def _plan_gpu(steps: Steps, vendors: tuple[str, ...]) -> None:
    for name in _chain(vendors):
        vendor = gpu.vendor_of_tool(name)
        smi = occupancy.SMI[vendor]
        gpu_dir = gpu.fresh_dir(steps.dir, name)
        rep = os.path.join(gpu_dir, "trace")
        records = {"nsys": "trace*kern*sum*.csv", "rocprofv3": "**/*kernel_stats.csv", "rocprof": "*.stats.csv"}
        tool = [] if name == smi else gpu.nsys_argv(TOOL, rep) if name == "nsys" else gpu.rocprof_argv(name, TOOL, gpu_dir)
        argv = steps.target.wrap(tool, steps.dir) if tool else list(steps.target.argv)
        steps.take(GPU, name, f"gpu/{name}/" + records.get(name, "sampled.devices.csv"), occupancy.wrap(
            argv, os.path.join(gpu_dir, "sampled"), vendor, TOOL if name == smi else smi, steps.file("sampled.sh")))
        if name == "nsys":
            steps.then(GPU, name, "", gpu.nsys_stats_argv(TOOL, rep, rep + ".nsys-rep"))


def _plan_kernel(steps: Steps, vendors: tuple[str, ...], kernel: str, skip: int) -> None:
    for vendor in vendors:
        for name in gpu.COUNTERS[vendor]:
            gpu_dir = gpu.fresh_dir(steps.dir, f"{name}-kernel")
            if name == "ncu":
                for tool, n in (("ncu", skip), ("ncu:first", 0)) if skip else (("ncu", 0),):
                    out = os.path.join(gpu_dir, f"{n}.csv")
                    steps.take(KERNEL, tool, f"gpu/ncu-kernel/{n}.seen",
                               steps.target.wrap(gpu.ncu_argv(TOOL, out, kernel, n), steps.dir))
                    steps.then(KERNEL, tool, f"gpu/ncu-kernel/{n}.seen", ["grep", "-E", "-m", "1", '^"?[0-9]+"?,', out])
            else:
                steps.take(KERNEL, name, f"gpu/{name}-kernel/**/*counter_collection.csv",
                           steps.target.wrap(gpu.rocprof_counters_argv(TOOL, gpu_dir, kernel), steps.dir))


# ── reading what the node left ───────────────────────────────────────────────

class Left:
    """What the steps of one job left in *run_dir*."""

    def __init__(self, run_dir: str, root: str, target: Target) -> None:
        self.dir, self.root, self.target = run_dir, root, target

    def file(self, name: str) -> str:
        return os.path.join(self.dir, name)

    def text(self, name: str) -> str:
        try:
            with open(self.file(name), encoding="utf-8", errors="replace") as fh:
                return fh.read()
        except OSError:
            return ""

    def took(self, group: str, tool: str) -> Took | None:
        """How *tool*'s run for *group* went, None when it did not run."""
        said = dict(line.partition("=")[::2] for line in self.text(f"results/run.{group}.{tool}").splitlines())
        if "rc" not in said:
            return None
        return Took(int(said["rc"]), float(said.get("ended") or 0) - float(said.get("started") or 0))

    def chosen(self, group: str) -> str:
        """The tool of *group* that recorded something, its variant included; "" for none."""
        return self.text(f"results/took.{group}").strip()

    def why(self, group: str, tool: str) -> str:
        """Why *tool* gave nothing for *group*: not there, or run in vain."""
        if said := self.text(f"results/why.{group}.{tool}").strip():
            return said.splitlines()[-1]
        took = self.took(group, tool)
        if took is None:
            return f"{tool} never ran: the job ended first"
        how = f": the run {took.ending()}" if took.ending() else ""
        return f"{tool} was tried and recorded nothing{how} (see profile.log)"

    def session(self) -> Session:
        return Session(self.root, None)

    def log(self) -> str:
        """Every step's output, the end of each."""
        return "\n".join(f"== {os.path.basename(p)}\n{self.text(os.path.relpath(p, self.dir))[-20_000:]}"
                         for p in sorted(glob.glob(os.path.join(glob.escape(self.dir), "logs", "*.log"))))


def cpu_side(left: Left, resolve: Callable[[str], str | None], measured: Measured, sampler: str = "") -> dict:
    """The CPU side of a sampled profile from what a node left."""
    s, chosen = left.session(), left.chosen(CPU)
    tool = chosen.split(":")[0]
    hz = cpu.perf_hz(measured.cpu_s)
    if tool == "py-spy":
        raw = left.took(CPU, chosen) or Took(0, 0.0)
        took = raw._replace(returncode=ended_as(raw.returncode, left.file("profile.code")))
        s.recorded(took, tool)
        found = {"tool": tool, **cpu.read_pyspy(left.file("profile.raw"), resolve)}
        unseen = cpu.missed(found, left.target, resolve, measured, took)
        if unseen and (native := _perf(left, "perf", resolve, hz, s)):
            found = {**found, **cpu.fuller(found, native, left.target, resolve, unseen)}
        elif unseen:
            found["note"] = f"{unseen}; perf would see it, but " + (
                left.why("perf", "perf") if left.target.native else "the code is not known to be compiled")
    elif tool == "cprofile":
        s.recorded(left.took(CPU, tool) or Took(0, 0.0), tool)
        found = {"tool": tool, **cpu.cprofile_files(left.file("profile.pstats"), resolve)}
    elif tool == "valgrind":
        s.recorded(left.took(CPU, tool) or Took(0, 0.0), "callgrind")
        found = {"tool": "callgrind", **callgrind.read_dir(left.dir, resolve)}
    elif native := _perf(left, CPU, resolve, hz, s) or _perf(left, "perf", resolve, hz, s):
        found = {"tool": "perf", **native}
    else:
        tried = [sampler.replace("callgrind", "valgrind")] if sampler else \
            ["py-spy"] if left.target.python else ["perf", "valgrind"]
        return {"tool": "", "unavailable": "; ".join(left.why(CPU, t) for t in tried)}
    if not found.get("samples"):
        found["unavailable"] = f"{found['tool']} recorded nothing (see profile.log)"
    elif left.target.mpi:
        found["note"] = "; ".join(filter(None, [found.get("note"), "rank 0 of the MPI run"]))
    return s.with_cuts(found)


def _perf(left: Left, group: str, resolve: Callable[[str], str | None], hz: int, s: Session) -> dict:
    """perf's profile from its run for *group*, {} without one."""
    stacks: list = []
    for tool, unwind in (("perf", "fp"), ("perf:dwarf", "dwarf")):
        again = cpu.perf_stacks(left.text(f"perf-{unwind}.txt"))
        if again and (took := left.took(group, tool)):
            s.recorded(took, "perf")
            stacks = cpu.deeper_of(stacks, again)
    named = any(f.where.endswith(".py") for frames, _n in stacks[:1000] for f in frames)
    return cpu.placed(stacks, left.target, resolve, hz, python_frames=left.target.python and named) if stacks else {}


def gpu_side(left: Left, files: list[str], vendors: tuple[str, ...], measured: Measured) -> dict:
    """The GPU section from what a node left."""
    home, chosen = gpu.kernel_homes(left.root, files), left.chosen(GPU)
    if not chosen:
        return {**({"vendor": vendors[0]} if len(vendors) == 1 else {}),
                "unavailable": "; ".join(left.why(GPU, name) for name in _chain(vendors))}
    vendor, s = gpu.vendor_of_tool(chosen), left.session()
    passed = [left.why(GPU, name) for name in gpu.TRACERS[vendor][:gpu.TRACERS[vendor].index(chosen)]]
    gpu_dir = left.file(f"gpu/{chosen}")
    beside, took, notes = os.path.join(gpu_dir, "sampled"), left.took(GPU, chosen) or Took(0, 0.0), []
    if chosen in occupancy.SMI.values():
        result = gpu.idle_only(occupancy.read(beside), chosen)
    else:
        result = gpu.shares(gpu.read_trace(chosen, gpu_dir), took, home, measured)
        notes = result.pop("notes")
    s.recorded(took, chosen)
    return s.with_cuts(gpu.section(chosen, vendor, gpu.told(chosen, result, left.target, beside, notes), passed))


def counted(left: Left, peak_gbytes_per_s: float | None) -> dict:
    """The hardware counters from what a node left."""
    if not left.chosen(COUNTERS):
        return {"unavailable": left.why(COUNTERS, "perf")}
    took, s = left.took(COUNTERS, "perf") or Took(0, 0.0), left.session()
    s.recorded(took, "perf stat")
    return s.with_cuts(cpu.read_counters(left.file("perf.stat"), took, peak_gbytes_per_s))


def kernel_counted(left: Left, vendors: tuple[str, ...], kernel: str, skip: int) -> dict:
    """One kernel's counters from what a node left."""
    chosen = left.chosen(KERNEL)
    name = chosen.split(":")[0]
    s = left.session()
    if name == "ncu":
        first = chosen != name or not skip
        found = {**gpu.ncu_detail(left.file(f"gpu/ncu-kernel/{0 if first else skip}.csv"), kernel),
                 "launch": 1 if first else skip + 1}
    elif name:
        found = gpu.rocprof_detail(left.file(f"gpu/{name}-kernel"), kernel)
    else:
        whys = []
        for tool in (t for v in vendors for t in gpu.COUNTERS[v]):
            log = left.file("gpu/ncu-kernel/0.csv")
            try:                        # what ncu says of the counters it may not read
                whys.append(str(gpu.ncu_detail(log, kernel)) if tool == "ncu" and os.path.isfile(log) else left.why(KERNEL, tool))
            except ValueError as exc:
                whys.append(str(exc))
        return {"unavailable": "; ".join(whys)}
    s.recorded(left.took(KERNEL, chosen) or Took(0, 0.0), name)
    return s.with_cuts({"tool": name, **found, "bound": gpu.bound(found)})

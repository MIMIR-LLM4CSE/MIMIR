"""Where a run's time goes, by the workspace's source files: one profiled execution of a
case, each sample given to the deepest workspace frame of its stack; a GPU's kernels and
copies when it uses one; on request, hardware counters, one kernel's, the heap's peak, or
the instruction mix of the costliest kernel or function (``asm``).
The tools fit what runs (``target``); a marked region is recorded alone where the tool
allows it, which leaves out what the run does before and after it.
A profile is never a measurement: taken after the verdict, it moves nothing.
"""
from __future__ import annotations

import os
import subprocess

from ...atomic import write_json
from ...atomic import read_json
from . import asm, cpu, gpu, memory, scaling
from .session import Measured, Session
from .target import Target, describe
from .cpu import attribute, choose, cprofile_files, perf_allowed, perf_stacks, pyspy_stacks
from .frames import Frame, resolver

PROFILE_DIR, PROFILE_FILE = "profile", "profile.json"
LEVELS = ("file", "function", "line", "counters", "kernel", "memory", "asm", "scaling")
# Levels read from the sampled stacks every profile keeps; the others take a run of their own
# and add their section to the profile.
SAMPLED = ("file", "function", "line")
SECTION = {"counters": "counters", "kernel": "kernel_detail", "memory": "memory", "asm": "asm",
           "scaling": "scaling"}
GPU = "gpu"                 # a sampled profile's GPU side alone


def profile_path(run_dir: str) -> str:
    """Where a run's profile is kept: beside its measurements, never among them."""
    return os.path.join(run_dir, PROFILE_DIR, PROFILE_FILE)


def profile(argv: list[str], out_dir: str, root: str, files: list[str], *,
            timeout: float | None = None, case: str = "", level: str = "file", focus: str = "",
            measured: Measured = Measured(), peak_gbytes_per_s: float | None = None,
            code: list[str] | None = None, tool: str = "", stamp: str = "") -> dict:
    """Run *argv* from *root* under the profiler *level* asks for, write ``profile.json`` in
    *out_dir* and return it; never raises. *code* (files or directories) names the code
    optimized, *measured* what its trial learnt of the run; *tool* names a sampling profiler
    to use in place of the one chosen; *stamp* says what the profile is of, and the sections
    of another are dropped. The level ``GPU`` takes a sampled profile's GPU section again."""
    path = os.path.join(out_dir, "profile.log")
    target, resolve = aimed(argv, root, files, code, measured)
    known = kept(out_dir, stamp)
    before = known or {"case": case, **({"code": stamp} if stamp else {})}
    with open(path, "a" if known else "w") as log:
        def session() -> Session:
            return Session(root, log, timeout)
        if level in SECTION:
            return _write(out_dir, {**before, SECTION[level]: _section(
                level, target, out_dir, focus, before, resolve, session(), measured, peak_gbytes_per_s)})
        if level == GPU:
            result = before
        else:
            result = {k: before[k] for k in ("case", "code", *SECTION.values()) if k in before}
            result.update(_sampled(target, out_dir, resolve, session(), measured, tool))
        # The GPU side is traced even when the CPU side could not be: the tools differ.
        s = session()
        vendor = gpu.gpu_vendor(target, list(result.get("outside") or {}))
        if vendor:
            result["gpu"] = s.with_cuts(gpu.profile(vendor, target, out_dir, root, files, s, measured))
        else:
            result.pop("gpu", None)
    return _write(out_dir, result)


def aimed(argv: list[str], root: str, files: list[str], code: list[str] | None, measured: Measured):
    """What *argv* runs (``Target``), and where its frames land among the workspace's *files*."""
    resolve = resolver(root, root, files, code)
    return describe(argv, measured.fingerprint, _languages(files, resolve)), resolve


def file_sections(out_dir: str, stamp: str, case: str, sections: dict) -> dict:
    """Write the *sections* taken elsewhere over the profile of *stamp* that *out_dir* holds: a
    ``sampled`` one replaces the CPU side, ``gpu`` (None for a run without one) the GPU side."""
    result = kept(out_dir, stamp) or {"case": case, "code": stamp}
    if "sampled" in sections:
        result = {**{k: result[k] for k in ("case", "code", "gpu", *SECTION.values()) if k in result},
                  **sections["sampled"]}
    result.update({k: v for k, v in sections.items() if k != "sampled" and v is not None})
    return _write(out_dir, result)


def unnamed(found: dict | None) -> str:
    """What to say to a ``kernel`` level that names none: the kernels *found* knows."""
    known = list(((found or {}).get("gpu") or {}).get("kernels") or {})
    return "name the kernel with focus=" + (f"; known: {', '.join(known[:10])}" if known else "")


def _sampled(target: Target, out_dir: str, resolve, s: Session, measured: Measured, tool: str = "") -> dict:
    """The CPU side of a sampled profile, by *tool* or the one that fits."""
    if tool:
        why = cpu.usable(tool, target)
        tool = "" if why else tool
    else:
        tool, why = choose(target)
    if not tool:
        return {"tool": "", "unavailable": why}
    try:
        found = {"tool": tool, **cpu.sample(tool, target, out_dir, resolve, s, measured)}
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        return {"tool": tool, "unavailable": f"{tool} failed: {exc}"}
    if not found.get("samples"):
        found["unavailable"] = f"{found['tool']} recorded nothing (see profile.log)"
    elif target.mpi:
        found["note"] = "; ".join(filter(None, [found.get("note"), "rank 0 of the MPI run"]))
    return s.with_cuts(found)


def _section(level: str, target: Target, out_dir: str, focus: str, before: dict, resolve, s: Session,
             measured: Measured, peak_gbytes_per_s: float | None) -> dict:
    """The section of a level that takes a run of its own, or why there is none."""
    try:
        if level == "counters":
            found = cpu.counters(target, out_dir, s, peak_gbytes_per_s)
        elif level == "memory":
            found = memory.profile(target, out_dir, resolve, s, measured.peak_mb)
        elif level == "asm":
            found = _asm(target, out_dir, focus, before, s, measured)
        elif level == "scaling":
            found = scaling.study(target, s)
        else:
            found = _kernel(target, out_dir, focus, before, s, measured)
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        found = {"unavailable": f"{level} profiling failed: {exc}"}
    return s.with_cuts(found)


def kept(out_dir: str, stamp: str = "") -> dict | None:
    """The profile *out_dir* holds, or None when there is none of what *stamp* names."""
    found = read_json(os.path.join(out_dir, PROFILE_FILE))
    return found if isinstance(found, dict) and found.get("code", "") == stamp else None


def lacks(found: dict | None, level: str, tool: str = "", here: bool = True) -> str:
    """The level to profile at for *found* to answer *level*, with the sampling profiler *tool*
    when one is asked: "" when it does already, ``GPU`` when only its GPU side is to be taken
    again, a tool it lacked being there now. Not *here* (on a node, whose tools this machine
    does not see), a GPU side that has nothing is asked again with the file view alone."""
    if level not in SAMPLED or not has(found, level, tool):
        return level
    if not here:
        return GPU if level == "file" and ((found or {}).get("gpu") or {}).get("unavailable") else ""
    return GPU if found and gpu.worth_retaking(found.get("gpu")) else ""


def _languages(files: list[str], resolve) -> set[str]:
    """The languages of the code optimized (of every workspace file when the code is not
    named)."""
    from ... import code_map
    role = getattr(resolve, "role", None)
    picked = [f for f in files if role and role(f) == "code"] or files
    return {lang for f in picked if (lang := code_map.language_of(f))}


def _kernel(target: Target, out_dir: str, name: str, before: dict, s: Session, measured: Measured) -> dict:
    """One kernel's hardware counters, or why there are none."""
    section = before.get("gpu") or {}
    if not name:
        return {"unavailable": unnamed(before)}
    vendor = section.get("vendor") or gpu.gpu_vendor(target, list(before.get("outside") or {}))
    tool, path, why = gpu.choose_counters(vendor)
    if not tool:
        return {"unavailable": why}
    found = gpu.kernel_detail(tool, path, target, out_dir, name, s, measured.regions, gpu.middle_launch(section, name))
    return {**found, **defined_at(section, name)}


def defined_at(section: dict | None, name: str) -> dict:
    """The file and line the GPU section gives the kernel *name*."""
    rows = ((section or {}).get("kernels") or {}).items()
    return next(({k: row[k] for k in ("file", "line") if row.get(k)} for kernel, row in rows
                 if gpu.kernel_base(kernel) == gpu.kernel_base(name)), {})


def _asm(target: Target, out_dir: str, name: str, before: dict, s: Session, measured: Measured) -> dict:
    """The instruction mix of the kernel or function *name*, by default the costliest one the
    profile already names; or why there is none."""
    section = before.get("gpu") or {}
    kernels = list(section.get("kernels") or {})
    vendor = section.get("vendor") or gpu.gpu_vendor(target, list(before.get("outside") or {}))
    if vendor and (kernels or not before.get("functions")):
        if vendor != "nvidia":
            return {"unavailable": f"no instruction-level profiler is wired for {vendor} GPUs"}
        tool, path, why = gpu.choose_counters(vendor)
        name = name or (kernels[0] if kernels else "")
        if not tool or not name:
            return {"unavailable": why or "name the kernel with focus= (profile at level 'file' first to list them)"}
        return asm.sass(path, target, out_dir, name, s, measured.regions, gpu.middle_launch(section, name))
    allowed, why = perf_allowed()
    if not allowed:
        return {"unavailable": why}
    hottest = next(iter(before.get("functions") or {}), "")
    name = name or hottest.split("::")[-1]
    if not name:
        return {"unavailable": "name the function with focus= (profile at level 'function' first to list them)"}
    return asm.annotate(target, out_dir, name, s, measured)


def _write(out_dir: str, result: dict) -> dict:
    try:
        write_json(os.path.join(out_dir, PROFILE_FILE), result, indent=2)
    except OSError:
        pass
    return result


def has(profile_: dict | None, level: str, tool: str = "") -> bool:
    """Whether *profile_* already answers *level*, with the sampling profiler *tool* when one
    is asked, so no run is needed for it."""
    if not profile_ or profile_.get("unavailable") or (tool and profile_.get("tool") != tool):
        return False
    return bool(profile_.get({"file": "files", "function": "functions", "line": "lines"}.get(level, level)))


def top(profile_: dict | None, n: int = 5, level: str = "file", focus: str = "") -> dict:
    """The profile in a few lines for the agent, at *level*: the *n* costliest workspace
    files (and the share spent outside the workspace), functions or lines, those of the
    file *focus* when given; or the hardware counters."""
    g = (profile_ or {}).get("gpu")
    if level in SECTION and profile_:
        found = profile_.get(SECTION[level])
        if not found:
            return {"unavailable": f"no {level} view yet: profile with level='{level}'"}
        return _memory_top(found, n, focus) if level == "memory" else found
    if not profile_ or profile_.get("unavailable"):
        return {"unavailable": (profile_ or {}).get("unavailable", "no profile"),
                **({"gpu": _gpu_top(g, n)} if g and level == "file" else {})}
    head = {"tool": profile_.get("tool"), **({"case": profile_["case"]} if profile_.get("case") else {}),
            **{k: profile_[k] for k in ("window", "unit", "partial") if profile_.get(k)}}
    note = {"note": profile_["note"]} if profile_.get("note") else {}
    if level == "file":
        files = list((profile_.get("files") or {}).items())[:n]
        return {**head, "files": dict(files),
                "outside": round(sum((profile_.get("outside") or {}).values()), 4),
                **({"gpu": _gpu_top(g, n)} if g else {}), **note}
    key, sep = ("functions", "::") if level == "function" else ("lines", ":")
    rows = profile_.get(key)
    if not rows:
        why = ("cProfile keeps no time per line; install py-spy for it" if profile_.get("tool") == "cprofile"
               else f"this profile keeps no time per {level}; profile again with op='profile'")
        return {"unavailable": why}
    picked = [(k, v) for k, v in rows.items() if not focus or k.startswith(focus + sep)]
    if not picked:
        return {**head, level + "s": {}, "note": f"no {level} of {focus} took any of the profiled time"}
    return {**head, **({"focus": focus} if focus else {}), level + "s": dict(picked[:n]), **note}


def _memory_top(m: dict, n: int, focus: str) -> dict:
    """Where the peak's bytes were allocated: the costliest files and the share outside the
    workspace, or the functions and lines of the file *focus*."""
    if m.get("unavailable"):
        return {"unavailable": m["unavailable"]}
    head = {"tool": m.get("tool"), "peak_mb": m.get("peak_mb"),
            **({"note": m["note"]} if m.get("note") else {})}
    if not focus:
        return {**head, "files": dict(list((m.get("files") or {}).items())[:n]),
                "outside": round(sum((m.get("outside") or {}).values()), 4)}
    fns = {k: v for k, v in (m.get("functions") or {}).items() if k.startswith(focus + "::")}
    lines = {k: v for k, v in (m.get("lines") or {}).items() if k.startswith(focus + ":")}
    return {**head, "focus": focus, "functions": dict(list(fns.items())[:n]), "lines": dict(list(lines.items())[:n])}


def _gpu_top(g: dict, n: int) -> dict:
    """The GPU side in a few lines: busy, copies and idle as shares of the run's time, and
    the *n* costliest kernels."""
    if g.get("unavailable"):
        return {"unavailable": g["unavailable"]}
    return {"tool": g.get("tool"), "busy": g.get("busy"), "memcpy": g.get("memcpy") or {}, "idle": g.get("idle"),
            **{k: g[k] for k in ("partial", "devices") if g.get(k)},
            **({"memcpy_mb": g["memcpy_mb"]} if g.get("memcpy_mb") else {}),
            **({"peak_device_mb": g["peak_device_mb"]} if g.get("peak_device_mb") is not None else {}),
            "kernels": {k: v for k, v in list((g.get("kernels") or {}).items())[:n]},
            **({"note": g["note"]} if g.get("note") else {})}


__all__ = ["Frame", "GPU", "LEVELS", "Measured", "PROFILE_DIR", "PROFILE_FILE", "SAMPLED", "SECTION", "Session", "Target", "attribute", "choose",
           "cprofile_files", "describe", "has", "kept", "lacks", "perf_allowed", "perf_stacks", "profile", "profile_path",
           "pyspy_stacks", "resolver", "top"]

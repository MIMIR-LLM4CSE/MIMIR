"""The phases of a trial, run on this machine: the build, each case's draws, the check. Every
command is argv run from the workspace (no shell), with the ``{case.*}``, ``{trial.*}``,
``{reference.outputs}``, ``{workspace}``, ``{harness.dir}`` and ``{bench.dir}`` it names filled in; its output goes
to the trial's directory, and
what it measured comes back as data. A command that cannot start raises ``BenchError``."""

from __future__ import annotations

import filecmp
import fnmatch
import os
import re
import shlex
import shutil
import statistics
import subprocess
import threading
import time
from collections.abc import Callable

from ..cluster.cpu_facts import busy_seconds, frequency_sample
from . import build as build_mod, harness, proc_run
from .config import BenchConfig, Case
from .errors import BenchError, tail
from .measure import phases_of, run_time
from .metrics import field_dtypes, field_norms, finite_check, load_field, parse_metrics_block, strip_reserved_metrics
from .workspace import Workspace

_PLACEHOLDER = re.compile(r"\{([a-z]+(?:\.[A-Za-z0-9_]+)?)\}")
# The case a bench without [[cases]] runs: its command alone.
DEFAULT_CASE = Case("default")
_CLOCK_PERIOD_S = 0.2


class _Clock:
    """The clock one draw ran at: the median of the fastest CPU's clock (kHz), read every
    ``_CLOCK_PERIOD_S`` while it runs; None for a draw too short to read or a machine whose
    sysfs says nothing."""

    def __init__(self) -> None:
        self._samples: list[float] = []
        self._done = threading.Event()
        self._thread = threading.Thread(target=self._read, daemon=True)
        self._thread.start()

    def _read(self) -> None:
        while not self._done.wait(_CLOCK_PERIOD_S):
            value = frequency_sample()
            if value is None:
                return
            self._samples.append(value)

    def stop(self) -> float | None:
        self._done.set()
        self._thread.join(timeout=1.0)
        return statistics.median(self._samples) if self._samples else None


def render(cmd: str, values: dict[str, str]) -> list[str]:
    """*cmd* as argv with its placeholders filled; one this phase lacks raises."""
    try:
        argv = shlex.split(cmd)
    except ValueError as exc:
        raise BenchError(f"cannot split {cmd!r} into arguments: {exc}") from exc

    def fill(m: re.Match) -> str:
        if m.group(1) not in values:
            raise BenchError(f"{cmd!r} names {{{m.group(1)}}}, which this phase does not have",
                             hint=f"Known here: {', '.join('{' + k + '}' for k in sorted(values))}.")
        return values[m.group(1)]
    return [_PLACEHOLDER.sub(fill, arg) for arg in argv]


def outputs_dir(base: str, case: str) -> str:
    return os.path.join(base, "outputs", case)


def draw_dir(trial_dir: str, draw: int) -> str:
    """Where a trial sets its draw *draw*'s outputs aside, laid out as its own
    (``outputs/<case>``), until its answer is checked; its last draw's stay its own."""
    return os.path.join(trial_dir, "draws", str(draw))


def _same_files(one: str, other: str) -> bool:
    """Whether two directories hold the same files, byte for byte."""
    def listed(top: str) -> list[str]:
        return sorted(os.path.relpath(os.path.join(d, n), top) for d, _dirs, names in os.walk(top) for n in names)
    names = listed(one)
    if names != listed(other):
        return False
    _same, different, unreadable = filecmp.cmpfiles(one, other, names, shallow=False)
    return not different and not unreadable


def _set_aside(trial_dir: str, case: str, draw: int) -> None:
    """Draw *draw*'s outputs moved out of the next one's way, dropped when the draw set aside
    before it wrote the same: the next starts, as the first did, on an empty directory."""
    out, before = outputs_dir(trial_dir, case), _drawn(trial_dir, case)
    if not os.path.isdir(out):
        os.makedirs(out)
        return
    if before and _same_files(outputs_dir(draw_dir(trial_dir, before[-1]), case), out):
        shutil.rmtree(out)
    else:
        kept = outputs_dir(draw_dir(trial_dir, draw), case)
        shutil.rmtree(kept, ignore_errors=True)
        os.makedirs(os.path.dirname(kept), exist_ok=True)
        os.replace(out, kept)
    os.makedirs(out)


def _drawn(trial_dir: str, case: str) -> list[int]:
    """The draws of *case* set aside, in order."""
    root = os.path.join(trial_dir, "draws")
    return sorted(int(k) for k in (os.listdir(root) if os.path.isdir(root) else [])
                  if k.isdigit() and os.path.isdir(outputs_dir(draw_dir(trial_dir, int(k)), case)))


def answers(trial_dir: str, case: str, draws: int) -> list[tuple[int, str]]:
    """Each different answer *case* gave over its *draws* runs: the draw and the directory its
    ``outputs/<case>`` is under. One draw's when all wrote the same."""
    aside = [(k, draw_dir(trial_dir, k)) for k in _drawn(trial_dir, case)]
    if aside and _same_files(outputs_dir(aside[-1][1], case), outputs_dir(trial_dir, case)):
        return aside
    return [*aside, (max(0, draws - 1), trial_dir)]


def build_values(ws: Workspace) -> dict[str, str]:
    """What the build's command may name: the workspace, the region helpers' directory, and
    the bench's own files."""
    return {"workspace": ws.root, "harness.dir": harness.HERE, **({"bench.dir": ws.files} if ws.files else {})}


def case_values(ws: Workspace, case: Case, trial_dir: str, reference_dir: str = "") -> dict[str, str]:
    out = {**build_values(ws), "trial.dir": trial_dir, "trial.outputs": outputs_dir(trial_dir, case.name),
           "case.name": case.name, **{f"case.{k}": v for k, v in case.values.items()}}
    if reference_dir:
        out["reference.outputs"] = outputs_dir(reference_dir, case.name)
    return out


def cases_of(cfg: BenchConfig) -> tuple[Case, ...]:
    """The cases every trial runs."""
    return tuple(c for c in cfg.cases if not c.final) or (DEFAULT_CASE,)


def final_cases(cfg: BenchConfig) -> tuple[Case, ...]:
    """The cases kept for the campaign's end."""
    return tuple(c for c in cfg.cases if c.final)


def build(ws: Workspace, cfg: BenchConfig, trial_dir: str) -> dict:
    """The build's record (``status`` ok, skipped, failed, timeout, invalid, launch_error)."""
    if cfg.build is None:
        return {"status": "skipped"}
    os.makedirs(trial_dir, exist_ok=True)
    return build_mod.run(ws.root, shlex.join(render(cfg.build.cmd, build_values(ws))), trial_dir,
                         cwd=cfg.build.cwd, env=cfg.build.env,
                         timeout_s=cfg.build.timeout_s, name=cfg.name)


def _execute(argv: list[str], ws: Workspace, log: str, timeout: float, measured: bool):
    os.makedirs(os.path.dirname(log), exist_ok=True)
    try:
        with open(log, "w", encoding="utf-8") as fh:
            return proc_run.run(argv, cwd=ws.root, stdout=fh, stderr=subprocess.STDOUT,
                                timeout=timeout, rusage=measured)
    except OSError as exc:
        raise BenchError(f"cannot start {argv[0]}: {exc}", cmd=shlex.join(argv),
                         hint="Name a program that exists (built, or on the PATH), relative to the workspace.") from exc


def read_text(path: str) -> str:
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except OSError:
        return ""


def run_case(ws: Workspace, cfg: BenchConfig, case: Case, trial_dir: str, draws: int, timeout: float,
             since: int = 0, wrong: Callable[[], str] | None = None) -> dict:
    """*draws* runs of *case*: ``status`` ok, crashed, timeout, no_time, or check_failed when
    *wrong*, asked once the first draw is in, gives a cause; a row per draw (``draw_row``),
    the clock each ran at (``clocks_khz``), the cores it and the rest of the machine kept busy
    (``cores``) where the system says, and what ran (``fingerprint``). The draws are numbered
    from *since*; each one's outputs are set aside as the next starts (``answers``)."""
    values = case_values(ws, case, trial_dir)
    argv = render(cfg.run.cmd, values)
    os.makedirs(values["trial.outputs"], exist_ok=True)
    rows: list[dict] = []
    clocks: list[float] = []
    load: dict = {"run": [], "others": [], "allowed": 0}
    out: dict = {"case": case.name, "cmd": shlex.join(argv), "draws": rows, "clocks_khz": clocks, "cores": load}
    for k in range(since, since + max(1, draws)):
        if k:
            _set_aside(trial_dir, case.name, k - 1)
        log = os.path.join(trial_dir, "logs", f"{case.name}.{k}.log")
        started, busy_before = time.monotonic(), busy_seconds()
        clock = _Clock()
        try:
            proc = _execute(argv, ws, log, timeout, measured=True)
        except subprocess.TimeoutExpired:
            clock.stop()
            return {**out, "status": "timeout", "log": log, "stderr_tail": tail(read_text(log)),
                    "cause": f"draw {k} ran past {timeout:.0f}s"}
        wall = getattr(proc, "wall_s", None) or time.monotonic() - started
        if (khz := clock.stop()) is not None:
            clocks.append(khz)
        text = read_text(log)
        if proc.returncode != 0:
            return {**out, "status": "crashed", "returncode": proc.returncode, "log": log,
                    "stderr_tail": tail(text), "cause": f"draw {k} exited {proc.returncode}"}
        row = draw_row(cfg, text, wall, getattr(proc, "region", None), getattr(proc, "peak_rss_kb", None),
                       getattr(proc, "peak_rss_total_kb", None))
        if row is None:
            return {**out, "status": "no_time", "log": log, "stderr_tail": tail(text),
                    "cause": f"run.time.regex found no time in draw {k}'s output"}
        out.setdefault("fingerprint", getattr(proc, "fingerprint", None))
        _note_cores(load, busy_before, busy_seconds(), getattr(proc, "cpu_s", None), wall)
        rows.append(row)
        if k == 0 and wrong is not None and (cause := wrong()):
            return {**out, "status": "check_failed", "cause": cause, "log": log}
    return {**out, "status": "ok", "log": log}


def _note_cores(load: dict, before: tuple[float, int] | None, after: tuple[float, int] | None,
                run_cpu_s: float | None, wall: float) -> None:
    """Add to *load* how many cores one draw kept busy over *wall*, and how many the rest of
    the machine did, from the busy seconds *before* and *after* it."""
    if before is None or after is None or not isinstance(run_cpu_s, float) or wall <= 0:
        return
    load["allowed"] = after[1]
    load["run"].append(round(run_cpu_s / wall, 2))
    load["others"].append(round(max(0.0, after[0] - before[0] - run_cpu_s) / wall, 2))


def printed_metrics(text: str) -> dict[str, float]:
    """The numeric metrics *text* prints, those the server computes itself dropped."""
    printed = parse_metrics_block(text)
    strip_reserved_metrics(printed)
    return {m: v for m, v in printed.items() if isinstance(v, (int, float)) and not isinstance(v, bool)}


def draw_row(cfg: BenchConfig, text: str, wall: float, region: dict | None, peak_kb: float | None,
             total_kb: float | None = None) -> dict | None:
    """One draw from its output, wall time, region and peak memory (the largest process's,
    and every process's summed, an MPI run's ranks); None without a time."""
    seconds, source = run_time(text, wall, region, cfg.run.time)
    if seconds is None:
        return None
    parts = phases_of(text, cfg.run.phases) if cfg.run.phases else {}
    return {**printed_metrics(text), **({"phases": parts} if parts else {}), "time_s": seconds, "time_from": source, "wall_s": round(wall, 6),
            **({"peak_rss_mb": round(peak_kb / 1024, 1)} if peak_kb else {}),
            **({"peak_rss_total_mb": round(total_kb / 1024, 1)} if total_kb else {}),
            **_region_metrics(region)}


def _region_metrics(region: dict | None) -> dict:
    """What the harness's marked regions measured, as the reserved ``region_*`` metrics."""
    if not region:
        return {}
    out = {"region_time_s": region["time_s"], "regions": region["count"]}
    for key, name in (("peak_kb", "region_peak_rss_mb"), ("peak_total_kb", "region_peak_rss_total_mb"),
                      ("extra_kb", "region_extra_mb")):
        if isinstance(region.get(key), (int, float)):
            out[name] = round(region[key] / 1024, 1)
    if isinstance(region.get("device_peak_mb"), (int, float)):
        out["region_peak_device_mb"] = region["device_peak_mb"]
    return out


def check_argv(ws: Workspace, cfg: BenchConfig, case: Case, trial_dir: str, reference_dir: str,
               at: str = "") -> list[str]:
    """The check command of *case*, on the outputs under *at* (a draw set aside; the trial's own
    by default)."""
    values = case_values(ws, case, trial_dir, reference_dir)
    return render(cfg.check.cmd if cfg.check else "", {**values, "trial.outputs": outputs_dir(at or trial_dir, case.name)})


def check_case(ws: Workspace, cfg: BenchConfig, case: Case, trial_dir: str, reference_dir: str,
               timeout: float, draw: int = 0, at: str = "") -> dict:
    """*case*'s check on draw *draw*, its outputs under *at*: ``status`` passed, failed, timeout or
    skipped, and the metrics it printed."""
    if cfg.check is None or not cfg.check.cmd:
        return check_row(case.name, None, "")
    argv = check_argv(ws, cfg, case, trial_dir, reference_dir, at)
    log = os.path.join(trial_dir, "logs", f"{case.name}.{draw}.check.log")
    try:
        proc = _execute(argv, ws, log, timeout, measured=False)
    except subprocess.TimeoutExpired:
        return {"case": case.name, "status": "timeout", "log": log, "metrics": {}}
    return check_row(case.name, proc.returncode, log)


def check_row(case: str, returncode: int | None, log: str) -> dict:
    """A check's record from its exit code (None: no command to run) and its log."""
    if returncode is None:
        return {"case": case, "status": "skipped", "metrics": {}}
    text = read_text(log)
    return {"case": case, "status": "passed" if returncode == 0 else "failed",
            "returncode": returncode, "log": log, "metrics": printed_metrics(text),
            **({"stderr_tail": tail(text)} if returncode else {})}


NORMS = ("l2_abs", "l2_rel", "linf_abs", "linf_rel")
# The same norms against a known answer.
KNOWN = "known_"


def field_files(root: str, raw: dict[str, str]) -> dict[str, str]:
    """``{path relative to root: raw element type}`` of the field files under *root*: ``.npy``
    and ``.npz`` (type ""), and the raw binary files *raw* names by pattern."""
    out = {}
    for d, _dirs, files in os.walk(root):
        for n in files:
            kind = next((t for pattern, t in raw.items() if fnmatch.fnmatch(n, pattern)), None)
            if kind is not None or n.endswith((".npy", ".npz")):
                out[os.path.relpath(os.path.join(d, n), root)] = kind or ""
    return dict(sorted(out.items()))


# The least relative error a float type keeps through a change of summation order, by the
# size in bytes of one real component.
_FLOAT_FLOOR = {8: 1e-10, 4: 1e-5, 2: 1e-2}


def field_precision(reference_dir: str, raw: dict[str, str]) -> float:
    """The coarsest float type among the reference's fields, as the relative error it keeps
    (``_FLOAT_FLOOR``); 0 without a float field."""
    floor = 0.0
    for case_dir in _case_dirs(reference_dir):
        for name, kind in field_files(case_dir, raw).items():
            for dt in field_dtypes(os.path.join(case_dir, name), kind):
                if dt.kind in "fc":
                    floor = max(floor, _FLOAT_FLOOR.get(dt.itemsize // (2 if dt.kind == "c" else 1), 0.0))
    return floor


def _case_dirs(base: str) -> list[str]:
    root = os.path.join(base, "outputs")
    return [os.path.join(root, d) for d in sorted(os.listdir(root))] if os.path.isdir(root) else []


def references_dir(ws: Workspace, cfg: BenchConfig) -> str:
    """Where [check] references names the known answers, relative to the workspace."""
    said = cfg.check.references.replace("{bench.dir}", ws.files) if cfg.check else ""
    return os.path.join(ws.root, os.path.expanduser(said))


def known_dir(reference_dir: str) -> str:
    """Where a campaign's reference keeps the known answers, laid out as a trial's outputs."""
    return os.path.join(reference_dir, "known")


def compare_known(run_dir: str, reference_dir: str, case: str, raw: dict[str, str]) -> dict:
    """``compare_outputs`` with the known answer of *case*, its norms named ``known_*``; {} when
    the bench has none for it."""
    got = compare_outputs(run_dir, known_dir(reference_dir), case, raw)
    return {**{KNOWN + n: got[n] for n in NORMS if n in got},
            **({"fields_missing": got["fields_missing"]} if "fields_missing" in got else {})}


def compare_outputs(run_dir: str, reference_dir: str, case: str, raw: dict[str, str]) -> dict:
    """The server's own comparison of *case*'s fields under *run_dir*, a trial's or a
    draw's (``.npz``, ``.npy`` and the raw files *raw* types), with the reference's: each norm's
    worst over the files, ``finite``, and the files missing or unreadable. {} when the
    reference holds no field."""
    ref_root, run_root = outputs_dir(reference_dir, case), outputs_dir(run_dir, case)
    names = field_files(ref_root, raw)
    if not names:
        return {}
    worst: dict[str, float] = {}
    missing, finite = [], True
    for name, kind in names.items():
        ref, got = load_field(os.path.join(ref_root, name), kind), load_field(os.path.join(run_root, name), kind)
        if ref is None or got is None:
            missing.append(name)
            continue
        finite = finite and finite_check(got)
        for key, value in field_norms(ref, got).items():
            if key in NORMS and isinstance(value, float):
                worst[key] = max(worst.get(key, 0.0), value)
    return {**worst, "finite": 1.0 if finite and not missing else 0.0,
            **({"fields_missing": missing} if missing else {})}

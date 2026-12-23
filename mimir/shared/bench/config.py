"""``bench.toml``: what a bench is (the code it may edit, how it is built, run and checked,
where it runs, its budget and its goal), read into ``BenchConfig`` or refused with every
problem at once, each with its line. ``dumps`` writes one back."""

from __future__ import annotations

import json
import os
import re
import sys
from dataclasses import dataclass, field
from typing import Any

from ..cluster.script import validate_mem, validate_target, validate_time
from .build import MAX_TIMEOUT_S, check_cmd
from .errors import BenchError
from .metrics import VALID_OPT_OPERATORS
from .workspace import Workspace, is_pattern

if sys.version_info >= (3, 11):
    import tomllib
else:  # pragma: no cover - the interpreter of the moment decides
    import tomli as tomllib

KEEP_OUTPUTS = ("best", "all", "none")
TIME_UNITS = {"s": 1.0, "ms": 1e-3, "us": 1e-6, "min": 60.0}
_PARTITION_RE = re.compile(r"[A-Za-z0-9_.,-]+")
_BUILD_ON_RE = re.compile(r"login|node|partition:[A-Za-z0-9_.,-]+")
_ENV_NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
# A raw field's element type, as NumPy spells it: byte order, kind (float, complex, signed or
# unsigned integer) and size in bytes, "<f8" for little-endian doubles.
_RAW_DTYPE_RE = re.compile(r"[<>=|]?(f(2|4|8)|c(8|16)|[iu](1|2|4|8))")
_KEY_LINE_RE = re.compile(r"\s*([A-Za-z0-9_-]+|\"[^\"]*\")\s*=")
# What a harness marks its measured region with: refused in the code a bench edits.
REGION_MARKERS = ("mimir_region", "mimir_bench_region", "MIMIR_REGION", "MIMIR_BENCH_REGION")
# The spec fields [goal] may carry beside minimize/maximize, passed on as they are.


@dataclass(frozen=True)
class Build:
    cmd: str
    cwd: str = "."
    env: dict[str, str] = field(default_factory=dict)
    timeout_s: float = 7200.0


@dataclass(frozen=True)
class TimeSource:
    """Where a run's time is read: a regex on its output, its first group in *unit*."""

    regex: str
    unit: str = "s"


@dataclass(frozen=True)
class Run:
    cmd: str
    time: TimeSource | None = None
    # The time of each part of the run, as its code prints it: groups ``name`` and ``time``.
    phases: TimeSource | None = None
    repeat: int = 0


@dataclass(frozen=True)
class Case:
    name: str
    values: dict[str, str] = field(default_factory=dict)
    # Run on the best and the start only when the campaign ends: another size, another input.
    final: bool = False


@dataclass(frozen=True)
class Check:
    cmd: str = ""
    metrics: dict[str, dict[str, Any]] = field(default_factory=dict)
    # Raw binary fields a run writes, by file name pattern, with their element type.
    raw: dict[str, str] = field(default_factory=dict)
    # A directory of known answers, <case>/<field file>, held beside the starting code's.
    references: str = ""


@dataclass(frozen=True)
class Target:
    scheduler: str = "local"
    partition: str = ""
    gpus: int = 0
    # A job's nodes and tasks, for a run its command starts on them (srun, mpirun); 0 says neither.
    nodes: int = 0
    ntasks: int = 0
    cpus_per_task: int = 0
    mem: str = ""
    constraint: str = ""
    exclusive: bool = False
    # Every trial's job runs the best by turns with it.
    pair: bool = False
    wall_time: str = ""
    build_on: str = "login"
    on_login: bool = False
    # The memory bandwidth the machine can reach, GB/s: a counters profile gives its share.
    peak_bandwidth_gbytes_per_s: float = 0.0

    @property
    def local(self) -> bool:
        return self.scheduler == "local"


@dataclass(frozen=True)
class Budget:
    max_trials: int | None = None
    max_node_hours: float | None = None


@dataclass(frozen=True)
class Goal:
    metric: str
    direction: str  # "min" or "max"
    # The other objectives, each {"metric", "goal", "tolerance"?}: a trial better on the
    # primary and worse on one past its tolerance is a tradeoff.
    also: tuple[dict, ...] = ()
    # The best value the metric can reach, as far as a model of the machine tells.
    bound: float | None = None


@dataclass(frozen=True)
class BenchConfig:
    name: str
    code_paths: tuple[str, ...]
    run: Run
    goal: Goal
    build: Build | None = None
    cases: tuple[Case, ...] = ()
    check: Check | None = None
    target: Target = field(default_factory=Target)
    budget: Budget = field(default_factory=Budget)
    keep_outputs: str = "best"


def _key_lines(text: str) -> dict[str, int]:
    """Where each key is first written: ``{"run.time": 12, "cases[1].param": 20}``."""
    out: dict[str, int] = {}
    table = ""
    counts: dict[str, int] = {}
    for number, line in enumerate(text.splitlines(), 1):
        stripped = line.split("#", 1)[0].strip()
        if stripped.startswith("[["):
            name = stripped.strip("[] ")
            counts[name] = counts.get(name, -1) + 1
            table = f"{name}[{counts[name]}]"
            out.setdefault(table, number)
        elif stripped.startswith("["):
            table = stripped.strip("[] ")
            out.setdefault(table, number)
        elif m := _KEY_LINE_RE.match(stripped):
            key = m.group(1).strip('"')
            out.setdefault(f"{table}.{key}" if table else key, number)
    return out


class _Reader:
    """Reads one parsed document, keeping every problem with its line."""

    def __init__(self, text: str, source: str) -> None:
        self.lines = _key_lines(text)
        self.source = source
        self.problems: list[str] = []

    def problem(self, path: str, message: str) -> None:
        probe = path
        while probe and probe not in self.lines:
            probe = probe.rpartition(".")[0]
        line = self.lines.get(probe)
        self.problems.append(f"{self.source}:{line}: {path}: {message}" if line else f"{self.source}: {path}: {message}")

    def table(self, data: dict, path: str, known: tuple[str, ...]) -> dict:
        for key in data:
            if key not in known:
                self.problem(f"{path}.{key}" if path else key, f"unknown key; {path or 'the top level'} takes {', '.join(known)}")
        return data

    def get(self, data: dict, path: str, key: str, kind: type | tuple[type, ...], default: Any = None,
            required: bool = False) -> Any:
        where = f"{path}.{key}" if path else key
        if key not in data:
            if required:
                self.problem(where, "is required")
            return default
        value = data[key]
        kinds = kind if isinstance(kind, tuple) else (kind,)
        if isinstance(value, bool) and bool not in kinds:
            ok = False
        else:
            ok = isinstance(value, kinds)
        if not ok:
            names = " or ".join({str: "a string", int: "an integer", float: "a number", bool: "true or false",
                                 list: "a list", dict: "a table"}.get(k, k.__name__) for k in kinds)
            self.problem(where, f"is {names}, not {type(value).__name__} {value!r}")
            return default
        return value

    def strings(self, data: dict, path: str, key: str, required: bool = False) -> list[str]:
        values = self.get(data, path, key, list, [], required)
        if any(not isinstance(v, str) or not v.strip() for v in values):
            self.problem(f"{path}.{key}", "is a list of non-empty strings")
            return []
        return values


def _build(r: _Reader, data: dict) -> Build | None:
    raw = r.get(data, "", "build", dict)
    if raw is None:
        return None
    r.table(raw, "build", ("cmd", "cwd", "env", "timeout_s"))
    env = r.get(raw, "build", "env", dict, {})
    for k, v in env.items():
        if not _ENV_NAME_RE.fullmatch(k) or not isinstance(v, str):
            r.problem(f"build.env.{k}", "a variable name with a string value")
    timeout = r.get(raw, "build", "timeout_s", (int, float), 7200.0)
    if not 0 < timeout <= MAX_TIMEOUT_S:
        r.problem("build.timeout_s", f"is a positive number of seconds, at most {MAX_TIMEOUT_S:.0f}")
    cmd = r.get(raw, "build", "cmd", str, "", required=True)
    if cmd and (bad := check_cmd(cmd)):
        r.problem("build.cmd", bad)
    return Build(cmd=cmd, cwd=r.get(raw, "build", "cwd", str, "."),
                 env=dict(env), timeout_s=float(timeout))


def _time_source(r: _Reader, run: dict, key: str, groups: tuple[str, ...], needs: str) -> TimeSource | None:
    """``run.<key>``, its regex holding a group, and the named *groups*, as *needs* tells."""
    path = f"run.{key}"
    if (t := r.get(run, "run", key, dict)) is None:
        return None
    r.table(t, path, ("regex", "unit"))
    regex, unit = r.get(t, path, "regex", str, "", required=True), r.get(t, path, "unit", str, "s")
    try:
        compiled = re.compile(regex)
        if compiled.groups < 1 or not set(groups) <= set(compiled.groupindex):
            r.problem(f"{path}.regex", needs)
    except re.error as exc:
        r.problem(f"{path}.regex", f"is not a regular expression: {exc}")
    if unit not in TIME_UNITS:
        r.problem(f"{path}.unit", f"is one of {', '.join(TIME_UNITS)}")
    return TimeSource(regex, unit)


def _run(r: _Reader, data: dict) -> Run:
    raw = r.get(data, "", "run", dict, {}, required=True)
    r.table(raw, "run", ("cmd", "time", "phases", "repeat"))
    time = _time_source(r, raw, "time", (), "needs one group, the number: 'Time:\\s+([0-9.eE+-]+)'")
    phases = _time_source(r, raw, "phases", ("name", "time"),
                          "needs two named groups: '(?P<name>\\w+) took (?P<time>[0-9.eE+-]+)'")
    repeat = r.get(raw, "run", "repeat", int, 0)
    if repeat < 0:
        r.problem("run.repeat", "is 0 (decided from the metric's noise) or more")
    return Run(cmd=r.get(raw, "run", "cmd", str, "", required=True), time=time, phases=phases, repeat=repeat)


def _cases(r: _Reader, data: dict) -> tuple[Case, ...]:
    out = []
    seen = set()
    for i, raw in enumerate(r.get(data, "", "cases", list, [])):
        path = f"cases[{i}]"
        if not isinstance(raw, dict):
            r.problem(path, "is a table: [[cases]] name = ...")
            continue
        name = r.get(raw, path, "name", str, "", required=True)
        if name in seen:
            r.problem(f"{path}.name", f"{name!r} names another case too")
        seen.add(name)
        if os.path.isabs(name) or ".." in name.split("/"):
            r.problem(f"{path}.name", "names the directory its outputs go to, under the trial's")
        values = {}
        for k, v in raw.items():
            if k == "name" or (k == "final" and isinstance(v, bool)):
                continue
            if not isinstance(v, (str, int, float)) or isinstance(v, bool):
                r.problem(f"{path}.{k}", "a case's values are strings or numbers, used as {case.<key>}")
            else:
                values[k] = str(v)
        out.append(Case(name, values, raw.get("final") is True))
    return tuple(out)


def _check(r: _Reader, data: dict) -> Check | None:
    raw = r.get(data, "", "check", dict)
    if raw is None:
        return None
    r.table(raw, "check", ("cmd", "metrics", "raw", "references"))
    metrics = r.get(raw, "check", "metrics", dict, {})
    bounds = set(VALID_OPT_OPERATORS) | {"of_baseline", "precision_floor"}
    for metric, rule in metrics.items():
        path = f"check.metrics.{metric}"
        if not isinstance(rule, dict) or not rule:
            r.problem(path, "is a table of bounds: { lte = 1e-5 }")
            continue
        for k, v in rule.items():
            if k not in bounds:
                r.problem(f"{path}.{k}", f"unknown bound; one of {', '.join(sorted(bounds))}")
            elif k == "precision_floor" and not isinstance(v, bool):
                r.problem(f"{path}.{k}", "is true or false")
            elif k != "precision_floor" and (isinstance(v, bool) or not isinstance(v, (int, float))):
                r.problem(f"{path}.{k}", "is a number")
    fields = r.get(raw, "check", "raw", dict, {})
    for pattern, dtype in fields.items():
        if not isinstance(dtype, str) or not _RAW_DTYPE_RE.fullmatch(dtype):
            r.problem(f"check.raw.{pattern}", "is an element type as NumPy spells it: \"<f8\", \"f4\", \"<c16\", \"i4\"")
    return Check(cmd=r.get(raw, "check", "cmd", str, ""), metrics=dict(metrics), raw=dict(fields),
                 references=r.get(raw, "check", "references", str, ""))


def _target(r: _Reader, data: dict) -> Target:
    raw = r.get(data, "", "target", dict, {})
    r.table(raw, "target", tuple(Target.__dataclass_fields__))
    t = Target(
        scheduler=r.get(raw, "target", "scheduler", str, "local"),
        partition=r.get(raw, "target", "partition", str, ""),
        gpus=r.get(raw, "target", "gpus", int, 0),
        nodes=r.get(raw, "target", "nodes", int, 0),
        ntasks=r.get(raw, "target", "ntasks", int, 0),
        cpus_per_task=r.get(raw, "target", "cpus_per_task", int, 0),
        mem=r.get(raw, "target", "mem", str, ""),
        constraint=r.get(raw, "target", "constraint", str, ""),
        exclusive=r.get(raw, "target", "exclusive", bool, False),
        pair=r.get(raw, "target", "pair", bool, False),
        wall_time=r.get(raw, "target", "wall_time", str, ""),
        build_on=r.get(raw, "target", "build_on", str, "login"),
        on_login=r.get(raw, "target", "on_login", bool, False),
        peak_bandwidth_gbytes_per_s=float(r.get(raw, "target", "peak_bandwidth_gbytes_per_s", (int, float), 0.0)),
    )
    if t.partition and not _PARTITION_RE.fullmatch(t.partition):
        r.problem("target.partition", f"{t.partition!r} is not a partition or queue name")
    if min(t.gpus, t.cpus_per_task, t.nodes, t.ntasks) < 0:
        r.problem("target", "gpus, cpus_per_task, nodes and ntasks are 0 or more")
    if t.nodes > 1 and t.ntasks < t.nodes:
        r.problem("target.ntasks", f"is {t.nodes} or more, a task a node at least")
    if t.local and (t.nodes or t.ntasks or t.pair):
        r.problem("target", "nodes, ntasks and pair are a job's: give the scheduler, or run mpirun from run.cmd here")
    if t.peak_bandwidth_gbytes_per_s < 0:
        r.problem("target.peak_bandwidth_gbytes_per_s", "is 0 or more")
    if t.mem and not validate_mem(t.mem):
        r.problem("target.mem", "is a size with its unit: '32G', '64000M'")
    if t.wall_time and not validate_time(t.wall_time):
        r.problem("target.wall_time", "is HH:MM:SS or D-HH:MM:SS")
    if bad := validate_target(constraint=t.constraint):
        r.problem("target.constraint", bad)
    if not _BUILD_ON_RE.fullmatch(t.build_on):
        r.problem("target.build_on", "is login, node or partition:<name>")
    if not t.local and not t.partition:
        r.problem("target.partition", "is required with a scheduler")
    return t


def _budget(r: _Reader, data: dict) -> Budget:
    raw = r.get(data, "", "budget", dict, {})
    r.table(raw, "budget", ("max_trials", "max_node_hours"))
    trials = r.get(raw, "budget", "max_trials", int)
    hours = r.get(raw, "budget", "max_node_hours", (int, float))
    if (trials is not None and trials < 1) or (hours is not None and hours <= 0):
        r.problem("budget", "max_trials and max_node_hours are positive")
    return Budget(trials, None if hours is None else float(hours))


def _goal(r: _Reader, data: dict) -> Goal:
    raw = r.get(data, "", "goal", dict, {}, required=True)
    r.table(raw, "goal", ("minimize", "maximize", "also", "bound"))
    lo, hi = r.get(raw, "goal", "minimize", str), r.get(raw, "goal", "maximize", str)
    if bool(lo) == bool(hi):
        r.problem("goal", "names one metric: minimize = \"time_s\" or maximize = \"<metric>\"")
    also = []
    for i, o in enumerate(r.get(raw, "goal", "also", list, [])):
        tol = o.get("tolerance", 0.0) if isinstance(o, dict) else None
        if (not isinstance(o, dict) or set(o) - {"metric", "goal", "tolerance"} or not isinstance(o.get("metric"), str)
                or o.get("goal", "min") not in ("min", "max") or not isinstance(tol, (int, float)) or tol < 0):
            r.problem(f"goal.also.{i}", "is {metric = \"<name>\", goal = \"min\" | \"max\", tolerance = <share, 0.1 for 10 %>}")
            continue
        also.append({"metric": o["metric"], "goal": o.get("goal", "min"), "tolerance": float(tol)})
    bound = r.get(raw, "goal", "bound", (int, float))
    if bound is not None and bound <= 0:
        r.problem("goal.bound", "is positive: the best value the metric can reach")
    return Goal(metric=lo or hi or "", direction="min" if lo else "max", also=tuple(also),
                bound=None if bound is None else float(bound))


def parse(text: str, source: str = "bench.toml") -> BenchConfig:
    """*text* as a ``BenchConfig``; ``BenchError`` lists every problem, each with its line."""
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise BenchError(f"{source}: {exc}", hint="Fix the TOML syntax at that line.") from exc
    r = _Reader(text, source)
    r.table(data, "", ("name", "keep_outputs", "code", "build", "run", "cases", "check", "target", "budget", "goal"))
    name = r.get(data, "", "name", str, "", required=True)
    code = r.get(data, "", "code", dict, {}, required=True)
    r.table(code, "code", ("paths",))
    paths = r.strings(code, "code", "paths", required=True)
    if "code" in data and "paths" in code and not paths:
        r.problem("code.paths", "names at least one file, directory or glob")
    keep = r.get(data, "", "keep_outputs", str, "best")
    if keep not in KEEP_OUTPUTS:
        r.problem("keep_outputs", f"is one of {', '.join(KEEP_OUTPUTS)}")
    cfg = BenchConfig(name=name, code_paths=tuple(paths), build=_build(r, data), run=_run(r, data),
                      cases=_cases(r, data), check=_check(r, data), target=_target(r, data),
                      budget=_budget(r, data), goal=_goal(r, data), keep_outputs=keep)
    if r.problems:
        raise BenchError("; ".join(r.problems),
                         hint="Each problem names its line in bench.toml; fix them all and write it again.")
    return cfg


def load(path: str) -> BenchConfig:
    try:
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
    except OSError as exc:
        raise BenchError(f"cannot read {path}: {exc}") from exc
    return parse(text, path)


def check_workspace(cfg: BenchConfig, ws: Workspace, harness: str = "") -> list[str]:
    """What the configuration asks of the workspace and does not find there: every
    code.paths entry present (a glob may match nothing yet), none inside the harness
    directory *harness*, none holding a region marker."""
    problems = []
    for entry in cfg.code_paths:
        try:
            rel = ws.entry(entry)
        except BenchError as exc:
            problems.append(f"code.paths: {exc}")
            continue
        if not is_pattern(rel) and not ws.expand([rel]):
            problems.append(f"code.paths: {entry} is not in the workspace {ws.root}")
    files = ws.expand(list(cfg.code_paths)) if not problems else []
    for rel in files:
        if harness and (ws.path(rel) + "/").startswith(harness.rstrip("/") + "/"):
            problems.append(f"code.paths: {rel} is part of the harness; a bench never edits what measures it")
        try:
            with open(ws.path(rel), encoding="utf-8", errors="replace") as fh:
                text = fh.read()
        except OSError:
            continue
        if marker := next((m for m in REGION_MARKERS if m in text), None):
            problems.append(f"code.paths: {rel} uses {marker}; a measured region is marked in the harness, "
                            "never in the code the bench edits")
    return problems


def _value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, list):
        return "[" + ", ".join(_value(v) for v in value) + "]"
    if isinstance(value, dict):
        return "{ " + ", ".join(f"{_key(k)} = {_value(v)}" for k, v in value.items()) + " }"
    raise BenchError(f"cannot write {value!r} in TOML")


def _key(key: str) -> str:
    return key if re.fullmatch(r"[A-Za-z0-9_-]+", key) else json.dumps(key)


def dumps(data: dict[str, Any]) -> str:
    """*data* as TOML: its scalars, then a ``[table]`` per mapping (nested mappings inline)
    and a ``[[table]]`` per element of a list of mappings."""
    head, tables = [], []
    for key, value in data.items():
        if isinstance(value, dict):
            tables.append(f"\n[{_key(key)}]\n" + "".join(f"{_key(k)} = {_value(v)}\n" for k, v in value.items()))
        elif isinstance(value, list) and value and all(isinstance(v, dict) for v in value):
            tables.extend(f"\n[[{_key(key)}]]\n" + "".join(f"{_key(k)} = {_value(x)}\n" for k, x in v.items())
                          for v in value)
        else:
            head.append(f"{_key(key)} = {_value(value)}\n")
    return "".join(head) + "".join(tables)

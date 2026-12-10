"""What a proxy store (a tree's ``proxy_bench/``) becomes as benches: each registered proxy
drafted as ``bench.toml``'s fields (its registration, its suite's cases, its session's
code, repeat, goal and constraints), with what has no bench equivalent said; its sessions'
records copied into the bench's ``lab/history``; and the line MIMIR once added to the
repository's ``info/exclude`` dropped once the directory is gone. Read from the files as
the proxy server wrote them."""

from __future__ import annotations

import os
import re
import shutil

from ..atomic import read_json
from ..git_project import git
from ..paths.work_root import PROXY_STORE_DIRNAME
from .errors import BenchError
from .metrics import VALID_OPT_OPERATORS
from .store import BenchStore, name_problem, tree_bytes

# What MIMIR wrote beside the pattern it added to info/exclude.
_EXCLUDE_MARK = "# MIMIR's proxy store: kept out of the project's commits"
_OUTPUT_EXT = {"npz": "npz", "raw_float64": "dat"}
_HISTORY_FILES = ("opt_config.json", "ledger.jsonl", "best.json", "spec_history.jsonl", "merge.json")


def proxy_store(path: str) -> str:
    """The proxy store *path* names: the directory itself, or its tree's ``proxy_bench/``."""
    path = os.path.realpath(os.path.expanduser(path))
    for candidate in (path, os.path.join(path, PROXY_STORE_DIRNAME)):
        if os.path.isfile(os.path.join(candidate, "registry.json")):
            return candidate
    raise BenchError(f"no proxy store at {path}", hint=f"Name a {PROXY_STORE_DIRNAME}/ directory or the tree holding one.")


def _rel(root: str, path: str) -> str:
    """*path* relative to *root* when inside it, else as given."""
    if not path:
        return ""
    full = os.path.realpath(os.path.join(root, os.path.expanduser(path)))
    rel = os.path.relpath(full, root)
    return path if rel == ".." or rel.startswith(".." + os.sep) else rel


def _suite_for(store_dir: str, proxy: str, named: str) -> tuple[str, list[dict]]:
    """The suite the session measured (*named*), else the first holding a case of *proxy*."""
    sdir = os.path.join(store_dir, "suites")
    names = ([named] if named else []) + (sorted(os.listdir(sdir)) if os.path.isdir(sdir) else [])
    for name in names:
        suite = read_json(os.path.join(sdir, name, "suite.json"), {}) or {}
        cases = [c for c in suite.get("cases") or [] if isinstance(c, dict) and c.get("proxy_name") in (proxy, None)]
        if cases:
            return name, cases
    return "", []


def _cases(cases: list[dict]) -> list[dict]:
    """A suite's cases as ``[[cases]]``: one per case and sweep point, its overrides and
    extra parameters as the case's values."""
    out: list[dict] = []
    for case in cases:
        sweeps = [s for s in case.get("param_sweeps") or [{}] if isinstance(s, dict)] or [{}]
        for k, sweep in enumerate(sweeps):
            name = str(case.get("case_id") or f"case{len(out)}") + (f"-{k + 1}" if len(sweeps) > 1 else "")
            values = {str(key): v if isinstance(v, (int, float)) and not isinstance(v, bool) else str(v)
                      for key, v in sweep.items()}
            if case.get("extra_params"):
                values["extra_params"] = str(case["extra_params"])
            out.append({"name": re.sub(r"[^A-Za-z0-9_.-]", "-", name), **values})
    return out


def fields_of(root: str, store_dir: str, proxy: str) -> tuple[dict, list[str]]:
    """Proxy *proxy* of *store_dir* (measuring *root*) as bench fields, and what did not
    translate, each said with what to do instead."""
    entry = (read_json(os.path.join(store_dir, "registry.json"), {}) or {}).get(proxy)
    if not isinstance(entry, dict):
        raise BenchError(f"no proxy {proxy!r} in {store_dir}")
    cfg = read_json(os.path.join(store_dir, "opt_runs", proxy, "opt_config.json"), {}) or {}
    notes: list[str] = []
    fields: dict = {"name": proxy if not name_problem("", proxy) else re.sub(r"[^A-Za-z0-9_.-]", "-", proxy)[:64]}

    paths = [_rel(root, p) for p in cfg.get("optimize_paths") or []]
    if not paths:
        notes.append("code.paths: no optimisation session names the code; list the files a trial may change")
    fields["code"] = {"paths": paths}

    if (build_cmd := str(entry.get("build_cmd") or "").strip()):
        build: dict = {"cmd": build_cmd}
        if entry.get("build_cwd"):
            build["cwd"] = _rel(root, str(entry["build_cwd"]))
        if isinstance(entry.get("build_env"), dict) and entry["build_env"]:
            build["env"] = {str(k): str(v) for k, v in entry["build_env"].items()}
        if entry.get("build_timeout_s"):
            build["timeout_s"] = float(entry["build_timeout_s"])
        fields["build"] = build
    if entry.get("build_partition"):
        notes.append(f"the build went to partition {entry['build_partition']}: with [target] on a scheduler, "
                     f"build_on = 'partition:{entry['build_partition']}'")

    suite, raw_cases = _suite_for(store_dir, proxy, str(cfg.get("benchmark_name") or ""))
    cases = _cases(raw_cases)
    keys = {k for c in cases for k in c if k != "name"}
    ext = _OUTPUT_EXT.get(str(entry.get("output_format") or "npz"), "")
    cmd = str(entry.get("run_cmd_template") or "")
    cmd = cmd.replace("{executable}", _rel(root, str(entry.get("executable_path") or "")))
    cmd = cmd.replace("{output_file}", f"{{trial.outputs}}/output.{ext}" if ext else "{trial.outputs}/output")
    cmd = cmd.replace("{extra_params}", "{case.extra_params}" if "extra_params" in keys else "")
    if "{param_file}" in cmd:
        fixed = _rel(root, str(entry.get("param_file_path") or ""))
        cmd = cmd.replace("{param_file}", fixed)
        notes.append("the proxy rendered a parameter file from a template each run: "
                     + (f"the bench runs {fixed} as it is on disk" if fixed else
                        "keep the file in the workspace and name it in run.cmd, its values as {case.<key>}"))
    for key in keys:
        cmd = cmd.replace("{" + key + "}", "{case." + key + "}")
    fields["run"] = {"cmd": " ".join(cmd.split()), "repeat": max(3, int(cfg.get("repeat") or 0))}
    if entry.get("output_format") == "raw_float64":
        notes.append("a raw float64 output is not compared with the reference: write the fields as .npy or .npz")
    if cases:
        fields["cases"] = cases
    else:
        notes.append("no suite case names this proxy: the bench runs one case, the command as it stands")
    if suite:
        notes.append(f"the cases come from suite {suite}; its references are measured again as the baseline's outputs")

    metrics: dict = {}
    for req in cfg.get("requirements") or []:
        if not isinstance(req, dict) or req.get("operator") not in VALID_OPT_OPERATORS:
            continue
        bound = metrics.setdefault(str(req["metric"]), {})
        if req.get("threshold") is not None:
            bound[req["operator"]] = req["threshold"]
        if req.get("of_baseline") is not None:
            bound["of_baseline"] = req["of_baseline"]
    if metrics:
        fields["check"] = {"metrics": metrics}
    metric = str(cfg.get("primary_metric") or "time_s")
    fields["goal"] = {"maximize" if cfg.get("primary_goal") == "max" else "minimize": metric}
    if cfg.get("proxy_source_path"):
        notes.append(f"the harness {_rel(root, str(cfg['proxy_source_path']))} stays as the run command runs it; "
                     "its marked region is the time unless run.time names the solver's own timer")
    return fields, notes


def drafts(path: str) -> dict:
    """Every proxy of the store *path* as its draft, with its sessions' runs and the store's size."""
    store_dir = proxy_store(path)
    root = os.path.dirname(store_dir)
    registry = read_json(os.path.join(store_dir, "registry.json"), {}) or {}
    out = []
    for proxy in sorted(registry):
        try:
            fields, notes = fields_of(root, store_dir, proxy)
        except BenchError as exc:
            out.append({"proxy": proxy, "error": exc.cause})
            continue
        runs = 0
        try:
            with open(os.path.join(store_dir, "opt_runs", proxy, "ledger.jsonl"), encoding="utf-8") as fh:
                runs = sum(1 for line in fh if line.strip())
        except OSError:
            pass
        out.append({"proxy": proxy, "bench": fields["name"], "fields": fields, "untranslated": notes,
                    "session_runs": runs})
    return {"store": store_dir, "root": root, "bytes": tree_bytes(store_dir), "proxies": out}


def import_history(store: BenchStore, name: str, path: str, proxy: str) -> list[str]:
    """Copy proxy *proxy*'s session records (and the steps frozen at its cleans) into the
    bench *name*'s ``lab/history/``; the files copied."""
    store_dir = proxy_store(path)
    dest = os.path.join(store.lab(name), "history", proxy)
    copied = []
    session = os.path.join(store_dir, "opt_runs", proxy)
    frozen = os.path.join(store_dir, "history")
    sources = [os.path.join(session, f) for f in _HISTORY_FILES]
    sources += [os.path.join(frozen, f) for f in (sorted(os.listdir(frozen)) if os.path.isdir(frozen) else [])
                if f.startswith(f"{proxy}@")]
    for src in sources:
        if os.path.isfile(src):
            os.makedirs(dest, exist_ok=True)
            shutil.copy2(src, os.path.join(dest, os.path.basename(src)))
            copied.append(os.path.basename(src))
    return copied


def forget_exclude(root: str) -> bool:
    """Drop the line MIMIR added to the repository's ``info/exclude`` for a proxy store,
    once that directory is gone; whether one was dropped."""
    ok, top = git(["rev-parse", "--show-toplevel"], root)
    ok_where, where = git(["rev-parse", "--git-path", "info/exclude"], root) if ok else (False, "")
    if not ok_where:
        return False
    exclude = os.path.join(top, where)
    try:
        with open(exclude, encoding="utf-8") as fh:
            lines = fh.read().splitlines()
    except OSError:
        return False
    kept, dropped, i = [], False, 0
    while i < len(lines):
        if lines[i] == _EXCLUDE_MARK and i + 1 < len(lines):
            pattern = lines[i + 1]
            if not os.path.exists(os.path.join(top, pattern.strip("/"))):
                dropped, i = True, i + 2
                continue
        kept.append(lines[i])
        i += 1
    if dropped:
        with open(exclude, "w", encoding="utf-8") as fh:
            fh.write("\n".join(kept) + ("\n" if kept else ""))
    return dropped

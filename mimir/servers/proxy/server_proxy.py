"""MCP Proxy Server: registration, benchmarking and iterative optimization of proxy codes.

Read-only ``proxy_get``, ``proxy_runs``, ``proxy_eval_status``; confirmed ``proxy_manage``,
``proxy_exec``, ``proxy_eval``; cluster ``proxy_cluster``. Templates, the metrics block,
storage and the ratchet flow are in docs/SERVERS_DETAILED.md, "proxy".
"""

from __future__ import annotations

import functools
import inspect
import json
import re
import threading
from typing import Annotated

from pydantic import Field


from mcp.server.fastmcp import FastMCP
from ...shared.capabilities import (
    tool_caps,
    CODE_EXEC,
    PLAN_BLOCKED,
    CLUSTER_SUBMIT,
    BACKGROUNDABLE,
    DIVERTIBLE,
    IRREVERSIBLE,
    RECOVERABLE,
    PANEL_REPORT,
    CODE_MAP_MOVES,
    CODE_MAP_STEPS,
)
from ...shared.responses import err, ok
from ._lib.execute import DEFAULT_MAX_OUTPUT_MB, REF_RUN_TIMEOUT
from ._lib.store import Store
from ._lib.procs import validate_batch_args, validate_batch_comment, validate_batch_token
from ...shared.cluster.script import validate_target
from ._ops import (
    batch,
    efficiency,
    eval_ceiling,
    fork as fork_ops,
    eval_observe,
    eval_profile,
    eval_runs,
    eval_session,
    exec_jobs,
    merge,
    panel,
    references,
    registry,
    requests_ops,
    runs,
    scaffold as scaffold_ops,
    suites,
)
from ._ops._eval_ratchet import judge_run
from ._ops.code_map import tab as code_map_tab

mcp = FastMCP(
    "ProxyServer",
    debug=False,
    log_level="ERROR",
)


ROOT_DOC = ("The directory the proxy lives in: the tree it measures, with its proxy_bench/ "
            "as its store. Empty: this workspace. Any directory works, from any session: "
            "a proxy is where it lives, not where the agent is.")

# A call a reply proposes ("proxy_eval(op='run', confirm=True)"), and what it may lack.
_PROPOSED = re.compile(r"\b(proxy_[a-z_]+)\((?:op='([a-z_]+)')?")
_SAID = ("next_step", "hint", "recommendation", "note")


def _address(text: str, name: str, root: str) -> str:
    """*text* with every proxy call it proposes addressed: the proxy's *name* where the
    op takes it, *root* where the proxy lives outside this workspace."""
    def fill(m: re.Match) -> str:
        tool, op = m.group(1), m.group(2) or ""
        end = text.find(")", m.end())
        rest = text[m.end(): end if end >= 0 else len(text)]
        add = []
        if (name and "proxy_name=" not in rest and op != "reset_to_request"
                and (tool in ("proxy_eval", "proxy_eval_status") or (tool, op) == ("proxy_cluster", "eval"))):
            add.append(f"proxy_name={name!r}")
        if root and "root=" not in rest:
            add.append(f"root={root!r}")
        if not add:
            return m.group(0)
        said = ", ".join(add)
        return m.group(0) + (f", {said}" if op else said + (", " if rest.strip() else ""))
    return _PROPOSED.sub(fill, text)


def _addressed(name_arg: str | None = "proxy_name"):
    """A tool whose replies propose calls addressed to the proxy it was asked about (the
    *name_arg* argument): the model follows them as they are."""
    def wrap(fn):
        sig = inspect.signature(fn)

        def address(res, args: tuple, kwargs: dict):
            if not isinstance(res, dict):
                return res
            bound = sig.bind_partial(*args, **kwargs).arguments
            st = Store.at(bound.get("root") or "")
            root = st.root if st.elsewhere() else ""
            name = (bound.get(name_arg) or "") if name_arg else ""
            if not (name or root):
                return res
            return {k: _address(v, name, root) if k in _SAID and isinstance(v, str) else v
                    for k, v in res.items()}

        if inspect.iscoroutinefunction(fn):
            @functools.wraps(fn)
            async def run(*args, **kwargs):
                return address(await fn(*args, **kwargs), args, kwargs)
        else:
            @functools.wraps(fn)
            def run(*args, **kwargs):
                return address(fn(*args, **kwargs), args, kwargs)
        return run
    return wrap


def _unknown_op(op: str, valid_ops: tuple[str, ...]) -> dict:
    hint = f"Use one of: {', '.join(valid_ops)}."
    # The 7 tools share op vocabularies, so a misrouted op is common. When it is
    # valid on another proxy tool, name that tool instead of just "Unknown op".
    owners = _OP_OWNERS.get(op, ())
    this_tool = _TOOL_BY_OPS.get(valid_ops)
    others = [t for t in owners if t != this_tool]
    if others:
        hint += (f" Note: op '{op}' belongs to {' / '.join(others)}"
                 + (f", not {this_tool}" if this_tool else "") + ".")
    return err(f"Unknown op '{op}'.", hint=hint)


def _missing_args(op: str, **required) -> dict | None:
    """Return an err() naming the empty required args for *op*, or None."""
    missing = [k for k, v in required.items() if not v]
    if missing:
        owners = [t for t in _OP_OWNERS.get(op, ()) if t in _MANUALS]
        detail = (f" proxy_get(op='help', name='{owners[0]}') details each one."
                  if len(owners) == 1 else "")
        return err(f"op '{op}' requires: {', '.join(missing)}.",
                   hint="See the ops table in the tool description for per-op required args."
                        + detail)
    return None


# ── read-only tools ───────────────────────────────────────────────────────────

_GET_OPS = ("proxies", "proxy", "references", "suites", "suite", "report", "help")


@mcp.tool(**tool_caps(kind="proxy", label="Proxy info: {op}"))
@_addressed(None)
def proxy_get(
    op: Annotated[str, Field(
        description="Which operation to perform. Required — it selects everything else, and the parameters each one needs.",
        json_schema_extra={"enum": list(_GET_OPS)},
    )],
    name: str = "", run_timestamp: str = "",
    root: Annotated[str, Field(description=ROOT_DOC)] = "",
) -> dict:
    """Inspect registered proxies, references, benchmark suites, and reports.

    Operations (set ``op``):
      proxies     -> list all registered proxies
      proxy       -> full registration + readme + last-5-runs (requires: name)
      references  -> list sealed reference datasets
      suites      -> list benchmark suite definitions
      suite       -> suite definition + validation status (requires: name)
      report      -> aggregated results table of a suite run (requires: name;
                     run_timestamp optional, defaults to the latest run)
      help        -> a proxy tool's reference in full: every operation and parameter
                     (requires: name, the tool's name)

    Args:
        name: Proxy name (op='proxy'), suite name (op='suite'/'report') or tool name (op='help').
        run_timestamp: For 'report': timestamp tag of the suite run to show.
    """
    st = Store.at(root)
    if op == "proxies":
        return registry.list_proxies(st)
    if op == "proxy":
        return _missing_args(op, name=name) or registry.inspect_proxy(st, name)
    if op == "references":
        return references.list_references(st)
    if op == "suites":
        return suites.list_suites(st)
    if op == "suite":
        return _missing_args(op, name=name) or suites.inspect_suite(st, name)
    if op == "report":
        return _missing_args(op, name=name) or suites.report(st, name, run_timestamp)
    if op == "help":
        return _missing_args(op, name=name) or _manual(name)
    return _unknown_op(op, _GET_OPS)


def _manual(tool: str) -> dict:
    """*tool*'s reference in full, for proxy_get(op='help')."""
    manual = _MANUALS.get(tool.strip())
    if manual is None:
        return err(f"No reference for '{tool}'.",
                   hint=f"Available: {', '.join(sorted(_MANUALS))}; the other tools' "
                        "descriptions are complete.")
    return ok({"tool": tool.strip(), "reference": manual})


_RUNS_OPS = ("list", "status", "logs", "diff", "compare", "aggregate")


@mcp.tool(**tool_caps(kind="proxy", label="Proxy runs: {op}"))
@_addressed()
def proxy_runs(
    op: Annotated[str, Field(
        description="Which operation to perform (default 'list'). It selects everything else, and the parameters each one needs.",
        json_schema_extra={"enum": list(_RUNS_OPS)},
    )] = 'list',
    proxy_name: str = "",
    run_id: str = "",
    run_a: str = "",
    run_b: str = "",
    reference_name: str = "",
    tail: int = 100,
    run_ids: list[str] | None = None,
    metrics: list[str] | None = None,
    root: Annotated[str, Field(description=ROOT_DOC)] = "",
) -> dict:
    """Monitor and analyze proxy run history (read-only).

    Operations (set ``op``):
      list      -> run history, newest first (proxy_name optional filter)
      status    -> state of one run ('pending'|'running'|'done'|'crashed') with
                   progress and metrics when it has them (requires: run_id)
      logs      -> last `tail` lines of a run's stdout log (requires: run_id)
      diff      -> config + metric diff between two runs (run_a/run_b default
                   to the two newest runs)
      compare   -> field-difference norms of a completed run vs a reference
                   (requires: run_id, reference_name)
      aggregate -> comparison table across arbitrary completed runs (requires:
                   run_ids; `metrics` adds extra columns; reference_name
                   computes missing field comparisons)

    Args:
        proxy_name: For 'list': restrict to one proxy's runs.
        run_id: Run ID (e.g. 'my_proxy/20250101T120000Z') or absolute path.
            Required for 'status' and 'logs'.
        run_a, run_b: For 'diff': run IDs or absolute paths. For 'patch': the run, and
            optionally the run to compare it with.
        reference_name: Reference dataset name for 'compare'/'aggregate'.
        tail: For 'logs': number of lines from the end (default 100).
        run_ids: For 'aggregate': list of run IDs or absolute paths.
        metrics: For 'aggregate': extra scalar metric columns.
    """
    st = Store.at(root)
    if op == "list":
        return runs.list_runs(st, proxy_name)
    if op == "status":
        return _missing_args(op, run_id=run_id) or runs.run_status(st, run_id)
    if op == "logs":
        return _missing_args(op, run_id=run_id) or runs.run_logs(st, run_id, tail)
    if op == "diff":
        return runs.runs_diff(st, run_a, run_b)
    if op == "compare":
        return (_missing_args(op, run_id=run_id, reference_name=reference_name)
                or runs.compare(st, run_id, reference_name))
    if op == "aggregate":
        return _missing_args(op, run_ids=run_ids) or runs.aggregate(st, run_ids or [], metrics, reference_name)
    return _unknown_op(op, _RUNS_OPS)


# What this server itself saw of a run, for the client's run ledger. `state` comes from
# the run dir (crashed = the process died), `feasible` from evaluating the session's
# requirements against measured metrics. Deliberately no "passed" condition: a floor
# only ever withholds credit, and a ratchet `reject` — measured fine, just no better
# than the incumbent — is the ordinary outcome of an experiment, not a failure.
_RUN_OUTCOME = {
    "id":            "run_dir",
    "crashed_when":  {"state": ["crashed"]},
    "failed_when":   {"feasible": [False]},
    # A finished run measured the source the session names — the one place in MIMIR
    # where which file a run exercised is recorded rather than guessed.
    "measured_when": {"state": ["done"]},
}

_EVAL_STATUS_OPS = ("status", "results", "log", "runs", "diff", "patch", "config", "graph", "metrics",
                    "efficiency", "ceiling")


# Polled while a run is going: only reading the results records its verdict.
@mcp.tool(**tool_caps(skill="proxy-optimize", kind="proxy eval", caps=[CODE_MAP_MOVES], label="Proxy eval status: {op}",
                      map_moves_when={"arg": "op", "values": ["results"]},
                      run_outcome=_RUN_OUTCOME))
@_addressed()
def proxy_eval_status(
    op: Annotated[str, Field(
        description="Which operation to perform (default 'status'). It selects everything else, and the parameters each one needs.",
        json_schema_extra={"enum": list(_EVAL_STATUS_OPS)},
    )] = 'status',
    proxy_name: str = "",
    tail: int = 50,
    run_a: str = "",
    run_b: str = "",
    root: Annotated[str, Field(description=ROOT_DOC)] = "",
) -> dict:
    """Observe the proxy optimization session (read-only).

    For looking at a session, not for waiting on a run: op='run' answers with its
    verdict, and a detached run's watcher resumes you with the results, so do not
    poll. Once state is 'done', read ``proxy_eval_status(op='results')``. Every
    response includes a ``next_step`` field naming the exact next call.

    Operations (set ``op``):
      status  -> state ('running'|'done'|'crashed'|...), elapsed, last log lines
      results -> per-case metrics + requirements pass/fail + recommendation
      log     -> last `tail` lines of the optimization run log
      runs    -> all optimization runs for the session, newest first
      diff    -> config + metric diff between two optimization runs (run_a/
                 run_b default to the two newest)
      patch   -> the code run run_a changed, as unified diffs, against the run it
                 was measured on (or against run_b)
      efficiency -> what the session cost (runs by verdict; time building, measuring
                 and the rest, idle stretches apart) and the gain its best holds, per hour
      ceiling -> the most the edit on disk can gain by the best run's profile, the
                 check op='run' makes before measuring it
      config  -> the current session configuration
      graph   -> every axis tried and what it measured, across all sessions:
                 which attempts came from the same incumbent (so are independent
                 of each other) and which were rejected. Read it before choosing
                 what to try next. A rejected run rules out its version of an idea:
                 a near miss is a gain to combine, a regression a version to diagnose.
      metrics -> the metrics a session can optimise or constrain (unit, direction,
                 noisy or not, what each needs), its spec, how the spec changed and
                 why, and whether anything checks the solution

    Args:
        proxy_name: Session to observe. Defaults to the most-recently
            initialized session — and, for 'graph', to every session at once.
        tail: For 'log': number of lines from the end (1-500, default 50).
        run_a, run_b: For 'diff': run IDs or absolute paths.
    """
    st = Store.at(root)
    if op == "status":
        return eval_observe.status(st, proxy_name)
    if op == "results":
        return eval_observe.results(st, proxy_name)
    if op == "log":
        return eval_observe.log(st, proxy_name, tail)
    if op == "runs":
        return eval_observe.runs_list(st, proxy_name)
    if op == "diff":
        return eval_observe.runs_diff(st, run_a, run_b, proxy_name)
    if op == "patch":
        return _missing_args(op, run_a=run_a) or eval_observe.run_patch(st, run_a, run_b, proxy_name)
    if op == "config":
        return eval_observe.config_get(st, proxy_name)
    if op == "graph":
        # No proxy_name: every session, because a fan-out of sub-agents is one session
        # per axis and the picture is only worth anything whole.
        return eval_observe.graph(st, proxy_name)
    if op == "metrics":
        return eval_observe.metrics_of(st, proxy_name)
    if op == "efficiency":
        return efficiency.report(st, proxy_name)
    if op == "ceiling":
        return eval_ceiling.report(st, proxy_name)
    return _unknown_op(op, _EVAL_STATUS_OPS)


# ── sensitive tools (confirm=True required) ───────────────────────────────────

_MANAGE_OPS = ("register", "update", "unregister",
               "suite_define", "suite_update", "suite_delete", "scaffold", "clean", "fork")



# The whole reference of proxy_manage, served by proxy_get(op='help'): the description
# sent with every request keeps only the contract.
_MANAGE_MANUAL = """\
proxy_manage in full: every operation, the command template, the suite case schema and every metadata field.

Manage proxy registrations and benchmark suite definitions (sensitive).

Operations (set ``op``; all require confirm=True):
  register     -> register a proxy executable (requires: name,
                  executable_path, run_cmd_template)
  update       -> patch registration fields; only provided fields change
                  (requires: name)
  unregister   -> remove a proxy from the registry; run history is kept
                  (requires: name)
  suite_define -> define a benchmark suite (requires: name, cases)
  suite_update -> patch a suite definition (requires: name)
  suite_delete -> delete a suite definition; results are kept (requires: name)
  clean        -> delete a proxy's runs, optimisation state and snapshots
                  (requires: name). Leaves sealed references and suites, and
                  names what it left in the response. `unregister` removes the
                  registry entry; `clean` removes the state behind it.
                  The optimisation graph is kept: the session is frozen as
                  the code map draws it before anything goes.
  scaffold     -> generate a PYTHON reference + test harness for a source
                  component (requires: proxy_path, component_hint). The
                  generated harness is Python whatever the source language;
                  for a compiled project, write the harness by hand — it
                  only has to run the binary and print a metrics block.
  fork         -> in a sub-agent's copy of the repository, set proxy `name`'s
                  optimisation session up again for one axis, as
                  <name>-<axis> (requires: name, axis): its registration with
                  every path under the parent's tree moved to the copy, its
                  suite and references (shared), its spec, margin, stall and
                  repeat. Its baseline is the copy's start, measured by its
                  first run; proxy_merge puts the axes back together.

run_cmd_template placeholders: {executable}, {output_file}, {param_file},
{extra_params}; other placeholders (e.g. {n}) come from param_overrides at
run time.

Suite case schema (each element of ``cases``): case_id (unique),
proxy_name (registered), and optionally reference_name, description,
scope ('full'|'component'), extra_params, param_sweeps (list of
param_override dicts, one run point each; defaults to [{}]), metrics
(extra scalar keys for the report).

Parameters in detail:
    name: Proxy name ([A-Za-z0-9_-]) or suite name, depending on op.
    executable_path: Absolute path to the proxy executable or script.
    run_cmd_template: Command template (see placeholders above).
    output_format: 'npz' (register default), 'raw_float64', or 'none'.
    param_file_template: Parameter-file content template; empty if CLI-only.
    param_file_path: Fixed path for the rendered param file, or empty for per-run.
    param_file_format: 'text' (register default), 'json', 'yaml',
        'fortran_namelist', 'ini'.
    description: Free-text description of the proxy or suite.
    metadata: Optional fields for register/update: arch, backend,
        parallelism, peak_gflops_per_s, peak_bandwidth_gbytes_per_s, tags,
        version, source_url, notes, input_description, output_description,
        usage_examples, conserved_metric — plus the build fields below.
        build_cmd is NOT documentation: the server runs it once per
        evaluation run, before any case, so the binary measured is the one
        the current sources produce. It is argv, never a shell line
        ('make -C <dir> <target>' is fine; a sequence, a module load or a
        redirect belongs in a wrapper script named here). The target and
        job count are fixed here — a run cannot override them — so changing
        build_cmd changes the build for every later run: change it to fix
        it, never to narrow one task's build. A proxy that declares a build
        may be registered before its executable exists; the build is what
        produces it.
        build_cwd defaults to the workspace root and is used AS SPELLED,
        symlinks unresolved, because CMake compares against the path it was
        configured with. build_env pins variables for the build (e.g.
        {'CCACHE_DIR': ..., 'CC': ...}) over the inherited environment,
        which is the MCP server's and not the shell you build in by hand —
        when the two disagree on the compiler or on ccache, each build
        invalidates the other's artifacts. build_timeout_s defaults to 7200.
        build_partition (with build_constraint, build_cpus_per_task,
        build_mem, build_wall_time) says WHERE the build is submitted:
        naming one splits proxy_cluster(op='eval') into a build job and a run
        job chained behind it, so a compile does not run on a node
        dedicated to simulation. It belongs here rather than on each call
        because the ratchet submits the same run hundreds of times;
        proxy_cluster can still override it per call.
    cases: For suite_define/suite_update: list of case dicts (see schema above).
    proxy_path: For 'scaffold': absolute path to the proxy source file.
    component_hint: For 'scaffold': function/subroutine/class name to target.
    harness_type: For 'scaffold': 'kernel' or 'subsystem'.
    output_path: For 'scaffold': output directory (defaults to the scaffolds cache).
    axis: For 'fork': what the copy tries, in a few words (it names the fork).
    root: The directory the proxy lives in: the tree it measures, with its
        proxy_bench/ as its store. Empty: this workspace. Any directory works, from
        any session: a proxy is where it lives, not where the agent is, and every
        call about it gives the same root.
    confirm: Must be True to apply any operation.
"""

@mcp.tool(**tool_caps(skill="proxy-optimize", kind="proxy", caps=[PLAN_BLOCKED], reversibility=RECOVERABLE, non_batch=True,
                      label="Proxy manage: {op}"))
@_addressed(None)
def proxy_manage(
    op: Annotated[str, Field(
        description="Which operation to perform. Required — it selects everything else, and the parameters each one needs.",
        json_schema_extra={"enum": list(_MANAGE_OPS)},
    )],
    name: str = "",
    executable_path: str = "",
    run_cmd_template: str = "",
    output_format: str = "",
    param_file_template: str = "",
    param_file_path: str = "",
    param_file_format: str = "",
    description: str = "",
    metadata: dict | None = None,
    cases: list[dict] | None = None,
    proxy_path: str = "",
    component_hint: str = "",
    harness_type: str = "kernel",
    output_path: str = "",
    axis: str = "",
    confirm: bool = False,
    root: Annotated[str, Field(description=ROOT_DOC)] = "",
) -> dict:
    """Manage proxy registrations and benchmark suite definitions (sensitive).

    proxy_get(op='help', name='proxy_manage') details every operation, the suite case
    schema and every metadata field, build_cmd and the build_* fields included.

    Operations (set ``op``; all require confirm=True):
      register     -> register a proxy executable (requires: name, executable_path,
                      run_cmd_template)
      update       -> patch registration fields; only those given change (requires: name)
      unregister   -> remove the registry entry; run history is kept (requires: name)
      suite_define -> define a benchmark suite (requires: name, cases)
      suite_update -> patch a suite definition (requires: name)
      suite_delete -> delete a suite definition; results are kept (requires: name)
      clean        -> delete a proxy's runs, optimisation state and snapshots, keeping
                      sealed references and suites (requires: name)
      scaffold     -> generate a PYTHON reference + test harness for a source component
                      (requires: proxy_path, component_hint); for a compiled project,
                      write the harness by hand: it runs the binary and prints metrics
      fork         -> in a sub-agent's copy, set proxy `name`'s session up again for one
                      axis, as <name>-<axis>: registration, suite, references and spec
                      (requires: name, axis)

    Args:
        name: Proxy name ([A-Za-z0-9_-]) or suite name, depending on op.
        executable_path: Absolute path to the proxy executable or script.
        run_cmd_template: Command template; placeholders {executable}, {output_file},
            {param_file}, {extra_params}, and others filled from param_overrides.
        output_format: 'npz' (register default), 'raw_float64', or 'none'.
        param_file_template: Parameter-file content template; empty if CLI-only.
        param_file_path: Fixed path for the rendered param file, or empty for per-run.
        param_file_format: 'text' (register default), 'json', 'yaml',
            'fortran_namelist', 'ini'.
        description: Free-text description of the proxy or suite.
        metadata: For register/update: arch, backend, parallelism, peak_gflops_per_s,
            peak_bandwidth_gbytes_per_s, tags, version, source_url, notes,
            input_description, output_description, usage_examples, conserved_metric,
            and the build: build_cmd (argv the server RUNS before every evaluation
            run), build_cwd, build_env, build_timeout_s, build_partition,
            build_constraint, build_cpus_per_task, build_mem, build_wall_time.
        cases: For suite_define/suite_update: [{case_id, proxy_name, ...}] (see the help).
        proxy_path: For 'scaffold': absolute path to the proxy source file.
        component_hint: For 'scaffold': function/subroutine/class name to target.
        harness_type: For 'scaffold': 'kernel' or 'subsystem'.
        output_path: For 'scaffold': output directory (defaults to the scaffolds cache).
        axis: For 'fork': what this copy tries, in a few words.
        confirm: Must be True to apply any operation.
    """
    st = Store.at(root)
    if op not in _MANAGE_OPS:
        return _unknown_op(op, _MANAGE_OPS)
    if not confirm:
        return err("Not confirmed.", hint="Set confirm=True after reviewing the parameters.")

    if op == "register":
        return (_missing_args(op, name=name, executable_path=executable_path,
                              run_cmd_template=run_cmd_template)
                or registry.register(st,
                    name, executable_path, run_cmd_template,
                    description=description, output_format=output_format or "npz",
                    param_file_template=param_file_template,
                    param_file_path=param_file_path,
                    param_file_format=param_file_format or "text",
                    metadata=metadata))
    if op == "update":
        return (_missing_args(op, name=name)
                or registry.update(st,
                    name, executable_path=executable_path,
                    run_cmd_template=run_cmd_template, description=description,
                    output_format=output_format,
                    param_file_template=param_file_template,
                    param_file_path=param_file_path,
                    param_file_format=param_file_format,
                    metadata=metadata))
    if op == "unregister":
        return _missing_args(op, name=name) or registry.unregister(st, name)
    if op == "clean":
        return _missing_args(op, name=name) or registry.clean(st, name)
    if op == "fork":
        return _missing_args(op, name=name, axis=axis) or fork_ops.fork(st, name, axis)
    if op == "suite_define":
        return (_missing_args(op, name=name, cases=cases)
                or suites.define(st, name, cases or [], description))
    if op == "suite_update":
        return _missing_args(op, name=name) or suites.update(st, name, cases, description)
    if op == "suite_delete":
        return _missing_args(op, name=name) or suites.delete(st, name)
    # op == "scaffold"
    return (_missing_args(op, proxy_path=proxy_path, component_hint=component_hint)
            or scaffold_ops.scaffold(st, proxy_path, component_hint, harness_type, output_path))


_EXEC_OPS = ("run", "reference", "suite", "benchmark_create", "cancel")

# reference/suite/benchmark_create wait for the job they launch, so the default 120 s
# tool wall would cut them off. The job detaches itself before this is reached.
_EXEC_JOB_TIMEOUT = 1200


@mcp.tool(**tool_caps(skill="proxy-optimize", kind="proxy", caps=[PLAN_BLOCKED, CODE_EXEC, BACKGROUNDABLE, DIVERTIBLE],
                      reversibility=RECOVERABLE, non_batch=True,
                      label="Proxy exec: {op}",
                      run_outcome={**_RUN_OUTCOME,
                                   "rows": {"field": "rows", "id": "run_dir",
                                            "failed_when_present": ["error"]}},
                      timeout_secs=_EXEC_JOB_TIMEOUT))
@_addressed()
async def proxy_exec(
    op: Annotated[str, Field(
        description="Which operation to perform. Required — it selects everything else, and the parameters each one needs.",
        json_schema_extra={"enum": list(_EXEC_OPS)},
    )],
    proxy_name: str = "",
    reference_name: str = "",
    suite_name: str = "",
    benchmark_name: str = "",
    extra_params: str = "",
    param_overrides: dict | None = None,
    compare_to_reference: str = "",
    param_sweeps: list[dict] | None = None,
    reference_params: dict | None = None,
    extra_metrics: list[str] | None = None,
    description: str = "",
    max_output_mb: int = DEFAULT_MAX_OUTPUT_MB,
    timeout_s: int = 0,
    per_case_timeout_s: int = 0,
    run_id: str = "",
    background: bool = False,
    confirm: bool = False,
    root: Annotated[str, Field(description=ROOT_DOC)] = "",
) -> dict:
    """Execute proxies locally (sensitive).

    Operations (set ``op``; all require confirm=True):
      run              -> non-blocking background run of one proxy (requires:
                          proxy_name); monitor with proxy_runs()
      reference        -> run whose output is sealed as an immutable
                          reference dataset (requires: proxy_name, reference_name)
      suite            -> run of every case×sweep in a suite; writes
                          the summary table (requires: suite_name)
      benchmark_create -> one call = seal a reference + define a
                          one-case suite named `benchmark_name` (requires:
                          proxy_name, benchmark_name)
      cancel           -> stop a running proxy or exec job: SIGTERM->SIGKILL
                          local, scancel Slurm (requires: run_id)

    reference/suite/benchmark_create run as a job and the call waits for its reply.
    A job still going after the wait budget detaches itself, and background=True
    detaches up front: both hand it to a watcher that resumes you with the result —
    end your turn when told to, do not poll.

    For Slurm submission of the same work, use proxy_cluster instead.

    Args:
        proxy_name: Name of a registered proxy.
        reference_name: Name for the sealed reference ('reference').
        suite_name: Suite to run ('suite').
        benchmark_name: Benchmark name ('benchmark_create'); also names the
            suite and (with '_ref') the reference.
        extra_params: Additional CLI flags forwarded to the proxy.
        param_overrides: Key/value pairs patching the param file and any
            matching placeholders in run_cmd_template.
        compare_to_reference: For 'run': compute field-difference norms
            against this reference after the run.
        param_sweeps: For 'benchmark_create': list of param_override dicts,
            one run point each (defaults to [{}]).
        reference_params: For 'benchmark_create': param_overrides for the
            reference run (defaults to the first sweep entry).
        extra_metrics: Extra scalar metric keys to track ('suite'/'benchmark_create').
        description: Free-text benchmark description ('benchmark_create').
        max_output_mb: For 'reference': max field output size to store (default 512).
        timeout_s: Wall-clock budget in seconds. For 'reference'/
            'benchmark_create' it is a *ceiling*: 3600 by default and clamped
            to it, so a larger value has no effect. 7200 for 'suite'.
        per_case_timeout_s: For 'suite': per-case cap in seconds (0 = no cap
            beyond the remaining budget).
        run_id: For 'cancel': run ID or absolute path (a job_dir too).
        background: For 'reference'/'suite'/'benchmark_create': skip the wait and
            detach immediately. Use it when the job is known to be long.
        confirm: Must be True to execute.
    """
    st = Store.at(root)
    if op not in _EXEC_OPS:
        return _unknown_op(op, _EXEC_OPS)
    if not confirm:
        return err("Not confirmed.", hint="Set confirm=True to execute.")

    if op == "run":
        return (_missing_args(op, proxy_name=proxy_name)
                or runs.launch_run(st, proxy_name, extra_params, param_overrides,
                                   compare_to_reference))
    if op == "reference":
        return (_missing_args(op, proxy_name=proxy_name, reference_name=reference_name)
                or await exec_jobs.run_awaited(st, op, {
                    "proxy_name": proxy_name, "reference_name": reference_name,
                    "extra_params": extra_params, "param_overrides": param_overrides,
                    "max_output_mb": max_output_mb,
                    "timeout_s": timeout_s or REF_RUN_TIMEOUT,
                }, background=background))
    if op == "suite":
        return (_missing_args(op, suite_name=suite_name)
                or await exec_jobs.run_awaited(st, op, {
                    "suite_name": suite_name, "extra_metrics": extra_metrics,
                    "timeout_s": timeout_s or suites.SUITE_RUN_TIMEOUT,
                    "per_case_timeout_s": per_case_timeout_s,
                }, background=background))
    if op == "benchmark_create":
        return (_missing_args(op, proxy_name=proxy_name, benchmark_name=benchmark_name)
                or await exec_jobs.run_awaited(st, op, {
                    "proxy_name": proxy_name, "benchmark_name": benchmark_name,
                    "param_sweeps": param_sweeps, "reference_params": reference_params,
                    "extra_metrics": extra_metrics, "description": description,
                    "timeout_s": timeout_s or REF_RUN_TIMEOUT,
                }, background=background))
    # op == "cancel"
    return _missing_args(op, run_id=run_id) or runs.cancel(st, run_id)


_EVAL_OPS = ("init", "configure", "run", "profile", "stop", "reset", "reset_to_best",
             "reset_to_request", "apply_run", "rebaseline", "end")
# The ops that run the files on disk or write them: refused for any other proxy while a
# merge holds the tree on its branch (merge.held_against).
_EVAL_ON_FILES = ("init", "run", "profile", "reset", "reset_to_best", "reset_to_request", "apply_run",
                  "rebaseline")

# The whole reference of proxy_eval, served by proxy_get(op='help'): the description sent
# with every request keeps only the contract.
_EVAL_MANUAL = """\
proxy_eval in full: what a session is, every operation and every parameter.

Typical loop: init -> run -> edit the proxy source with the file tools ->
run again.  ``run`` waits for the run it launched and answers with the
ratchet verdict and the per-case results, so there is nothing to poll.
Every response includes a ``next_step`` field.

``run`` is also the build: when the proxy declares a build_cmd, the server
runs it before the cases. So the loop has no build step of its own — do not
call make/cmake/ninja from the shell between edits, and do not launch the
binary by hand to check it. The run does both, and one done by hand only
builds the same target twice. A failed build comes back in the reply as
``build_log_tail``: read the compiler error there, fix it, run again.

The session minimizes (or maximizes) ``primary_metric`` subject to the
``requirements`` acting as pass/fail constraints.  A completed run that
satisfies every constraint AND improves the primary metric is *accepted* and
becomes the new best-so-far; a run that regresses (breaks a constraint, or is
no better) is *rejected* and ``results`` steers you to revert with
``reset_to_best``. A run better on one objective of the spec and worse on another
is a ``tradeoff``, judged with ``proxy_judge``. After ``max_stall`` non-improving
feasible runs the session reports ``converged`` when the best is near the
hardware's bound (the spec's ``bound``, else the roofline of the proxy's flops and
bytes_moved against its registered peaks); otherwise ``stalled`` first, asking for
a review of what limits the code, and ``converged`` after one more streak.

A timing is judged on its draws. With replicates on both sides, a gain counts only when
the run's draws rank below the best's (a one-sided Mann–Whitney test, p at most 0.05) and
the median clears ``min_improvement``; a loss the same way. Some runs are not judged at
all, best, stall and baseline left as they are: ``incomparable`` (another machine, or the
clock set otherwise: governor, turbo, frequency bounds), and ``noisy`` (a baseline whose
draws spread past 50 % of their median). A case whose clock moved while its draws
disagreed is judged, with a ``clock_warning``. The timed cases of a run, and a profile, wait for any other measure on the
same machine to finish (``measure='queue'``, the default).

Operations (set ``op``; all require confirm=True):
  init          -> start a session; snapshots the optimize_paths TREE as the
                   baseline (requires: proxy_name, benchmark_name,
                   requirements, proxy_source_path, optimize_paths)
  configure     -> patch the spec (or requirements), benchmark_name,
                   python_executable, max_hours, repeat, min_improvement and
                   measure ('queue' | 'concurrent') without re-snapshotting. Once the
                   session is measured, a spec change gives spec.reason, kept in
                   its history; a best that no longer meets the constraints is
                   retired, the last kept run that does becoming the best
  run           -> build if the registration declares a build_cmd, then launch
                   the run, WAIT for it, and return the verdict with the
                   per-case results inline; errors if one is already active.
                   A failed build ends the run with no verdict and no ledger
                   entry. Build time is outside the measurement budget and is
                   paid once per run, not once per `repeat`.
                   Do not poll proxy_eval_status() around it. A run still going
                   after the wait budget detaches itself, and background=True
                   detaches up front: both hand it to a watcher that resumes you
                   with the results — end your turn when told to. On a cluster's
                   login node it is refused: proxy_cluster(op='eval') measures on a
                   compute node; on_login=True measures here anyway.
                   Before it is spent, the edit (the files changed since the best
                   run) is weighed against the best run's profile: removing every
                   stack through those files, through the files built with them,
                   and what the profile cannot place, sampling error added, is the
                   most it can gain (Amdahl's ceiling). Under min_improvement the
                   run is refused, unless `beyond_ceiling` says what the edit
                   changes that the profile cannot see. Only for a single time to
                   minimise, and only when every changed file is code the profile
                   places; a run that gains past its ceiling says so.
  profile       -> build the tree as it stands and run one case under a profiler,
                   without measuring it: where the time goes, per workspace file
                   (`where_time_goes`). The baseline and every accepted run are
                   profiled on their own after their verdict; use this for the code
                   as it is now, or before choosing the next axis. `level` goes
                   deeper: 'function' and 'line' (read from a profile of the same
                   tree when there is one, so no run), 'counters' (hardware
                   counters of a compiled run: one more run), 'kernel' (one GPU
                   kernel's throughput and what bounds it, under Nsight Compute
                   or rocprofv3: a slow run, as each launch is replayed),
                   'memory' (where the heap's peak was allocated: a slow run),
                   'asm' (the instruction mix of a kernel's SASS under Nsight
                   Compute, or of a function under perf annotate: what the code
                   spends its instructions on, the calls into slow paths and the
                   spills; the costliest kernel or function unless `focus`),
                   'scaling' (the longest case timed at 1, 2, 4… threads up to the
                   cores here: speedup, efficiency, Karp–Flatt, Amdahl's serial
                   fraction and the speedup it caps). A
                   list of levels profiles them all in one call, e.g. ['file',
                   'memory'] for time and memory. A run that uses a GPU also has
                   its kernels, copies and idle time traced (`where_time_goes.gpu`).
  stop          -> stop the active run (SIGTERM local / scancel Slurm)
  reset         -> restore every optimize_paths file to the baseline tree
  reset_to_best -> restore every optimize_paths file to the tree of the best
                   *accepted* run (undo a regression without discarding
                   progress). All of them or none: a per-file restore would
                   assemble a combination that was never measured together.
  reset_to_request -> restore every optimize_paths file to the tree the request
                   `request_id` (proxy_request) started from: before each of its
                   variants, so none carries another's edit
  apply_run     -> put run `run_id`'s own edit (from the tree it was measured
                   against to the tree it ran) onto the files as they stand: to
                   combine near misses, then measure them together. All or
                   nothing: an edit that no longer fits writes nothing
  rebaseline    -> make the tree as it stands the new baseline, archiving the
                   ledger and best-so-far under a timestamp rather than
                   discarding them. For when the HARNESS was wrong and the
                   baseline has to be re-measured from here — not for making a
                   regression look like progress: every later comparison then
                   runs against this point, and the reply says so.
  end           -> end the session (source, snapshots and ledger are kept).
                   Lifts the direct-execution guard so the proxy can be run by
                   hand again, from any session; re-init to optimize further.
                   Refuses while a run is still active.

Parameters in detail:
    proxy_name: Registered proxy to optimize; every op names it (a proxy is anyone's,
        so there is no implicit one).
    benchmark_name: Name of a defined benchmark suite.
    requirements: List of {metric, operator, threshold} dicts; operator is
        one of lt, gt, lte, gte, eq. Numerical invariants (l2_rel, linf_rel,
        finite, conservation_residual, convergence_order) are ordinary metrics
        here and can gate feasibility.
    proxy_source_path: Absolute path to the HARNESS — the program the runner
        executes, which exercises the code and prints metrics. Any language:
        a script, or a wrapper that builds and launches a compiled binary. It
        is not the subject of the optimization and the ratchet never edits it.
    optimize_paths: Absolute paths to the code the ratchet may edit — the real
        sources the harness exercises, whether it imports them, links them or
        loads them at run time (.py, .cpp, .h, .f90 alike). Required, inside
        the workspace, and must not contain proxy_source_path: a harness that
        is its own subject means optimizing a copy, and the accuracy
        constraints then say nothing about the code that ships. All the listed
        files are snapshotted and restored as ONE state, so a restore can
        never mix files from different runs. For a compiled project, list the
        sources and declare a build_cmd at registration; never list generated
        files, which a build would rewrite under the snapshot.
    python_executable: Python interpreter used to run MIMIR's own runner
        process (default: server's). It has no bearing on the harness or the
        code under optimization, which may be in any language.
    max_hours: Hard deadline per run in hours (0.0 = 24 h).
    primary_metric: Scalar objective the ratchet improves (default 'time_s').
    primary_goal: 'min' or 'max' (default 'min').
    min_improvement: Relative margin a run must beat the incumbent by to count
        as an improvement (default 0.02, i.e. 2%). With draws on both sides the rank
        test decides whether the gain is beyond the noise, and this is the gain asked
        for; without, the baseline's own spread is used when larger.
    max_stall: Consecutive non-improving feasible runs before 'stalled' (far from the
        bound, or none known) or 'converged' (near it, or after one more streak).
    repeat: How many times each case is measured before its metrics are believed;
        the median is what the ratchet compares, never the best of them. 0
        (default) decides from the metric — 3 for a timing metric, 1 for one
        that is bit-reproducible against a sealed reference. Raise it on a busy
        node or for a near miss the rank test refused (9 gives it the power three
        lack), set 1 to opt out. From 5 draws the spread is their interquartile range.
    convergence: Optional {h_param, error_metric} to fit an observed order of
        accuracy across a sweep, exposed as the 'convergence_order' metric.
    background: For op='run', skip the wait and detach immediately, so a watcher
        tracks completion and auto-resumes you with the results (end your turn;
        do not poll). Use it when the run is known to be long; otherwise leave it
        False and let the call answer directly.
    axis: For op='run': what this run is TRYING, in a few words — "tiling",
        "vectorise the inner loop", "cache-friendly layout". Recorded in the
        session ledger beside the number the run produced. It is the one thing
        about an attempt that cannot be measured, and without it the session's
        history is a column of timings with no account of which ideas made them:
        a later run cannot tell what has already been tried and rejected.
    profile: For op='run': profile the run after its verdict even if it is not
        accepted (the baseline and accepted runs always are). The profile is a
        separate execution of the longest case and never part of the measurement.
    level: For op='profile': 'file' (default), 'function', 'line', 'counters',
        'kernel', 'memory', 'asm' or 'scaling', or a list of them (e.g. ['file', 'memory']): each is
        its own execution where it needs one (a memory or kernel profiler distorts
        time), one sampled run serves file, function and line, and
        `where_time_goes` then has one view per level.
    focus: For op='profile': at level 'function', 'line' or 'memory', the
        workspace file whose functions or lines to show, as `where_time_goes`
        names it; at level 'kernel', the kernel's name, as `where_time_goes.gpu`
        names it; at level 'asm', the kernel's name or the function's (its symbol).
    tool: For op='profile', at the sampled levels: the profiler to use in place of the
        one chosen for what the run loads — 'py-spy', 'perf', 'callgrind' (needs no
        privilege, counts instructions) or 'cprofile' (Python alone). For when the one
        chosen missed the code; refused with why when it cannot run here.
    measure, on_login, beyond_ceiling: see configure and run above.
        With a list of levels, it applies to each that takes one.
    request_id: For op='reset_to_request': the request whose start to restore ("R3").
    run_id: For op='apply_run': the run whose edit to apply.
    spec: For op='init' or 'configure': what the session optimises and under what,
        in place of primary_metric/primary_goal/requirements. {"objectives":
        [{"metric", "goal"?, "tolerance"?}] (the first the primary; a secondary's
        tolerance is the relative loss it may take), "constraints": [{"metric",
        "operator", "threshold"?, "of_baseline"?, "precision_floor"?}] (of_baseline
        a factor of the baseline's value, the looser of the two holding;
        precision_floor lets an error to the reference reach what the field's type
        allows, 1e-5 in float32: a reordered sum is not a wrong one), "directives":
        [sentences], "declare": [{"metric", "goal", "label"?, "unit"?, "noisy"?}]
        (the program's own metrics), "bound" and "bound_basis" (the best the
        hardware allows for the primary, and the calculation behind it), "reason"
        (required once measured)}. In configure, "change": [{"metric", ...}]
        patches one entry, "remove": true drops it.
    root: The directory the proxy lives in: the tree it measures, with its
        proxy_bench/ as its store. Empty: this workspace. Any directory works, from
        any session: a proxy is where it lives, not where the agent is, and every
        call about it gives the same root.
    confirm: Must be True to apply any operation.
"""

# op='run' waits for the run it launched, so the default 120 s tool wall would cut it
# off mid-measurement. Sits above eval_runs' own wait budget, which detaches the
# run before this is ever reached — this is the outer guard, not the normal path.
_EVAL_RUN_TIMEOUT = 1800


@mcp.tool(**tool_caps(skill="proxy-optimize", kind="proxy eval", caps=[PLAN_BLOCKED, CODE_EXEC, BACKGROUNDABLE, DIVERTIBLE, CODE_MAP_MOVES],
                      reversibility=RECOVERABLE, non_batch=True,
                      label="Proxy eval: {op}", run_outcome=_RUN_OUTCOME,
                      timeout_secs=_EVAL_RUN_TIMEOUT))
@_addressed()
async def proxy_eval(
    op: Annotated[str, Field(
        description="Which operation to perform. Required — it selects everything else, and the parameters each one needs.",
        json_schema_extra={"enum": list(_EVAL_OPS)},
    )],
    proxy_name: str = "",
    benchmark_name: str = "",
    requirements: list[dict] | None = None,
    proxy_source_path: str = "",
    optimize_paths: list[str] | None = None,
    python_executable: str = "",
    max_hours: float = 0.0,
    primary_metric: str = "time_s",
    primary_goal: str = "min",
    min_improvement: float | None = None,
    max_stall: int = 5,
    convergence: dict | None = None,
    repeat: int | None = None,
    measure: str = "",
    on_login: bool = False,
    tool: str = "",
    beyond_ceiling: str = "",
    background: bool = False,
    axis: str = "",
    profile: bool = False,
    level: str | list[str] = "file",
    focus: str = "",
    request_id: str = "",
    run_id: str = "",
    spec: dict | None = None,
    confirm: bool = False,
    root: Annotated[str, Field(description=ROOT_DOC)] = "",
) -> dict:
    """Drive a proxy-optimisation session: a ratchet that keeps a version only when a measured run beats the best on record and breaks no constraint (sensitive).

    Loop: init -> run -> edit the optimize_paths files with the file tools -> run again.
    ``run`` builds (when the registration declares a build_cmd), measures, waits and
    answers with the verdict and the per-case results: never build or launch the proxy
    by hand, and do not poll around it. Every reply carries ``next_step``.
    proxy_get(op='help', name='proxy_eval') details every operation and parameter.

    Operations (set ``op``; all require confirm=True):
      init             start a session; snapshot optimize_paths as the baseline (requires:
                       proxy_name, benchmark_name, requirements or spec,
                       proxy_source_path, optimize_paths)
      configure        patch spec or requirements, benchmark_name, python_executable,
                       max_hours, repeat, min_improvement, measure; spec.reason once
                       the session is measured
      run              build, measure, answer with the verdict (axis: what it tries);
                       refused on a cluster's login node unless on_login, and when
                       the best run's profile caps the edit's gain under the margin
                       unless beyond_ceiling
      profile          where the time goes in the tree as it stands (level, focus)
      stop             stop the active run
      reset            restore every optimize_paths file to the baseline
      reset_to_best    restore them to the best accepted run
      reset_to_request restore them to where request request_id started
      apply_run        put run run_id's edit onto the files, to combine near misses
      rebaseline       make the tree as it stands the baseline (the harness was wrong)
      end              end the session; snapshots and ledger are kept

    Args:
        proxy_name: Registered proxy; every op names it.
        benchmark_name: A defined benchmark suite.
        requirements: [{metric, operator (lt|gt|lte|gte|eq), threshold}], each a pass/fail constraint.
        proxy_source_path: Absolute path to the HARNESS the runner executes; never edited.
        optimize_paths: Absolute paths of the sources the ratchet may edit: inside the
            workspace, without the harness, never generated files; restored as one state.
        python_executable: Interpreter for MIMIR's runner process, not for the harness.
        max_hours: Hard deadline per run in hours (0.0 = 24 h).
        primary_metric: Metric the ratchet improves (default 'time_s').
        primary_goal: 'min' or 'max' (default 'min').
        min_improvement: Relative margin a run must beat the best by (default 0.02; the
            baseline's own spread when larger and no draws are ranked).
        max_stall: Non-improving feasible runs before 'stalled' or 'converged'.
        repeat: Measurements per case, their median and draws compared; 0 decides from
            the metric.
        measure: For 'configure': 'queue' (default: one timed measure at a time on this
            machine) or 'concurrent'.
        on_login: For 'run': measure on a cluster's login node anyway.
        beyond_ceiling: For 'run': what the edit changes that the best run's profile
            cannot see (another algorithm or library, how the code is built), to run an
            edit whose ceiling is under the margin.
        convergence: {h_param, error_metric}: fits 'convergence_order' across a sweep.
        background: For 'run': detach at once; a watcher resumes you (end your turn).
        axis: For 'run': what this run tries, in a few words; kept in the ledger.
        profile: For 'run': profile it after its verdict even if it is not accepted.
        level: For 'profile': 'file' (default), 'function', 'line', 'counters', 'kernel',
            'memory', 'asm' or 'scaling', or a list of them.
        focus: For 'profile': the file, kernel or function a level narrows to.
        tool: For 'profile': the sampling profiler to use in place of the one chosen
            ('py-spy', 'perf', 'callgrind', 'cprofile'), when that one missed the code.
        request_id: For 'reset_to_request': the request ("R3").
        run_id: For 'apply_run': the run whose edit to apply.
        spec: For 'init' or 'configure', in place of primary_metric/primary_goal/
            requirements: objectives, constraints, directives, declare, bound,
            bound_basis, reason (see the help).
        confirm: Must be True to apply any operation.
    """
    st = Store.at(root)
    if op not in _EVAL_OPS:
        return _unknown_op(op, _EVAL_OPS)
    if not confirm:
        return err("Not confirmed.", hint="Set confirm=True to proceed.")
    # A request names the proxy it started from; every other op names its own.
    missing = None if op == "reset_to_request" else _missing_args(op, proxy_name=proxy_name)
    if missing:
        return missing
    held = merge.held_against(st, proxy_name) if op in _EVAL_ON_FILES else None
    if held:
        return held

    if op == "init":
        missing = _missing_args(op, proxy_name=proxy_name, benchmark_name=benchmark_name,
                                # A spec holds the requirements as its constraints.
                                requirements=requirements if not spec else spec,
                                proxy_source_path=proxy_source_path,
                                optimize_paths=optimize_paths)
        if missing:
            return missing
        return eval_session.init(st, proxy_name, benchmark_name, requirements or [],
                                 proxy_source_path, optimize_paths,
                                 python_executable, max_hours,
                                 primary_metric, primary_goal,
                                 0.02 if min_improvement is None else min_improvement,
                                 max_stall, convergence, repeat or 0, spec)
    if op == "configure":
        return eval_session.configure(st, proxy_name, requirements, benchmark_name,
                                      python_executable, max_hours, spec, repeat=repeat,
                                      min_improvement=min_improvement, measure=measure)
    if op == "run":
        return await eval_runs.run_awaited(st, proxy_name, background=background,
                                           axis=axis, profile=profile, on_login=on_login,
                                           beyond_ceiling=beyond_ceiling)
    if op == "profile":
        return await eval_profile.profile_now(st, proxy_name, level=level, focus=focus, tool=tool)
    if op == "stop":
        return eval_runs.stop(st, proxy_name)
    if op == "reset":
        return eval_session.reset(st, proxy_name)
    if op == "reset_to_best":
        return eval_session.reset_to_best(st, proxy_name)
    if op == "apply_run":
        return _missing_args(op, run_id=run_id) or eval_session.apply_run(st, run_id, proxy_name)
    if op == "reset_to_request":
        return _missing_args(op, request_id=request_id) or eval_session.reset_to_request(st, request_id)
    if op == "rebaseline":
        return eval_session.rebaseline(st, proxy_name)
    # op == "end"
    return eval_session.end(st, proxy_name)


# ── cluster tool (confirm=True required; consumes allocation hours) ───────────

_CLUSTER_OPS = ("run", "suite", "eval", "reference", "benchmark_create")
_REQUEST_OPS = ("open", "update", "list", "get")
_MERGE_OPS = ("plan", "start", "next", "resolved", "pause", "drop", "report")

# op-dispatch cross-reference, for the _unknown_op redirect hint (see above).
_TOOL_BY_OPS: dict[tuple[str, ...], str] = {
    _GET_OPS: "proxy_get",
    _RUNS_OPS: "proxy_runs",
    _EVAL_STATUS_OPS: "proxy_eval_status",
    _MANAGE_OPS: "proxy_manage",
    _EXEC_OPS: "proxy_exec",
    _EVAL_OPS: "proxy_eval",
    _CLUSTER_OPS: "proxy_cluster",
    _REQUEST_OPS: "proxy_request",
    _MERGE_OPS: "proxy_merge",
}
def _build_op_owners() -> dict[str, list[str]]:
    owners: dict[str, list[str]] = {}
    for ops, tool in _TOOL_BY_OPS.items():
        for op_name in ops:
            owners.setdefault(op_name, []).append(tool)
    return owners


_OP_OWNERS: dict[str, list[str]] = _build_op_owners()



# The whole reference of proxy_cluster, served by proxy_get(op='help'): the description
# sent with every request keeps only the contract.
_CLUSTER_MANUAL = """\
proxy_cluster in full: what a submission does, every operation and every parameter.

Submit proxy work as batch jobs (sensitive, non-blocking, expensive): Slurm's
sbatch, or bsub when the scheduler is LSF. The arguments are Slurm's, translated for
LSF: ``partition`` is the queue, ``constraint`` a ``select[]``, ``account`` a project.

Validate the workload locally with proxy_exec first — a failed batch job
still consumes allocation hours.

Everything in the job runs on the compute node: the build an optimisation session
declares, the cases, the timing. That makes this the route when the code is to be
optimised FOR the compute nodes — measured on the login node, a speedup describes
the login node. Aim at one kind of node (``constraint`` or ``nodelist``) when the
partition mixes several, and keep every run of a session on that kind: the ratchet
refuses to compare timings taken on different machines.

Operations (set ``op``; all require confirm=True):
  run   -> one job for a single proxy run (requires: proxy_name); monitor
           with proxy_runs()
  suite -> one job per case×sweep point of a suite (requires: suite_name);
           aggregate afterwards with proxy_get(op='report', ...)
  eval  -> an optimization-session run: one job, or two when the build is sent
           to a partition of its own (see build_partition)
  reference -> proxy_exec(op='reference') on the node: the proxy built there and
           its output sealed (requires: proxy_name, reference_name)
  benchmark_create -> proxy_exec(op='benchmark_create') on the node (requires:
           proxy_name, benchmark_name)

Seal a reference where the session runs. An error to a reference (l2_rel, linf_rel,
l2_abs, linf_abs) holds the machine that sealed it as much as the run's: another
architecture, SIMD width or GPU rounds differently. When an absolute threshold bounds
it, a run on another machine than the reference's is not compared (verdict
incomparable); a bound of_baseline takes the difference in.

Every op returns while its job is still queued, and a watcher tracks the job
from there: end your turn instead of polling, and you are auto-resumed with the
results when it finishes. ('suite' submits many jobs and is the exception —
aggregate it yourself with proxy_get(op='report', ...) once they are done.)

Parameters in detail:
    partition: Slurm partition or LSF queue (required for every op).
    proxy_name: For 'run', 'eval', 'reference' and 'benchmark_create' (required).
    suite_name: For 'suite': suite to submit.
    reference_name, benchmark_name, param_sweeps, reference_params,
        extra_metrics, description, max_output_mb: For 'reference' and
        'benchmark_create', as proxy_exec's.
    extra_params: For 'run' and 'reference': additional CLI flags forwarded to the proxy.
    param_overrides: For 'run' and 'reference': key/value pairs patching the param file
        and run_cmd_template placeholders.
    compare_to_reference: For 'run': reference to compare against after the run.
    gpus: GPUs per node (0 for CPU-only).
    cpus_per_task: CPU cores to allocate (default 8).
    mem: Memory per node in Slurm format (default '32G').
    wall_time: Wall-clock limit HH:MM:SS or D-HH:MM:SS (default '04:00:00').
    account: Slurm account to charge (optional).
    job_name: Slurm job name (optional; a sensible default is derived).
    constraint: Slurm feature expression selecting which nodes of the
        partition may run this (e.g. 'a100', 'bigmem&avx512'). A partition
        says which queue; this says which hardware inside it.
    nodelist: Explicit nodes to run on (e.g. 'node[01-04]').
    comment: Free-text label stored with the job and read back by
        `sacct -j <id> -o Comment` or `scontrol show job <id>` — what this
        submission was for, for whoever reads the queue later. Single line,
        under 512 characters. For 'suite' it labels every job of the suite;
        for 'eval' the build job carries the same text as the run job.
    build_partition: For 'eval': send the build to this partition instead of
        building on the node that measures. A node dedicated to GPU
        simulation is not a node to compile on. Setting it splits the run
        into a build job and a run job chained behind it (Slurm's
        --dependency=afterok, LSF's -w done()), both sharing one run directory — so the build
        node and the run node must see the same filesystem. A failed build
        kills the run job rather than leaving it queued. Defaults to the
        proxy's registered 'build_partition' metadata; empty on both means
        one job that builds and measures, as before.
    build_constraint: For 'eval': feature expression for the build job. Never
        inherited from `constraint` — that would pin the build to the very
        hardware the split exists to keep it off.
    build_cpus_per_task: For 'eval': cores for the build job (0 = reuse
        cpus_per_task). A build is usually the phase that wants many cores.
    build_mem: For 'eval': memory for the build job ('' = reuse mem).
    build_wall_time: For 'eval': wall-clock limit for the build job
        ('' = reuse wall_time).
    build_gpus: For 'eval': GPUs for the build job (default 0 — nothing
        compiles faster for holding one).
    background: Accepted for symmetry with proxy_eval and ignored — a
        submitted job is detached either way, and is watched either way.
    axis: For 'eval': what this run tries, in a few words; kept in the
        session's ledger like proxy_eval(op='run')'s.
    beyond_ceiling: For 'eval': what the edit changes that the best run's
        profile cannot see; without it an edit whose ceiling is under the
        session's margin is refused before the job is submitted (see
        proxy_eval's).
    constraint: Slurm feature expression selecting the kind of node
        (e.g. 'icelake', 'a100|h100').
    nodelist: Specific node(s), as a Slurm hostlist.
    ntasks: Tasks in the job (default 1; more for an MPI proxy).
    exclusive: Reserve the whole node. Defaults to True for 'eval' and
        'suite', whose timings a neighbour's job would distort, and False for 'run',
        'reference' and 'benchmark_create'.
    scheduler: Which scheduler to submit to — 'local' for this machine's own, or
        a hostname. With more than one reachable this is required: the choice
        follows the job's resources and the filesystem holding the run
        directory. cluster_schedulers() lists them.
    root: The directory the proxy lives in: the tree it measures, with its
        proxy_bench/ as its store. Empty: this workspace. Any directory works, from
        any session: a proxy is where it lives, not where the agent is, and every
        call about it gives the same root.
    confirm: Must be True to submit.
"""

@mcp.tool(**tool_caps(skill="proxy-optimize", kind="proxy", caps=[PLAN_BLOCKED, CLUSTER_SUBMIT, BACKGROUNDABLE], reversibility=IRREVERSIBLE, non_batch=True,
                      label="Proxy cluster: {op}",
                      risk_note="Submits Slurm or LSF batch jobs that consume cluster allocation hours."))
@_addressed()
def proxy_cluster(
    op: Annotated[str, Field(
        description="Which operation to perform. Required — it selects everything else, and the parameters each one needs.",
        json_schema_extra={"enum": list(_CLUSTER_OPS)},
    )],
    partition: str,
    proxy_name: str = "",
    suite_name: str = "",
    reference_name: str = "",
    benchmark_name: str = "",
    extra_params: str = "",
    param_overrides: dict | None = None,
    compare_to_reference: str = "",
    param_sweeps: list[dict] | None = None,
    reference_params: dict | None = None,
    extra_metrics: list[str] | None = None,
    description: str = "",
    max_output_mb: int = DEFAULT_MAX_OUTPUT_MB,
    gpus: int = 0,
    cpus_per_task: int = 8,
    mem: str = "32G",
    wall_time: str = "04:00:00",
    account: str = "",
    job_name: str = "",
    constraint: str = "",
    nodelist: str = "",
    comment: str = "",
    build_partition: str = "",
    build_constraint: str = "",
    build_cpus_per_task: int = 0,
    build_mem: str = "",
    build_wall_time: str = "",
    build_gpus: int = 0,
    background: bool = False,
    axis: str = "",
    beyond_ceiling: str = "",
    ntasks: int = 1,
    exclusive: bool | None = None,
    scheduler: str = "",
    confirm: bool = False,
    root: Annotated[str, Field(description=ROOT_DOC)] = "",
) -> dict:
    """Submit proxy work as batch jobs (sensitive, non-blocking, expensive): Slurm's
    sbatch, or bsub when the scheduler is LSF (``partition`` is the queue, ``constraint``
    a ``select[]``, ``account`` a project).

    Validate the workload locally with proxy_exec first: a failed batch job still spends
    allocation hours. Everything in the job runs on the compute node, build included, so
    this is the route when the code is optimised FOR those nodes; keep every run of a
    session on one kind of node (``constraint`` or ``nodelist``), or the ratchet refuses
    to compare them. Every op returns while its job is queued and a watcher resumes you
    with the results: end your turn, do not poll ('suite' excepted: aggregate it with
    proxy_get(op='report')). proxy_get(op='help', name='proxy_cluster') details every
    parameter.

    Operations (set ``op``; all require confirm=True):
      run   -> one job for a single proxy run (requires: proxy_name)
      suite -> one job per case x sweep point of a suite (requires: suite_name)
      eval  -> an optimisation-session run: one job, or a build job and a run job
               chained when the build has a partition of its own (build_partition)
      reference, benchmark_create -> proxy_exec's, on the node: the proxy built there
               and its output sealed (requires: proxy_name, and reference_name or
               benchmark_name). Seal where the session runs: an error to a reference
               holds its machine, and under an absolute threshold a run elsewhere is
               not compared.

    Args:
        partition: Slurm partition or LSF queue (required for every op).
        proxy_name: For 'run', 'eval', 'reference' and 'benchmark_create' (required).
        suite_name: For 'suite': the suite to submit.
        reference_name: For 'reference': name for the sealed reference.
        benchmark_name: For 'benchmark_create': names the suite and (with '_ref') the reference.
        extra_params: For 'run' and 'reference': CLI flags forwarded to the proxy.
        param_overrides: For 'run' and 'reference': values patching the param file and placeholders.
        compare_to_reference: For 'run': the reference to compare against afterwards.
        param_sweeps, reference_params, extra_metrics, description: For
            'benchmark_create', as proxy_exec's.
        max_output_mb: For 'reference': max field output size to store (default 512).
        gpus: GPUs per node (0 for CPU-only).
        cpus_per_task: CPU cores to allocate (default 8).
        mem: Memory per node, Slurm format (default '32G').
        wall_time: Wall-clock limit HH:MM:SS or D-HH:MM:SS (default '04:00:00').
        account: Account to charge (optional).
        job_name: Job name (optional; a default is derived).
        constraint: Feature expression choosing the kind of node ('a100', 'bigmem&avx512').
        nodelist: Explicit nodes, as a Slurm hostlist ('node[01-04]').
        comment: One line under 512 characters stored with the job: what it was for.
        build_partition: For 'eval': build there, not on the node that measures (the two
            must share a filesystem); defaults to the registration's build_partition.
        build_constraint: For 'eval': feature expression for the build job (never
            inherited from constraint).
        build_cpus_per_task: For 'eval': cores for the build job (0 = cpus_per_task).
        build_mem: For 'eval': memory for the build job ('' = mem).
        build_wall_time: For 'eval': limit for the build job ('' = wall_time).
        build_gpus: For 'eval': GPUs for the build job (default 0).
        background: Accepted for symmetry with proxy_eval and ignored: a job is detached.
        axis: For 'eval': what this run tries, in a few words; kept in the ledger.
        beyond_ceiling: For 'eval': as proxy_eval's, what the edit changes past the
            best run's profile.
        ntasks: Tasks in the job (default 1; more for an MPI proxy).
        exclusive: Reserve the whole node; defaults to True for 'eval' and 'suite',
            False otherwise.
        scheduler: 'local' or a hostname; required with more than one reachable
            (cluster_schedulers() lists them).
        confirm: Must be True to submit.
    """
    st = Store.at(root)
    if op not in _CLUSTER_OPS:
        return _unknown_op(op, _CLUSTER_OPS)
    if not confirm:
        return err("Not confirmed.", hint="Set confirm=True to submit.")
    batch_err = (validate_batch_args(partition, gpus, cpus_per_task, mem, wall_time)
                 or validate_target(constraint, nodelist, ntasks=ntasks))
    if batch_err:
        return err(batch_err)
    target = {
        "ntasks": ntasks, "constraint": constraint, "nodelist": nodelist,
        "exclusive": (op in ("eval", "suite")) if exclusive is None else bool(exclusive),
    }
    # The build fields are not part of a node target, so they are checked here. They
    # land in #SBATCH directive lines rather than in a shell, so what has to be refused
    # is a newline: one of those turns the rest of the value into directives of the
    # caller's choosing.
    for value, field in ((build_partition, "build_partition"),
                         (build_constraint, "build_constraint")):
        token_err = validate_batch_token(value, field)
        if token_err:
            return err(token_err)
    # A comment is free text, so it gets the looser check: no control characters
    # (a newline would forge a directive line) and a length Slurm will store.
    comment_err = validate_batch_comment(comment)
    if comment_err:
        return err(comment_err)
    if build_partition or build_mem or build_wall_time or build_cpus_per_task:
        build_err = validate_batch_args(
            build_partition or partition, build_gpus,
            build_cpus_per_task or cpus_per_task, build_mem or mem,
            build_wall_time or wall_time)
        if build_err:
            return err(build_err, hint="This is about the build job's resources.")

    if op == "run":
        return (_missing_args(op, proxy_name=proxy_name)
                or batch.submit_run(st, proxy_name, partition, extra_params,
                                    param_overrides, compare_to_reference,
                                    gpus, cpus_per_task, mem, wall_time,
                                    account, job_name, target=target,
                                    comment=comment, scheduler=scheduler))
    if op == "suite":
        return (_missing_args(op, suite_name=suite_name)
                or batch.submit_suite(st, suite_name, partition, gpus, cpus_per_task,
                                      mem, wall_time, account, target=target,
                                      comment=comment, scheduler=scheduler))
    if op == "reference":
        return (_missing_args(op, proxy_name=proxy_name, reference_name=reference_name)
                or batch.submit_job(st, op, {
                    "proxy_name": proxy_name, "reference_name": reference_name,
                    "extra_params": extra_params, "param_overrides": param_overrides,
                    "max_output_mb": max_output_mb, "timeout_s": REF_RUN_TIMEOUT,
                }, partition, gpus, cpus_per_task, mem, wall_time, account, job_name,
                    target=target, comment=comment, scheduler=scheduler))
    if op == "benchmark_create":
        return (_missing_args(op, proxy_name=proxy_name, benchmark_name=benchmark_name)
                or batch.submit_job(st, op, {
                    "proxy_name": proxy_name, "benchmark_name": benchmark_name,
                    "param_sweeps": param_sweeps, "reference_params": reference_params,
                    "extra_metrics": extra_metrics, "description": description,
                    "timeout_s": REF_RUN_TIMEOUT,
                }, partition, gpus, cpus_per_task, mem, wall_time, account, job_name,
                    target=target, comment=comment, scheduler=scheduler))
    # op == "eval"
    held = _missing_args(op, proxy_name=proxy_name) or merge.held_against(st, proxy_name)
    if held:
        return held
    return batch.submit_eval(st, partition, proxy_name, background, gpus, cpus_per_task,
                             mem, wall_time, account, job_name or "proxy_opt",
                             target=target, comment=comment,
                             build_partition=build_partition,
                             build_constraint=build_constraint,
                             build_cpus_per_task=build_cpus_per_task,
                             build_mem=build_mem, build_wall_time=build_wall_time,
                             build_gpus=build_gpus, scheduler=scheduler, axis=axis,
                             beyond_ceiling=beyond_ceiling)


@mcp.tool(**tool_caps(skill="proxy-optimize", kind="proxy", caps=[PLAN_BLOCKED, CODE_MAP_MOVES],
                      reversibility=RECOVERABLE, non_batch=True, label="Proxy judge: {run_id}"))
@_addressed(None)
def proxy_judge(run_id: str, decision: str, reason: str,
                root: Annotated[str, Field(description=ROOT_DOC)] = "") -> dict:
    """Judge an optimisation run the ratchet left to you, or take back the best.

    A ``tradeoff`` (better on one objective, worse on another past its tolerance):
    ``accept`` makes it the best, ``reject`` leaves it. The session's best: ``reject``
    takes it back (it is wrong, or breaks a directive) and the best before it returns.
    The ledger keeps the judgement and its reason. Answers with the ratchet's decision.

    Args:
        run_id: The run, as its id in the ledger ("20260130T101500Z").
        decision: 'accept' or 'reject'.
        reason: What decides it: the numbers weighed, the directive broken.
    """
    st = Store.at(root)
    return judge_run(st, run_id, decision, reason)


@mcp.tool(**tool_caps(kind="proxy",
    caps=[PANEL_REPORT],
    read_only=True,
    panel={"section": "Optimisation", "order": 50, "choice_arg": "pick"},
    label="Optimisation status",
))
def proxy_panel_report(proxy_name: str = "",
                       root: Annotated[str, Field(description=ROOT_DOC)] = "",
                       pick: str = "") -> dict:
    """Where an optimisation stands, in a form a panel can show: *proxy_name*'s, else
    the only one's, else the choice of which.

    Read-only and cheap: the panel calls it on every refresh. It reports in this
    server's own words — the client renders the lines it is given and knows nothing
    about proxies, which is what lets another server add a section of its own. With
    several sessions, those of proxies living elsewhere included, it offers the choice
    of which to show (``choice``), and the panel passes the reader's pick back as *pick*.

    Args:
        proxy_name: The proxy to report on; empty when there is one only.
        pick: The panel's: the value of the option the reader chose.
    """
    return panel.report(Store.at(root), proxy_name, pick)


@mcp.tool(**tool_caps(skill="proxy-optimize", kind="proxy", caps=[CODE_MAP_MOVES], label="R&D request: {op}",
                      map_moves_when={"arg": "op", "values": ["open", "update"]}))
@_addressed()
def proxy_request(
    op: Annotated[str, Field(
        description="Which operation to perform. Required — it selects everything else, and the parameters each one needs.",
        json_schema_extra={"enum": list(_REQUEST_OPS)},
    )],
    request_id: str = "",
    token: str = "",
    mode: str = "",
    kind: str = "",
    targets: list[dict] | None = None,
    idea: str = "",
    variants: list[str] | None = None,
    source: str = "",
    constraints: str = "",
    status: str = "",
    summary: str = "",
    conclusion: str = "",
    run_id: str = "",
    proxy_name: str = "",
    root: Annotated[str, Field(description=ROOT_DOC)] = "",
) -> dict:
    """Record and follow an R&D request put from the code map: a numerical method, an
    algorithm, external code to bring in, parallelism, data layout, precision or a
    refactor of the architecture to study or try on named modules and functions, a
    component or the whole code. The map shows each request on its targets with
    its status, and its runs (axis ``[R3]`` or ``[R3.k]``) side by side. It writes no code.

    Operations:
      open   -> number the request (R1, R2…) and record where the optimisation session
                stands, the start every variant is measured from (requires: mode, kind,
                idea). The message from the map gives `token` and the fields.
      update -> set `status`, `summary` or `conclusion`, one line each: the study and the
                outcome themselves are the answer in the chat, where the map links. `run_id`
                attaches a run launched without the request's axis tag
      list   -> every request, briefly
      get    -> one request whole

    Args:
        request_id: For update and get: the request, "R3".
        token: For open: the token of the map's message, so it is not opened twice.
        mode: For open: 'study' (read and propose, no edit) or 'try' (implement and measure).
        kind: For open: 'method', 'algorithm', 'external', 'parallel', 'layout',
            'precision', 'refactor' or 'other'. A refactor's runs are kept when neutral:
            no worse than the best beyond the margin.
        targets: For open: what the request is about: [{file, function?, line?}],
            [{module}], [{component}], or [{all: true}] for the whole code.
        idea: For open: what to study or try.
        variants: For open: the variants to measure each from the start, in order.
        source: For open: the external code to bring in (package, path, repository).
        constraints: For open: what must hold besides the session's requirements.
        status: For update: 'studying', 'proposed', 'trying', 'done' or 'dropped'.
        summary: For update: one line on what was found or done so far.
        conclusion: For update: one line on the outcome, once done.
        run_id: For update: a run of the request launched without its axis tag.
        proxy_name: For open: the proxy whose session it starts from.
    """
    st = Store.at(root)
    if op not in _REQUEST_OPS:
        return _unknown_op(op, _REQUEST_OPS)
    if op == "open":
        return (_missing_args(op, mode=mode, kind=kind, idea=idea)
                or requests_ops.open_(st, proxy_name, token, mode, kind, targets, idea, variants,
                                      source, constraints))
    if op == "update":
        return (_missing_args(op, request_id=request_id)
                or requests_ops.update(st, request_id, status, summary, conclusion, run_id))
    if op == "get":
        return _missing_args(op, request_id=request_id) or requests_ops.get(st, request_id)
    return requests_ops.list_(st)



# The whole reference of proxy_merge, served by proxy_get(op='help'): the description
# sent with every request keeps only the contract.
_MERGE_MANUAL = """\
proxy_merge in full: how the merge is built and measured, every operation and parameter.

Merge the kept optimisations of several proxies (in sub-agents' copies or in this
session, side by side or one after another) with git, resolve their conflicts, and
measure the whole.

A proxy brings its patch from its baseline to its best accepted tree, read from the
snapshot store. On the merge's own branch each patch is picked as a commit, a three-way
merge whose base is that proxy's own baseline; a conflict stops the merge with both
sides and what each proxy was doing. The merged code is then a new proxy measured on
every source's own cases: each kernel against its gain alone, the whole as the total
time of all of them. Nothing is set aside on its own: a choice of method in a
conflict, and a kernel that lost its gain, are the user's to decide.

Operations:
  plan     -> each proxy's gain alone and files, the files two of them share and
              their conflicts, and the brief to hand to spawn_agent when several
              combinations are compared at once. Read-only
              (requires: proxies, or ["*"] for every proxy)
  start    -> put the workspace on a branch of its own, mimir/merge-<stamp> (a clean
              tree and no run under way needed; in a sub-agent's copy, that copy's
              branch), register the merge proxy `merge-<stamp>`, its suite of every
              source's cases, and open its session (requires: proxies)
  next     -> the next step: names the run to launch, merges the next proxy, shows a
              conflict to resolve, says when it is done. Once measured, and on a
              pause, the workspace goes back to its branch; next and drop take it
              to the merge's again
  resolved -> the conflict shown is resolved in the files: commit it and go on
              (requires: resolution, how and why)
  pause    -> stop for the user's answer: a pending conflict is undone and the
              question kept (requires: question)
  drop     -> take proxies back out of the measured merge and measure again
              (requires: proxies)
  report   -> each kernel alone and in the merge, the whole, the conflicts and how
              they were resolved, what was dropped

Parameters in detail:
    proxies: For plan and start: the proxies to merge, ["*"] for every proxy with
        an accepted run; for drop: those to take back out.
    proxy_name: For start: the merge proxy's name (`merge-<stamp>` when empty); for
        the others: the merge session (required).
    resolution: For resolved: how the conflict was resolved, and why.
    question: For pause: the question the user is to answer.
    root: The directory the proxy lives in: the tree it measures, with its
        proxy_bench/ as its store. Empty: this workspace. Any directory works, from
        any session: a proxy is where it lives, not where the agent is, and every
        call about it gives the same root.
    confirm: Must be True for every operation but plan and report.
"""

@mcp.tool(**tool_caps(skill="proxy-merge", kind="proxy", caps=[PLAN_BLOCKED, CODE_MAP_MOVES], reversibility=RECOVERABLE,
                      label="Proxy merge: {op}",
                      map_moves_when={"arg": "op", "values": ["start", "next", "resolved", "pause", "drop"]}))
@_addressed()
def proxy_merge(
    op: Annotated[str, Field(
        description="Which operation to perform. Required — it selects everything else, and the parameters each one needs.",
        json_schema_extra={"enum": list(_MERGE_OPS)},
    )],
    proxies: list[str] | None = None,
    proxy_name: str = "",
    resolution: str = "",
    question: str = "",
    confirm: bool = False,
    root: Annotated[str, Field(description=ROOT_DOC)] = "",
) -> dict:
    """Merge the kept optimisations of several proxies with git, resolve their conflicts,
    and measure the whole. Each proxy brings its patch from its baseline to its best
    accepted tree; a conflict stops the merge with both sides, and a choice of method in
    it, like a kernel that lost its gain, is the user's to decide.
    proxy_get(op='help', name='proxy_merge') says how the merge is built and measured.

    Operations:
      plan     -> each proxy's gain alone, its files, the shared files and conflicts,
                  and the brief for spawn_agent when combinations are compared at once.
                  Read-only (requires: proxies, or ["*"] for every proxy)
      start    -> put the workspace on the merge's own branch, register the merge proxy
                  and its suite, open its session (requires: proxies; a clean tree)
      next     -> the next step: a run to launch, the next proxy merged, a conflict to
                  resolve, or done
      resolved -> the conflict shown is resolved in the files: commit it and go on
                  (requires: resolution, how and why)
      pause    -> stop for the user's answer; a pending conflict is undone and the
                  question kept (requires: question)
      drop     -> take proxies back out of the measured merge, measure again
                  (requires: proxies)
      report   -> each kernel alone and in the merge, the whole, the conflicts and how
                  they were resolved, what was dropped

    Args:
        proxies: For plan and start: the proxies to merge, ["*"] for every proxy with
            an accepted run; for drop: those to take back out.
        proxy_name: For start: the merge proxy's name (`merge-<stamp>` when empty); for
            the others: the merge session (required).
        resolution: For resolved: how the conflict was resolved, and why.
        question: For pause: the question the user is to answer.
        confirm: Must be True for every operation but plan and report.
    """
    st = Store.at(root)
    if op not in _MERGE_OPS:
        return _unknown_op(op, _MERGE_OPS)
    if op == "plan":
        return _missing_args(op, proxies=proxies) or merge.plan(st, list(proxies or []))
    if op == "report":
        return merge.report(st, proxy_name)
    if not confirm:
        return err("Not confirmed.", hint="Set confirm=True to proceed.")
    if op == "start":
        return _missing_args(op, proxies=proxies) or merge.start(st, list(proxies or []), proxy_name)
    if op == "resolved":
        return _missing_args(op, resolution=resolution) or merge.resolved(st, proxy_name, resolution)
    if op == "pause":
        return _missing_args(op, question=question) or merge.pause(st, proxy_name, question)
    if op == "drop":
        return _missing_args(op, proxies=proxies) or merge.drop(st, proxy_name, list(proxies or []))
    return merge.next_(st, proxy_name)


@mcp.tool(**tool_caps(kind="proxy",
    caps=[CODE_MAP_STEPS],
    read_only=True,
    label="Optimisation steps on the code map",
))
def proxy_code_map_steps(proxy_name: str = "", combined: bool = False,
                         proxies: list[str] | None = None,
                         root: Annotated[str, Field(description=ROOT_DOC)] = "") -> dict:
    """The optimisation session's runs as the code map draws them.

    For each settled run after the baseline: its axis, its verdict, its metric beside the
    incumbent it was measured against, the files it changed, and the dependencies those
    changes add or drop. Also the proxies with a session (`proxies`), the tree drawn
    (`root`, `here` when it is the workspace's) and the user's other trees holding proxies
    (`trees`). No steps when no session is open in this store nor in another.

    Args:
        proxy_name: A proxy with a session, to draw its steps; empty for the one that ran
            last.
        combined: Every proxy's steps together, in the order they settled, each value a
            multiple of its own proxy's baseline (lower is better).
        proxies: Two proxies or more to draw together the same way, with what merging
            them promises (`forecast`: each one's gain alone, the files they share, the
            conflicts to resolve, and whether two ran together in one tree).
    """
    st = Store.at(root)
    return ok(code_map_tab.answer(st, proxy_name, combined, proxies))


def _attached(found: list[tuple[Store, dict]], missing: dict) -> str:
    """What an attachment reads: the one match, with its root when it lives elsewhere; every
    match, each with its root, when proxies of several trees answer to the name."""
    rows = [{**({"root": st.root} if st.elsewhere() else {}), **summary} for st, summary in found]
    out = rows[0] if len(rows) == 1 else {"found": rows} if rows else missing
    return json.dumps(out, ensure_ascii=False, default=str)


@mcp.resource("proxy://{name}", name="optimisation session",
              description="An optimisation session, wherever its proxy lives: its spec, "
                          "baseline, best and latest runs (attach with @proxy:<name>).")
def _session_resource(name: str) -> str:
    return _attached([(st, eval_observe.session_summary(st, name)) for st in Store.known()
                      if st.load_opt_config(name)],
                     {"error": f"no optimisation session named {name}"})


@mcp.resource("run://{proxy}/{run_id}", name="optimisation run",
              description="One run of an optimisation session, wherever its proxy lives: its "
                          "verdict, values, draws and cases (attach with @run:<proxy>/<run id>).")
def _run_resource(proxy: str, run_id: str) -> str:
    found = [(st, eval_observe.run_summary(st, proxy, run_id)) for st in Store.known()]
    return _attached([(st, summary) for st, summary in found if "error" not in summary],
                     {"error": f"no run {run_id} in {proxy}"})


# Each tool whose description is sent short, and its reference in full (proxy_get(op='help')).
_MANUALS: dict[str, str] = {
    "proxy_eval": _EVAL_MANUAL,
    "proxy_cluster": _CLUSTER_MANUAL,
    "proxy_manage": _MANAGE_MANUAL,
    "proxy_merge": _MERGE_MANUAL,
}

if __name__ == "__main__":
    threading.Thread(target=code_map_tab.warm, args=(Store.at(),), name="code-map-warm", daemon=True).start()
    mcp.run()

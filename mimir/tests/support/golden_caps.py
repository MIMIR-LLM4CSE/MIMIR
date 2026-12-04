"""The test oracle for tool classification.

``GOLDEN`` holds literal snapshots of the intended classification;
``build_declared_registry()`` parses the servers' ``tool_caps`` decorators by AST, as
``connect_server`` would. A faithfulness test holds the two equal.
"""

import ast
import functools
import inspect
import pathlib
import types

from mimir.client.tools.capabilities import infer_tool_caps
from mimir.shared import capabilities as srv

SERVERS_DIR = pathlib.Path(__file__).resolve().parents[2] / "servers"

# tool_caps() accepts annotation-only kwargs (read_only, destructive) that set
# ToolAnnotations and are deliberately NOT forwarded to build_descriptor (they
# don't affect the classification descriptor). The AST replay below must mirror
# that: keep only the kwargs build_descriptor actually takes.
_BUILD_DESCRIPTOR_PARAMS = frozenset(inspect.signature(srv.build_descriptor).parameters)


# --- golden expected classification (independent literal snapshots) ----------
SENSITIVE_TOOLS = {
    "delete_file", "cluster_workspace", "bash_run", "bash_job_stop", "http_post",
    "salloc_submit", "sbatch_submit", "slurm_cancel", "slurm_probe_node", "memory_delete",
    "memory_clear", "memory_add", "memory_update", "todo_delete_plan",
    "proxy_manage", "proxy_exec", "proxy_eval", "proxy_cluster", "proxy_merge", "proxy_judge",
    "env_pip_install", "env_pip_uninstall", "env_create", "env_delete",
}

# bash_run is intentionally NOT here: it is PLAN_READONLY (kept available in plan
# mode for read-only discovery; its exec use is gated client-side at call time).
PLAN_BLOCKED_TOOLS = {
    "append_file", "cluster_workspace", "bash_job_stop", "delete_file", "replace_in_file",
    "replace_all_in_file", "replace_lines", "write_file",
    "http_post", "memory_delete", "memory_clear",
    "proxy_manage", "proxy_exec", "proxy_eval", "proxy_cluster", "proxy_merge", "proxy_judge",
    "salloc_submit", "sbatch_submit", "slurm_cancel",
    "env_pip_install", "env_pip_uninstall", "env_create", "env_delete",
}

NON_BATCH_TOOLS = {
    "bash_job_stop", "cluster_workspace",
    "proxy_manage", "proxy_exec", "proxy_eval", "proxy_cluster", "proxy_judge",
    "salloc_submit", "sbatch_submit", "slurm_cancel", "slurm_probe_node",
    "bash_run", "http_post", "memory_delete",
    "memory_clear", "memory_add", "memory_update", "todo_delete_plan",
    "env_pip_install", "env_pip_uninstall", "env_create", "env_delete",
}

# slurm_probe_node is not here: it runs no user code, so the "validate locally before
# submitting" hold has nothing to wait for. It is still irreversible, hence approved.
CLUSTER_SUBMIT_TOOLS = {
    "salloc_submit", "sbatch_submit", "proxy_cluster",
}

# Launchers of long detached runs a client watcher can track to completion. The
# status ops that report such a run as still in flight are deliberately NOT here:
# re-arming a watcher reads a descriptor's shape, not a reader's capabilities.
BACKGROUNDABLE_TOOLS = {
    "bash_run", "proxy_eval", "proxy_exec", "proxy_cluster", "sbatch_submit", "slurm_probe_node",
    # A sub-agent the caller detaches: same handle, same watcher, same resume.
    "spawn_agent",
}

# Tools that publish a run channel while they block, so the user can move the run
# they are waiting on to the background mid-flight. A strict subset of the above:
# proxy_cluster and sbatch_submit return the moment they have submitted, so there is
# never a wait of theirs to divert.
DIVERTIBLE_TOOLS = {
    "bash_run", "proxy_eval", "proxy_exec",
}

# Dual-use tools kept available in a read-only mode for read-only invocations only:
# the shell, judged per command. Delegation is no longer one of them — what a child
# may be given is drawn from the caller's own visible tools, so a caller in a
# read-only mode has nothing writing to hand over.
PLAN_READONLY_TOOLS = {"bash_run", "spawn_agent"}

SEARCH_TOOLS = set()
EDIT_TOOLS = {
    "write_file", "append_file", "replace_in_file", "replace_all_in_file",
    "replace_lines",
}
CONTENT_WRITE_TOOLS = {"append_file", "write_file"}
REPLACEMENT_TRACK_TOOLS = {"replace_in_file", "replace_all_in_file"}
READ_TOOLS = {"read_file_lines"}
CANDIDATE_SEARCH_TOOLS = set()
INSPECT_DIR_TOOLS = {"list_directory", "tree_summary"}
CHECK_EXISTENCE_TOOLS = set()
CACHEABLE_TOOLS = {
    "read_file_lines",
    "tree_summary", "list_directory",
    # The module catalogue and its status: read-only, and identical within a query.
    "platform_search", "platform_catalogue_status",
    # MIMIR's own extension API: it reads the installed package, which no call of the
    # agent's can change, so one topic answers identically for the whole query. It
    # carries no READ: nothing of the *workspace* was read, and crediting an edit
    # precondition for reading MIMIR's own docs is exactly the wrong answer.
    "mimir_api",
    # One skill's instructions, loaded on demand. Same reasoning as mimir_api and the
    # same omission of READ: the file read is MIMIR's own, not the workspace's. Caching
    # it is free of consequence — a SKILL.md does not change under a running query —
    # and the dedup gate means a second identical pull is refused before it gets here.
    "load_skill",
}
SEARCH_WITH_PATH_TOOLS = set()
# Every tool that opens a socket to a host. The two HTTP tools take an arbitrary
# model-supplied URL and were the ones NOT carrying the capability, while the GitHub
# tools — one fixed, well-known host — were the only ones that did.
EXTERNAL_FETCH_TOOLS = {
    "github_repo_info", "github_list_branches", "github_list_issues",
    "github_get_file", "github_search_repositories",
    "http_get", "http_post",
}

# --- file-mutation / planning behavioral categories --------------------------
REMOVE_TOOLS = {"delete_file", "env_delete"}
OVERWRITE_TOOLS = {"write_file"}
TASK_PLANNING_TOOLS = {"todo_write", "todo_set_plan"}
# Their reply carries the whole checklist as it stands; the latest one is pinned.
CHECKLIST_STATE_TOOLS = {"todo_write", "todo_read", "todo_update"}
JUDGE_TOOLS = {"report_verdict"}
DELEGATE_TOOLS = {"spawn_agent"}
# Reserved to the orchestrating agent, never granted to a sub-agent: the plan the user
# approved, the questions asked of them, the memory every session shares.
MAIN_ONLY_TOOLS = {
    "todo_set_plan", "todo_read_plan", "todo_list_plans", "todo_delete_plan",
    "memory_add", "memory_update", "memory_delete", "memory_clear",
    # The caller's handles on the children it detached.
    "subagent_job", "subagent_stop",
}

# --- code-intelligence navigation (server_code_intel.py) ---------------------
# These nav tools join the broad read/search caps.
CODE_NAV_TOOLS = {"find_definition", "symbol_outline"}
_CODE_INTEL_NAV = {"find_definition", "find_references", "symbol_outline", "hover"}
READ_TOOLS = READ_TOOLS | _CODE_INTEL_NAV
CACHEABLE_TOOLS = CACHEABLE_TOOLS | _CODE_INTEL_NAV
# The code map reads the workspace's structure, not the contents an edit stands on: no READ.
CODE_MAP_TOOLS = {"code_map"}
CODE_MAP_STEPS_TOOLS = {"proxy_code_map_steps"}
CODE_MAP_MOVES_TOOLS = {"proxy_eval", "proxy_eval_status", "proxy_judge", "proxy_merge", "proxy_request"}
CACHEABLE_TOOLS = CACHEABLE_TOOLS | CODE_MAP_TOOLS
SEARCH_TOOLS = SEARCH_TOOLS | {"find_definition", "find_references"}
SEARCH_WITH_PATH_TOOLS = SEARCH_WITH_PATH_TOOLS | {"find_definition", "find_references"}
CANDIDATE_SEARCH_TOOLS = CANDIDATE_SEARCH_TOOLS | {"find_definition"}

PATH_ARGS_BY_TOOL = {
    "list_directory": ("path",), "tree_summary": ("path",),
    "read_file_lines": ("path",),
    "symbol_outline": ("path",), "hover": ("path",),
}

FALLBACK_TOOLS = {
    "bash_run": ("read_file_lines",),
    "write_file": ("replace_in_file", "read_file_lines"),
    "delete_file": ("read_file_lines",),
}

# edit_sig arg-role: the args a server declares as identifying an edit (used by the
# dedup-signature builder in guardrails/observations/ instead of hardcoded branches).
EDIT_SIG_ARGS = {
    "write_file": ("content",),
    "append_file": ("content",),
    "replace_in_file": ("old_text", "new_text"),
    "replace_lines": ("start_line", "end_line", "new_content"),
}

# plan_steps arg-role: the arg the task-checklist tool declares as carrying its ordered
# steps — distinguishes the checklist from the prose-rationale planning tool by structure.
PLAN_STEPS_ARGS = {
    "todo_write": ("steps",),
}

# verdict arg-roles: the args the judging tool declares as carrying the verdict itself,
# the reason behind it, and the run it speaks for — read by the client observer, which
# never names the tool or its parameters.
VERDICT_ARGS = {
    "report_verdict": ("verdict",),
}
VERDICT_REASON_ARGS = {
    "report_verdict": ("reason",),
}
VERDICT_SCOPE_ARGS = {
    "report_verdict": ("run",),
}

# confirm_gate arg-role: the boolean arg whose truthiness toggles a tool between a
# read-only preview and a real mutation; drives is_sensitive for these tools.
CONFIRM_GATE_ARGS = {
    "replace_all_in_file": ("confirm",),
}

# preview kind: the generic diff-shape a file-mutating tool declares so the WS UI
# reconstructs a pre-write diff (ui/ws/worker/file_preview.py) and auto-approves the call
# without naming tools. A tool with no preview spec gets the normal approval flow.
PREVIEW_KIND_BY_TOOL = {
    "write_file": "content",
    "append_file": "append",
    "replace_in_file": "replace",
    "replace_all_in_file": "replace_all",
    "replace_lines": "line_splice",
    "delete_file": "delete",
}

# scope kind a tool declares to narrow session "always" approvals (and, for `host`,
# to make every fetch asked once per host). Keyed off the live declaration so a
# missing/renamed scope spec — including http_get's, the one fail-open surface —
# fails this gate loudly.
SCOPE_KIND_BY_TOOL = {
    "bash_run": "command_prefix",
    "http_get": "host",
    "http_post": "host",
    "env_pip_install": "packages",
    "env_pip_uninstall": "packages",
    "env_create": "basename",
    "env_delete": "basename",
    "memory_add": "value",
    "memory_update": "value",
}

# Every tool that surfaces a custom risk sentence in the approval prompt. Guards
# against a sensitive tool silently losing its risk_note in the descriptor migration.
RISK_NOTE_TOOLS = {
    "write_file", "append_file", "delete_file", "replace_in_file",
    "replace_all_in_file",
    "bash_run", "bash_job_stop", "http_get", "http_post",
    "env_pip_install", "env_pip_uninstall", "env_create", "env_delete",
    "salloc_submit", "sbatch_submit", "slurm_cancel", "memory_delete",
    "memory_clear", "todo_delete_plan", "proxy_cluster", "slurm_probe_node",
    "memory_add", "memory_update", "cluster_workspace",
}

#: capability constant -> golden member set
GOLDEN = {
    "sensitive": SENSITIVE_TOOLS,
    "plan_blocked": PLAN_BLOCKED_TOOLS,
    "plan_readonly": PLAN_READONLY_TOOLS,
    "non_batch": NON_BATCH_TOOLS,
    "cluster_submit": CLUSTER_SUBMIT_TOOLS,
    "backgroundable": BACKGROUNDABLE_TOOLS,
    "divertible": DIVERTIBLE_TOOLS,
    "search": SEARCH_TOOLS,
    "edit": EDIT_TOOLS,
    "content_write": CONTENT_WRITE_TOOLS,
    "replacement_track": REPLACEMENT_TRACK_TOOLS,
    "read": READ_TOOLS,
    "candidate_search": CANDIDATE_SEARCH_TOOLS,
    "inspect_dir": INSPECT_DIR_TOOLS,
    "check_existence": CHECK_EXISTENCE_TOOLS,
    "cacheable": CACHEABLE_TOOLS,
    "search_with_path": SEARCH_WITH_PATH_TOOLS,
    "external_fetch": EXTERNAL_FETCH_TOOLS,
    "code_nav": CODE_NAV_TOOLS,
    "remove": REMOVE_TOOLS,
    "overwrite": OVERWRITE_TOOLS,
    "task_planning": TASK_PLANNING_TOOLS,
    "checklist_state": CHECKLIST_STATE_TOOLS,
    "judge": JUDGE_TOOLS,
    "delegate": DELEGATE_TOOLS,
    "main_only": MAIN_ONLY_TOOLS,
    "code_map": CODE_MAP_TOOLS,
    "code_map_steps": CODE_MAP_STEPS_TOOLS,
    "code_map_moves": CODE_MAP_MOVES_TOOLS,
}


# --- the declared registry, parsed from server source via AST ----------------
_BINOPS = {ast.Add: lambda a, b: a + b, ast.Sub: lambda a, b: a - b,
           ast.Mult: lambda a, b: a * b}


def _literal(node, module_consts: dict | None = None):
    consts = module_consts or {}
    if isinstance(node, ast.List):
        return [_literal(e, consts) for e in node.elts]
    if isinstance(node, ast.Dict):
        # A `**base` entry parses as a None key; merge the mapping it unpacks so a
        # declaration can extend a shared constant instead of restating it.
        out: dict = {}
        for k, v in zip(node.keys, node.values):
            if k is None:
                out.update(_literal(v, consts))
            else:
                out[_literal(k, consts)] = _literal(v, consts)
        return out
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.Name):
        # A capability constant, or one the declaring server defines for itself
        # (a role name, its own time cap).
        if node.id in consts:
            return consts[node.id]
        return getattr(srv, node.id)
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
        # A constant of a sibling module the server imports (``limits.X``).
        return consts[f"{node.value.id}.{node.attr}"]
    if isinstance(node, ast.BinOp) and type(node.op) in _BINOPS:
        return _BINOPS[type(node.op)](
            _literal(node.left, consts), _literal(node.right, consts),
        )
    raise AssertionError(f"unexpected tool_caps arg node: {ast.dump(node)}")


@functools.lru_cache(maxsize=None)
def _sibling_constants(directory: pathlib.Path) -> dict:
    """``{"module.NAME": value}`` for the constants of every module in *directory* and its
    subpackages (``subagent/limits.py`` is ``limits``)."""
    out: dict = {}
    for sibling in [*directory.glob("*.py"), *directory.glob("*/*.py")]:
        for name, value in _module_constants(ast.parse(sibling.read_text())).items():
            out[f"{sibling.stem}.{name}"] = value
    return out


def _module_constants(tree: ast.Module) -> dict:
    """Module-level ``NAME = <literal>`` bindings, so a decorator may name its own."""
    consts: dict = {}
    for node in tree.body:
        if not isinstance(node, ast.Assign) or len(node.targets) != 1:
            continue
        target = node.targets[0]
        if not isinstance(target, ast.Name):
            continue
        try:
            consts[target.id] = ast.literal_eval(node.value)
        except (ValueError, TypeError, SyntaxError):
            continue
    return consts


def build_declared_registry() -> dict:
    """``{tool_name: ToolCaps}`` parsed from every ``@mcp.tool(**tool_caps(...))``.

    Mirrors what ``connect_server`` builds at runtime from the live ``meta``.
    """
    declared: dict = {}
    for path in SERVERS_DIR.rglob("*.py"):
        tree = ast.parse(path.read_text(), filename=str(path))
        module_consts = _module_constants(tree)
        module_consts.update(_sibling_constants(path.parent))
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for dec in node.decorator_list:
                if not (isinstance(dec, ast.Call)
                        and isinstance(dec.func, ast.Attribute)
                        and dec.func.attr == "tool"):
                    continue
                for kw in dec.keywords:
                    if (kw.arg is None
                            and isinstance(kw.value, ast.Call)
                            and getattr(kw.value.func, "id", None) == "tool_caps"):
                        kwargs = {k.arg: _literal(k.value, module_consts)
                                  for k in kw.value.keywords
                                  if k.arg in _BUILD_DESCRIPTOR_PARAMS}
                        desc = srv.build_descriptor(**kwargs)
                        fake = types.SimpleNamespace(
                            name=node.name, meta={"mimir": desc},
                            annotations=None, inputSchema=None,
                        )
                        assert node.name not in declared, f"duplicate tool decl: {node.name}"
                        declared[node.name] = infer_tool_caps(fake)
    return declared

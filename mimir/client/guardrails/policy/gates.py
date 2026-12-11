"""Built-in call-time policy gates.

Each gate is a function ``check_*(agent, tool_name, [arguments,] execution_context)
-> str | None`` returning a violation payload (``json_error_payload``) to BLOCK, or
``None`` to allow. :mod:`.engine` runs them in a fixed order and enriches what they
return; the gates know nothing of the orchestration.
"""

from __future__ import annotations

from ...context.context_view import ContextView
import logging
import os
from typing import Any

from ....shared.shell.operands import cd_destination, normalize_path_arg, segment_path_operands
from ....shared.shell.syntax import allocates_cluster, parse_segments
from ....shared.shell.vocabulary import signals_unnamed_processes
from ....shared.paths.protected import PROTECTED_TAG, boundary_tag, is_protected
from ....shared.paths.trusted_read_roots import trusted_read_roots
from ...config import paths
from .asking import ask_person
from ...config.servers import SKILL_LOAD_TOOL
from ...tools.bash_classify import (
    call_may_write, segment_program, shell_segments,
)
from ...tools.capabilities import (
    CLUSTER_SUBMIT,
    PLAN_BLOCKED,
    PLAN_READONLY,
    READ,
    arg_role,
    has_cap,
    is_write,
    label_for,
    shell_command_args,
    shell_command_of,
)
from ...context.paths import absolute_workspace_path, scratch_roots
from ...core.ports import PolicyAgent
from ....shared import exec_seals
from ...protocol.tool_result import json_error_payload
from ..verification.builtin_check import builtin_check_failures
from ...tools.display import shorten_display_args, tool_arg_preview, tool_status_message

logger = logging.getLogger(__name__)

# ── unattended agents ─────────────────────────────────────────────────────────

def describe_action(agent: PolicyAgent, tool_name: str, arguments: dict) -> str:
    """The action as the user would read it on a tool row — never the tool's name."""
    short_args = shorten_display_args(tool_name, arguments or {}, agent.tool_caps)
    label = label_for(tool_name, short_args, agent.tool_caps)
    if label:
        return label
    preview = tool_arg_preview(tool_name, arguments or {})
    status = tool_status_message(tool_name, arguments or {})
    return f"{status}: {preview}" if preview else status


def mode_denied_payload(agent: PolicyAgent, tool_name: str, arguments: dict, needs: str) -> str:
    """The result an unattended agent gets for an action its mode does not cover.

    Deterministic, not a reading to choose among: no one refused, so there is no
    "another way" to look for. The agent skips the step or stops, and says so.
    """
    agent.approvals.block_for_mode(describe_action(agent, tool_name, arguments), needs)
    return json_error_payload(
        f"Not run: the approval mode is '{agent.approvals.approval_mode}', this action "
        f"needs '{needs}', and a sub-agent cannot ask the user.",
        hint=("Do not retry it and do not reach the same result another way. If the rest "
              "of the task can go on without this step, skip it and continue; otherwise "
              "stop now. Either way, name the skipped action in your answer."),
        tool=tool_name,
        denial_kind="mode_denied",
        approval_mode=agent.approvals.approval_mode,
        needs_mode=needs,
    )


# ── out-of-workspace access ───────────────────────────────────────────────────

def _is_under(root: str, full: str) -> bool:
    return full == root or full.startswith(root + os.sep)


def _trusted_read_roots() -> list[str]:
    """Roots read without prompting: the servers' trusted roots plus ``paths.STATE_DIR``.

    The client process has no ``MIMIR_STATE_DIR``, so the state dir is added here.
    """
    return [os.path.realpath(os.path.abspath(r))
            for r in (*trusted_read_roots(), paths.STATE_DIR)]


def _shell_path_targets(agent: PolicyAgent, tool_name: str, arguments: dict, base: str) -> list[str]:
    """Every filesystem path a shell call names, as abspaths: operands, redirections, ``cd``.

    Segmented by the server's own ``parse_segments`` and ``segment_path_operands``, so what
    the user is asked about is exactly what the server would confine. Scoped to tools with
    a ``command_prefix`` scope.
    """
    if shell_command_args(tool_name, agent.tool_caps) is None:
        return []

    out: list[str] = []
    for val in arguments.values():
        if not isinstance(val, str) or not val.strip():
            continue
        try:
            # A bare $VAR blocks classification but not path extraction: a command
            # mixing one with a real out-of-workspace path must still reach the user.
            # parse_segments keeps such a command, so nothing here has to allow for it.
            segments = parse_segments(val)
        except Exception:
            # A ShellParseError, or anything unforeseen: a command the shared parser
            # will not read is one the server refuses before any shell opens, so there
            # is no access here to ask the user about.
            continue
        cursor = base
        for segment in segments:
            argv = segment.argv
            for target in segment.redirect_targets:
                path = normalize_path_arg(target, cursor)
                if path is not None and path not in out:
                    out.append(path)
            if argv and argv[0] == "cd":
                cursor = cd_destination(argv, cursor, base)
                if cursor not in out:
                    out.append(cursor)
                continue
            for path in segment_path_operands(argv, cursor):
                if path not in out:
                    out.append(path)
    return out


def _call_base(agent: PolicyAgent, tool_name: str, arguments: dict) -> tuple[str, str]:
    """``(root, base)``: the agent's workspace root, and where this call's relative
    paths resolve — a declared ``cwd`` arg-role where the tool has one, else the root.
    """
    # The agent's own root: a sub-agent working in a copy of the repository is inside
    # ITS workspace there, and outside the caller's — which is the whole point of the
    # copy. Falls back to the module constant for anything agent-like without one.
    root = os.path.realpath(os.path.abspath(
        agent.workspace_root or paths.WORKSPACE_ROOT))
    # The bash server has no cwd role — every call starts at the workspace root — so
    # this normally leaves the base at the root.
    base = root
    for a in arg_role(tool_name, "cwd", agent.tool_caps):
        v = arguments.get(a)
        if isinstance(v, str) and v.strip():
            base = os.path.realpath(absolute_workspace_path(v, cwd=root))
    return root, base


def _named_paths(agent: PolicyAgent, tool_name: str, arguments: dict) -> tuple[str, list[str]]:
    """``(root, paths)``: the workspace root, and every path this call names, as given."""
    root, call_base = _call_base(agent, tool_name, arguments)
    raw: list[str] = []
    try:
        raw.extend(agent.get_tool_file_targets(tool_name, arguments) or [])
    except Exception:
        logger.debug("_named_paths: a best-effort step failed and was skipped", exc_info=True)
    # A declared cwd is itself a place the call goes.
    for a in arg_role(tool_name, "cwd", agent.tool_caps):
        v = arguments.get(a)
        if isinstance(v, str) and v.strip():
            raw.append(v)
    raw.extend(_shell_path_targets(agent, tool_name, arguments, call_base))
    return root, raw


def check_secret_paths(agent: PolicyAgent, tool_name: str, arguments: dict) -> str | None:
    """Refuse a call naming the server's registry, which holds its connection token.

    Not a question: the state directory is read without asking, and the token in a
    tool result is one fetch away from whoever would drive the agent with it.
    """
    registry = os.path.realpath(os.path.join(paths.STATE_DIR, paths.SERVER_REGISTRY_FILENAME))
    root, raw = _named_paths(agent, tool_name, arguments)
    if not any(os.path.realpath(absolute_workspace_path(p, cwd=root)) == registry for p in raw):
        return None
    return json_error_payload(
        "This file holds the connection token of MIMIR's own server and is not readable "
        "by a tool.",
        hint="Nothing a task needs is in it; leave it alone.",
        tool=tool_name,
    )


def links_then_continues(agent: PolicyAgent, tool_name: str, arguments: dict) -> bool:
    """Whether a shell command makes a link and goes on: its paths were checked before the
    link existed, and one may now lead anywhere (``ln -s / r && cat r/etc/x``)."""
    command = shell_command_of(tool_name, arguments, agent.tool_caps)
    if not command:
        return False
    segments = shell_segments(command, allow_expansion=True) or []
    heads = [os.path.basename(seg.argv[0]) if seg.argv else "" for seg in segments]
    return any(h == "ln" for h in heads[:-1])


def asks_in_auto(agent: PolicyAgent, tool_name: str, arguments: dict) -> bool:
    """Whether ``auto`` still asks about this call: what it reaches cannot be read off it.

    A link it makes and follows, or processes it stops by a pattern, which may be another
    session's or the user's own.
    """
    if links_then_continues(agent, tool_name, arguments):
        return True
    command = shell_command_of(tool_name, arguments, agent.tool_caps)
    segments = shell_segments(command, allow_expansion=True) or [] if command else []
    return any(signals_unnamed_processes(seg.argv) for seg in segments)


def out_of_workspace_targets(agent: PolicyAgent, tool_name: str, arguments: dict) -> list[str]:
    """Absolute target paths of this call outside the workspace and not yet approved.

    File targets, a declared ``cwd``, and the paths inside a shell command; trusted read
    roots excluded. A path inside the workspace whose contents run later
    (``shared/protected_paths``) counts as outside for a call that writes.
    """
    root, raw = _named_paths(agent, tool_name, arguments)

    is_read = has_cap(tool_name, READ, agent.tool_caps) and not (
        is_write(tool_name, agent.tool_caps)
        or has_cap(tool_name, PLAN_BLOCKED, agent.tool_caps))
    trusted = _trusted_read_roots()

    scratch = scratch_roots()
    writes: bool | None = None

    out: list[str] = []
    for p in raw:
        full = os.path.realpath(absolute_workspace_path(p, cwd=root))
        if _is_under(root, full):
            if not is_protected(root, full):
                continue
            if writes is None:
                writes = call_may_write(tool_name, arguments, agent.tool_caps)
            if not writes or agent.approvals.paths.covers(full):
                continue
            if full not in out:
                out.append(full)
            continue
        # The scratchpad is outside the workspace by design, and prompting for it
        # would defeat its purpose — it exists precisely so throwaway work has a
        # home that costs no user decision.
        if any(_is_under(s, full) for s in scratch):
            continue
        if is_read and any(_is_under(t, full) for t in trusted):
            continue
        if agent.approvals.paths.covers(full):
            continue
        if full not in out:
            out.append(full)
    # One command routinely names a directory *and* paths inside it (``cd /data &&
    # python run.py``). Approving the directory grants it to the server as a root,
    # so its children are allowed the moment the parent is — prompting for each in
    # turn asks the same decision several times over.
    return [t for t in out if not any(_is_under(other, t) for other in out if other != t)]


def _name_paths(paths: list[str], limit: int = 4) -> str:
    """The refused paths, quoted — capped so a wide command doesn't flood the error."""
    shown = ", ".join(f"'{p}'" for p in paths[:limit])
    rest = len(paths) - limit
    return f"{shown} and {rest} more" if rest > 0 else shown


async def check_out_of_workspace_access(
    agent: PolicyAgent, tool_name: str, arguments: dict, execution_context: ContextView | None,
    targets: list[str] | None = None,
) -> str | None:
    """Ask the user once about every outside path of this call; deny when no one can answer.

    *targets* is the list already computed by :func:`out_of_workspace_targets`. Returns a
    violation payload or ``None``.
    """
    if targets is None:
        targets = out_of_workspace_targets(agent, tool_name, arguments)
    if not targets:
        return None
    # ``auto_all``: grant without asking. The servers still validate and confine every
    # accepted call, so this suppresses the question, not the sandbox.
    if agent.approvals.auto_paths():
        for abspath in targets:
            agent.approvals.paths.grant(abspath, always=False)
        return None
    if agent.approvals.unattended:
        return mode_denied_payload(agent, tool_name, arguments, "auto_all")
    # The call's own arguments travel with the paths so the prompt can show the
    # usual tool description ("Running: …") instead of bare paths.
    approved, always = await ask_person(agent, agent.request_path_approval,
                                        targets, tool_name, arguments)
    if not approved:
        if boundary_tag(_call_base(agent, tool_name, arguments)[0], targets) == PROTECTED_TAG:
            return json_error_payload(
                f"Writing where code runs later was not approved: {_name_paths(targets)}.",
                hint=("These files are run later, by MIMIR, git or the editor, without a "
                      "further question. Leave them as they are unless the user asks for "
                      "the change."),
                tool=tool_name,
            )
        return json_error_payload(
            f"Access outside the workspace was not approved: {_name_paths(targets)}.",
            hint=("These paths are outside the workspace root. Ask the user to approve "
                  "them (allow / always), or operate within the workspace."),
            tool=tool_name,
        )
    for abspath in targets:
        agent.approvals.paths.grant(abspath, always=always)
    return None


# ── cluster submit ────────────────────────────────────────────────────────────

def check_cluster_submit(
    agent: PolicyAgent, tool_name: str, execution_context: ContextView | None,
    arguments: dict[str, Any] | None = None,
) -> str | None:
    """Hold a ``CLUSTER_SUBMIT`` call while a file this session wrote fails the built-in check.

    The evidence is the finding: a job over code known to be broken spends its queue wait
    and its hours on the error. Returns a violation payload or ``None`` (docs/POLICY.md,
    "Cluster-submission guard").
    """
    if execution_context is None:
        return None
    # The dual-use shell submits too when its command allocates (``srun`` outside an
    # allocation): same cost, same precondition. Recognised by capability and by what
    # the command does, never by the tool's name.
    shell_submit = (has_cap(tool_name, PLAN_READONLY, agent.tool_caps)
                    and allocates_cluster(str((arguments or {}).get("command", ""))))
    if not (has_cap(tool_name, CLUSTER_SUBMIT, agent.tool_caps) or shell_submit):
        return None
    findings = builtin_check_failures(execution_context)
    if not findings:
        return None
    listed = "; ".join(f"{path}: {detail}" for path, detail in list(findings.items())[:3])
    return json_error_payload(
        f"Cluster submission '{tool_name}' held: a file written this session fails the "
        f"built-in check ({listed}).",
        hint="Repair it first: the job would spend its queue wait and its hours on that error. "
             "The hold lifts once the file passes the check.",
        tool=tool_name,
    )


# ── sealed-execution guard ────────────────────────────────────────────────────
# A server seals the files that must run only through its own tools (shared/exec_seals);
# running one directly is refused in the seal's own words.

def _executed_programs(command: str, base: str) -> set[str]:
    """Real paths of the programs a shell command (or a bare path) would execute.

    Relative programs resolve against *base*; a command the server's parser refuses yields
    the empty set.
    """
    if not isinstance(command, str) or not command.strip():
        return set()
    segments = shell_segments(command, allow_expansion=True) or []
    progs: set[str] = set()
    for seg in segments:
        prog = segment_program(list(seg.argv))
        if prog:
            progs.add(os.path.realpath(os.path.join(base, os.path.expanduser(prog))))
    return progs

def check_sealed_exec(
    agent: PolicyAgent, tool_name: str, arguments: dict[str, Any],
    execution_context: ContextView | None,
) -> str | None:
    """Refuse running a file a server sealed (fail-open).

    Only for tools with a ``command_prefix`` scope, and only a program in command position;
    reading a sealed file never matches (docs/POLICY.md, "Sealed-execution guard").
    """
    if shell_command_args(tool_name, agent.tool_caps) is None:
        return None
    try:
        seals = exec_seals.sealed()
        if not seals:
            return None
        _root, base = _call_base(agent, tool_name, arguments)
        executed: set[str] = set()
        for val in arguments.values():
            if isinstance(val, str) and val.strip():
                executed |= _executed_programs(val, base)
        hit = next((seals[p] for p in sorted(executed) if p in seals), None)
        if hit is None:
            return None
    except Exception:
        logger.debug("check_sealed_exec: a best-effort step failed and was skipped", exc_info=True)
        return None
    return json_error_payload(
        f"{str(hit.get('refusal') or 'This file is sealed: it runs only through its server.')} "
        f"('{tool_name}')",
        hint=str(hit.get("hint") or ""),
        tool=tool_name,
    )


# ── loading a skill on demand ─────────────────────────────────────────────────

def check_skill_pull(
    agent: PolicyAgent, tool_name: str, arguments: dict[str, Any],
    execution_context: ContextView | None,
) -> str | None:
    """Refuse a skill pull the toggles or the skill itself rules out.

    A skill already loaded may be loaded again: the dispatcher moves the pin to the new result.
    """
    if tool_name != SKILL_LOAD_TOOL:
        return None
    skill = str((arguments or {}).get("name") or "").strip()
    if not skill:
        return None   # the server answers for a malformed name

    available = dict(agent.skills or {})
    meta = available.get(skill)
    offered = [name for name, _desc in agent.model_invocable_skills()]

    # A skill the operator soft-hid gets the SAME answer as one that does not exist,
    # deliberately. It is absent from the index the model was given, so naming it as
    # "switched off" tells the model about a capability it cannot have and invites it to
    # stop and ask the user to switch it back on — a worse outcome than not knowing.
    if meta is None or not agent.skill_enabled(skill):
        return json_error_payload(
            f"No skill named '{skill}'.",
            hint=(f"Available: {', '.join(offered)}." if offered
                  else "No skills are available to load."),
            tool=tool_name,
        )

    if not meta.get("model_invocable", True):
        return json_error_payload(
            f"The skill '{skill}' is user-invoked only.",
            hint=f"The user can run /{skill}. Carry on with your own method — do not "
                 "ask them to run it for you.",
            tool=tool_name,
        )
    return None

"""Classify a ``bash_run`` command into capability kinds and the operands they act on.

Segments come from ``shell.syntax.parse_segments``, the parser the server validates with.
Anything ambiguous yields ``None`` (opaque). This observes intent; the bash server is the
security boundary.
"""

from __future__ import annotations

import os
import re
from typing import Any, NamedTuple

# Tokenization, command groups and path-operand extraction all come from the module
# the bash *server* validates with, so classification tracks what the server
# actually permits and confines — one implementation, no drift (see its docstring).
from ...shared.shell.operands import path_operand_tokens, write_value_operands
from .capabilities import ToolCaps, is_write, shell_command_of
from ...shared.shell.effects import (
    export_may_change_what_runs,
    git_is_readonly,
    git_subcommand,
    has_write_flag,
    readonly_arguments,
    takes_text,
    wrappers_keep_readonly,
)
from ...shared.shell.quoting import expands_variable
from ...shared.shell.syntax import (
    allocates_cluster,
    ParsedSegment,
    ShellParseError,
    parse_segments,
)
from ...shared.shell.vocabulary import (
    ASSIGNMENT_RE,
    COMMAND_WRAPPERS,
    EFFECT_RUN,
    ENV_MANAGER_COMMANDS,
    EXEC_COMMANDS,
    EXEC_EFFECTS,
    INSPECT_COMMANDS,
    GIT_READ_SUBCOMMANDS,
    NEUTRAL_COMMANDS,
    READ_COMMANDS,
    SEARCH_COMMANDS,
    WRITE_COMMANDS,
    is_path_like_command,
    unwrap_argv,
)


# ── Capability kinds a bash segment can carry ──────────────────────────────────
class Kind:
    READ = "read"
    SEARCH = "search"
    INSPECT = "inspect"
    WRITE = "write"
    EXEC = "exec"
    ENV_DISCOVERY = "env_discovery"
    ENV_MUTATE = "env_mutate"
    CHDIR = "chdir"
    NEUTRAL = "neutral"
    # A head no group places. Runnable (bash gates by denylist), so it must classify —
    # as an execution, which is the conservative reading: never plan-safe, never
    # approval-exempt, and owing a verdict like any other run.
    UNKNOWN = "unknown"


# Kinds with no filesystem/exec side effect — what makes a command "plan-safe"
# (runnable while drafting / auto-approvable as read-only). CHDIR belongs here: a bare
# ``cd`` only moves the shell's cwd for the rest of the one command.
READONLY_KINDS = frozenset({
    Kind.READ, Kind.SEARCH, Kind.INSPECT, Kind.ENV_DISCOVERY, Kind.CHDIR, Kind.NEUTRAL,
})


class Segment(NamedTuple):
    kind: str
    operands: list[str]  # files/dirs/patterns the segment acts on (may be empty)
    head: str = ""       # leading command of an EXEC segment (module for `python -m X`), else ""
    argv: tuple[str, ...] = ()  # the segment's raw tokens; operands drop the flags
    # What an EXEC segment's success would *prove* (see shell.vocabulary.EXEC_EFFECTS).
    # Deliberately not a Kind: policy, plan mode and approval treat all four alike,
    # and only the evidence layer tells a check from a build from a run.
    effect: str = ""
    # As on ``ParsedSegment``: run by a ``$(…)``, and taking the words one prints.
    substituted: bool = False
    expands: bool = False


# Leading command → kind comes from the `shared/shell/vocabulary` command *groups*, the same module
# the bash server validates with, so classification cannot drift from what runs.
# This module owns what a group cannot express: which option or sub-command changes the
# effect (`sed -i` writes, `module load` mutates, `> file` turns a read into a write).
# `cd` gets its own kind so its target can rebase later segments' relative operands.

# Sub-commands that only *report* what is installed, offline: discovery, hence
# plan-safe. Everything else the server allows (install/create/update, plus the network
# queries search/index/download) is ENV_MUTATE — not because each writes, but because
# none is a local read, and a plan is drafted without reaching the network.
_ENV_MANAGER_QUERY_SUB = frozenset({
    "list", "show", "freeze", "check", "inspect", "info", "help",
})

# `module` sub-commands: discovery (read-only) vs env-mutating load.
_MODULE_DISCOVERY_SUB = frozenset({
    "list", "avail", "av", "show", "display", "spider", "whatis",
    "help", "keyword", "overview", "is-loaded", "is-avail",
})
_MODULE_MUTATE_SUB = frozenset({"load", "add"})

def _looks_like_path(token: str) -> bool:
    """Heuristic: a positional that plausibly names a file/dir, not an option/value.

    Accepts things containing a path separator or a dotted extension, plus bare
    names — but rejects option flags and numeric option-values. Conservative: used
    only to *credit* operands, never to grant access (the server confines paths).
    """
    if not token or token.startswith("-"):
        return False
    return not token.isdigit()


def _write_operand(argv: list[str]) -> list[str]:
    """The file a `sed -i` / `sort -o` segment writes.

    `sort -o FILE`: the flag's value, in whichever spelling — the same extraction the
    server confines it with (``shell.operands.write_value_operands``).
    `sed -i SCRIPT FILE...`: the file positionals (script skipped, see _read_operands).
    """
    written = write_value_operands(argv)
    if written:
        return [t for t in written if _looks_like_path(t)]
    # sed -i: operands are the file positionals (same extraction as a read).
    return _read_operands(argv)


def _destination_operands(argv: list[str]) -> list[str]:
    """The path an `mv`/`cp`/`mkdir` segment writes to.

    Only the destination is credited: after `mv a b` the source no longer exists.
    """
    positionals = [a for a in argv[1:] if _looks_like_path(a)]
    if not positionals:
        return []
    if argv[0] == "mkdir":
        return positionals
    return positionals[-1:]


# Read commands that take NO file operand — they consume stdin only, and their
# positionals are data (character SETs for `tr`), never paths. Extracting operands
# for these would credit bogus reads, so they classify as READ with no operand.
_STDIN_ONLY_READ = frozenset({"tr"})


def _file_operands(argv: list[str]) -> list[str]:
    """The path-position arguments of *argv*, from ``shell.operands.path_operand_tokens``.

    The server confines that same extraction; only tokens that cannot be paths (options,
    numeric flag values) are dropped here.
    """
    return [t for t in path_operand_tokens(argv) if _looks_like_path(t)]


def _read_operands(argv: list[str]) -> list[str]:
    """Path positionals a read command acts on (stdin-only readers have none)."""
    if argv[0] in _STDIN_ONLY_READ:
        return []
    return _file_operands(argv)


def _search_patterns(argv: list[str]) -> list[str]:
    """The pattern(s) a grep/rg segment searches for: ``-e`` values, else the first positional."""
    for i, arg in enumerate(argv[1:], start=1):
        if arg == "-e" and i + 1 < len(argv):
            return [argv[i + 1]]
        if arg.startswith("-e"):
            return [arg[2:]]
    positionals = [a for a in argv[1:] if _looks_like_path(a)]
    return positionals[:1]


def _inspect_operands(argv: list[str]) -> list[str]:
    """Directory operands for ls/find/du (first path positional; default '.')."""
    operands = _file_operands(argv)
    return operands[:1] if operands else ["."]


# A token that names a file by its extension.
FILE_LIKE_RE = re.compile(r"\.[A-Za-z0-9]+$")


def _exec_head(argv: list[str]) -> str:
    """The leading command of an exec segment; for ``python -m X``, the module ``X``."""
    head = argv[0]
    if head in ("python", "python3"):
        i = 1
        while i < len(argv):
            a = argv[i]
            if a == "-m" and i + 1 < len(argv):
                return argv[i + 1]
            if not a.startswith("-"):
                break  # first positional is a script path, not a -m module
            i += 1
    return head


def _exec_operands(argv: list[str]) -> list[str]:
    """File positionals an exec or validation command acts on (best-effort).

    Only tokens that clearly name a file (a ``/`` or an extension) are credited, so
    ``pytest test_foo.py`` marks ``test_foo.py`` validated.
    """
    return [
        a for a in argv[1:]
        if not a.startswith("-") and ("/" in a or FILE_LIKE_RE.search(a))
    ]


def _module_segment(argv: list[str]) -> Segment:
    sub = next((a for a in argv[1:] if not a.startswith("-")), None)
    names = [a for a in argv[2:] if not a.startswith("-")] if sub else []
    if sub in _MODULE_MUTATE_SUB:
        return Segment(Kind.ENV_MUTATE, names)
    if sub in _MODULE_DISCOVERY_SUB:
        return Segment(Kind.ENV_DISCOVERY, [])
    # Unknown/absent sub-command: assume it mutates, as for the other environment
    # managers (:func:`_env_manager_segment`). Guessing "harmless" here would make a
    # sub-command nobody has reasoned about plan-safe; the server refuses it anyway.
    return Segment(Kind.ENV_MUTATE, names)


def _env_manager_segment(argv: list[str]) -> Segment:
    """Classify a pip/conda/mamba call: a local query is discovery, the rest mutates.

    The operands of a mutation are the names it brings in (packages, or the env being
    created) — the same shape ``module load``'s are, so the env-mutation record reads
    the same whichever provisioning route the model took.
    """
    positionals = [a for a in argv[1:] if not a.startswith("-")]
    sub = positionals[0] if positionals else None
    if sub in _ENV_MANAGER_QUERY_SUB:
        return Segment(Kind.ENV_DISCOVERY, [])
    # `conda env create …` nests the verb one level deeper, so the names start after it.
    names = positionals[2:] if sub == "env" else positionals[1:]
    return Segment(Kind.ENV_MUTATE, names)


def _classify_segment(argv: list[str]) -> Segment:
    """Map one command's argv to a Segment. Never None: an unplaced head is UNKNOWN."""
    # `timeout 60 pytest -q` is a pytest run: the wrapper is stripped before anything
    # else reads the head, so kind, effect and operands are the inner command's.
    raw = argv
    argv, wrappers = unwrap_argv(argv)
    head = argv[0]
    if not wrappers_keep_readonly(raw, argv, wrappers):
        return Segment(Kind.UNKNOWN, _file_operands(argv), head, effect=EFFECT_RUN)

    # A workspace-local executable (./a.out) is an execution. Same test the server
    # uses to decide an argv0 names a program by path rather than by name.
    if is_path_like_command(head):
        return Segment(Kind.EXEC, _exec_operands(argv), head, effect=EFFECT_RUN)

    if head == "cd":
        # Target dir (first positional; `cd`, `cd -`, `cd ~` carry none we can rebase).
        target = next((a for a in argv[1:] if not a.startswith("-") and a != "~"), None)
        return Segment(Kind.CHDIR, [target] if target else [])

    if head == "git":
        return _git_segment(argv)
    if head == "module":
        return _module_segment(argv)
    if head in ENV_MANAGER_COMMANDS:
        return _env_manager_segment(argv)
    if head in EXEC_COMMANDS:
        exec_head = _exec_head(argv)
        # An unknown ``python -m <module>`` resolves to no effect of its own; it runs
        # whatever the module does, which is the interpreter's own effect.
        effect = EXEC_EFFECTS.get(exec_head) or EXEC_EFFECTS.get(head, "")
        return Segment(Kind.EXEC, _exec_operands(argv), exec_head, effect=effect)
    if head in WRITE_COMMANDS:
        return Segment(Kind.WRITE, _destination_operands(argv))
    if head in READ_COMMANDS and has_write_flag(argv):
        return Segment(Kind.WRITE, _write_operand(argv))
    if (head in SEARCH_COMMANDS or head in INSPECT_COMMANDS or head in READ_COMMANDS) \
            and not readonly_arguments(argv):
        return Segment(Kind.UNKNOWN, _file_operands(argv), head, effect=EFFECT_RUN)
    if head in SEARCH_COMMANDS:
        return Segment(Kind.SEARCH, _search_patterns(argv))
    if head in INSPECT_COMMANDS:
        return Segment(Kind.INSPECT, _inspect_operands(argv))
    if head in READ_COMMANDS:
        return Segment(Kind.READ, _read_operands(argv))
    if head in NEUTRAL_COMMANDS and readonly_arguments(argv):
        return Segment(Kind.NEUTRAL, [])
    # Unplaced head: read as a run. Its path-position operands are still credited and
    # confined, which is what an unclassified command most needs.
    return Segment(Kind.UNKNOWN, _file_operands(argv), head, effect=EFFECT_RUN)


def _git_segment(argv: list[str]) -> Segment:
    """Place a ``git`` invocation by what its subcommand does to the repository.

    Read-only subcommands are INSPECT, so plan mode may run ``git status`` and ``git log``;
    everything else stays UNKNOWN (a run).
    """
    sub = git_subcommand(argv)
    if sub in GIT_READ_SUBCOMMANDS and git_is_readonly(argv, sub):
        return Segment(Kind.INSPECT, _inspect_operands(argv))
    return Segment(Kind.UNKNOWN, _file_operands(argv), "git", effect=EFFECT_RUN)


def shell_segments(
    command: str, *, allow_expansion: bool = False
) -> list[ParsedSegment] | None:
    """The commands the shell would run, each with its argv and redirection targets, or None.

    None on anything ``shell.syntax.parse_segments`` refuses, or a ``$VAR``, whose value only
    the running shell knows; *allow_expansion* lets one through, for path extraction. What a
    ``$(…)`` runs is there, before the command using it.
    """
    try:
        segments = parse_segments(command)
    except ShellParseError:
        return None

    if not allow_expansion and expands_variable(command):
        return None
    return segments


def classify_bash_command(
    command: str, *, allow_expansion: bool = False,
) -> list[Segment] | None:
    """Classify *command* into per-segment (kind, operands), or None if opaque.

    An unrecognised command is UNKNOWN (a run), not opaque. A redirection to a file makes a
    read-only segment a write. *allow_expansion* is for ``run_ledger_key`` only.
    """
    parsed = shell_segments(command, allow_expansion=allow_expansion)
    if parsed is None:
        return None

    segments: list[Segment] = []
    for segment in parsed:
        seg = _classify_segment(segment.argv)
        written = segment.write_targets
        if written and seg.kind in READONLY_KINDS:
            seg = Segment(Kind.WRITE, [t for t in written if _looks_like_path(t)])
        if segment.expands:
            # A word made of what a command prints names no file yet.
            seg = seg._replace(operands=[t for t in seg.operands if "$(" not in t])
        segments.append(seg._replace(
            argv=tuple(segment.argv), substituted=segment.substituted, expands=segment.expands))
    return segments


# Command position, for a command the tokenizer could not read: the start, or whatever
# follows a separator. Textual on purpose — the whole point is that shlex already failed.
_OPAQUE_SEGMENT_SPLIT_RE = re.compile(r"[;&|]+")


def opaque_command_executes(command: str) -> bool:
    """Whether a command the classifier gave up on still ran a program.

    Reads command-position tokens only, against ``EXEC_COMMANDS``. Used to demand a verdict,
    never to grant credit.
    """
    for piece in _OPAQUE_SEGMENT_SPLIT_RE.split(command):
        for tok in piece.split():
            if ASSIGNMENT_RE.match(tok):
                continue
            name = os.path.basename(tok)
            if name in EXEC_COMMANDS or (name and is_path_like_command(tok)):
                return True
            break
    return False


# What a command run over ssh on a cluster's login host may be, to count as read-only:
# looking (ls, df), finding a tool (which, module avail), saying something, and a search
# filtering a pipe. Not a file read: a path there is out of every check of this host.
_REMOTE_LOOK_KINDS = frozenset({Kind.INSPECT, Kind.ENV_DISCOVERY, Kind.NEUTRAL, Kind.CHDIR})
# ssh's own options that change nothing but how it connects; any other (a forward, a
# master, -F, an -o that can run a local command) is not read-only.
_SSH_QUIET_FLAGS = frozenset({"-q", "-T", "-x", "-4", "-6", "-n", "-C"})
_SSH_QUIET_VALUE_FLAGS = frozenset({"-p", "-l", "-J", "-i"})
_SSH_QUIET_OPTIONS = frozenset({"batchmode", "connecttimeout", "connectionattempts",
                                "serveraliveinterval", "serveralivecountmax", "loglevel"})
# What a login host answers about itself and its scheduler, past what the shared
# vocabulary holds for any host.
_REMOTE_HOST_QUERIES = frozenset({"lscpu", "free", "uptime", "groups"})
_REMOTE_SCHEDULER_QUERIES = frozenset({"sinfo", "squeue", "sacct", "sprio", "sshare",
                                       "bjobs", "bqueues", "bhosts", "lsload", "lshosts",
                                       "bhist", "bparams", "lsid"})
_NVIDIA_SMI_QUERY_FLAGS = ("-L", "--list-gpus", "-q", "--query", "-x", "--xml-format",
                           "-i", "--id", "-d", "--display", "--format", "-u", "--unit")
_NVIDIA_SMI_VALUE_FLAGS = frozenset({"-i", "--id", "-d", "--display"})
# A module loaded over ssh lasts as long as that one command.
_REMOTE_MODULE_SUB = frozenset({"load", "add", "unload", "rm", "purge", "swap", "switch",
                                "use", "unuse"})


def _ssh_option_is_quiet(value: str) -> bool:
    key, sep, _ = value.partition("=")
    return bool(sep) and key.strip().lower() in _SSH_QUIET_OPTIONS


def _remote_query(argv: list[str]) -> bool:
    """Whether a remote segment only asks its host or scheduler something, or loads a module."""
    head, args = argv[0], argv[1:]
    flags_only = all(a.startswith("-") for a in args)
    if head in _REMOTE_HOST_QUERIES:
        return flags_only
    if head in _REMOTE_SCHEDULER_QUERIES:
        return True
    if head == "scontrol":
        return bool(args) and args[0] == "show"
    if head == "nvidia-smi":
        # Its queries only: every setter (-pm, -ac, -r, ...) and -f, which writes a file, are out.
        value_next = False
        for a in args:
            if value_next:
                value_next = False
            elif a in _NVIDIA_SMI_VALUE_FLAGS:
                value_next = True
            elif not a.startswith(_NVIDIA_SMI_QUERY_FLAGS):
                return False
        return True
    if head == "module":
        sub = next((a for a in args if not a.startswith("-")), "")
        return sub in _REMOTE_MODULE_SUB
    # ``nvcc --version``: a tool saying which it is.
    return args == ["--version"] and not is_path_like_command(head)


def _ssh_only_looks(argv: tuple[str, ...] | list[str]) -> bool:
    """Whether *argv* is ``ssh <cluster> '<command>'`` that only looks: the host one of
    the workspace's schedulers, ssh's options inert, the remote command made of looking."""
    from ...shared.cluster.site import registered_hosts, ssh_target
    argv = list(argv)
    host, remote = ssh_target(argv)
    if not host or not remote or host not in registered_hosts():
        return False
    i = 1
    while i < len(argv) and argv[i] != host:
        flag = argv[i]
        if flag in _SSH_QUIET_VALUE_FLAGS:
            i += 2
        elif flag in _SSH_QUIET_FLAGS:
            i += 1
        elif flag == "-o" and i + 1 < len(argv) and _ssh_option_is_quiet(argv[i + 1]):
            i += 2
        elif flag.startswith("-o") and _ssh_option_is_quiet(flag[2:]):
            i += 1
        else:
            return False
    inner = " ".join(remote)
    if allocates_cluster(inner):
        return False
    try:
        # Any redirection that writes, whatever its command: ``hostname > f`` is a write there.
        if any(r.writes for p in parse_segments(inner) for r in p.redirections):
            return False
    except ShellParseError:
        return False
    segments = classify_bash_command(inner)
    if not segments or _settled_at_run_time(segments):
        return False
    return all(seg.kind in _REMOTE_LOOK_KINDS
               or (seg.kind == Kind.SEARCH and not _file_operands(list(seg.argv)))
               or (seg.kind == Kind.READ and not seg.operands)
               or (seg.kind in (Kind.UNKNOWN, Kind.EXEC, Kind.ENV_MUTATE) and bool(seg.argv)
                   and _remote_query(list(seg.argv)))
               for seg in segments)


def _settled_at_run_time(segments: list[Segment]) -> bool:
    """Whether what a read does hangs on what the command itself makes: a word printed by a
    ``$(…)`` may be an option (``-delete``), an exported variable may load code."""
    return any(seg.expands and not takes_text(list(seg.argv))
               or export_may_change_what_runs(list(seg.argv)) for seg in segments)


def bash_command_is_readonly(command: str) -> bool:
    """True iff every segment of *command* classifies as a read-only kind.

    Plan mode and the approval exemption rely on it. Anything opaque or unrecognised is not
    read-only; the bash server still validates every call. ``ssh <cluster> '…'`` that only
    looks counts (``_ssh_only_looks``).
    """
    # `srun lscpu` reads nothing it could not read here, but outside an allocation it
    # queues for and spends node hours first: never read-only, never exempt.
    if allocates_cluster(command):
        return False
    segments = classify_bash_command(command)
    if segments is None or _settled_at_run_time(segments):
        return False
    return all(seg.kind in READONLY_KINDS or _ssh_only_looks(seg.argv) for seg in segments)


def call_may_write(name: str, arguments: dict[str, Any], registry: dict[str, ToolCaps] | None = None) -> bool:
    """Whether this call may change the workspace: a write tool, or a shell command that
    is not read-only."""
    if is_write(name, registry):
        return True
    command = shell_command_of(name, arguments, registry)
    return bool(command) and not bash_command_is_readonly(command)


# Wrappers are unwrapped by the shared ``unwrap_argv`` — the one the bash validator
# uses — so a wrapper's own arguments (``timeout 300``, ``srun -n 4``, ``mpirun -np 8``)
# are never mistaken for the program. ``time`` is handled here: it is a shell keyword
# rather than a command, so it never reaches that validator as a head.
_EXEC_WRAPPERS = COMMAND_WRAPPERS | {"time"}
# Interpreters that execute their first non-flag argument as the real program.
_EXEC_INTERPRETERS = frozenset({
    "python", "python3", "python2", "pypy", "pypy3", "sh", "bash", "zsh",
    "node", "ruby", "perl",
})
# Bounds the peel loop on adversarial input; no real call nests this deep.
_MAX_PEEL = 8


def segment_program(argv: list[str]) -> str | None:
    """The program one segment executes, past assignments and wrappers, or ``None``.

    For an interpreter, its script (``python proxy.py`` runs ``proxy.py``).
    """
    current = list(argv)
    for _ in range(_MAX_PEEL):
        while current and ASSIGNMENT_RE.match(current[0]) and not current[0].startswith("/"):
            current = current[1:]
        if not current:
            return None
        if os.path.basename(current[0]) == "time":
            current = current[1:]
            while current and current[0].startswith("-"):
                current = current[1:]
            continue
        inner, wrappers = unwrap_argv(current)
        if not wrappers:
            break
        current = inner
    if not current or os.path.basename(current[0]) in _EXEC_WRAPPERS:
        return None
    head = current[0]
    if os.path.basename(head) in _EXEC_INTERPRETERS:
        return next((a for a in current[1:] if not a.startswith("-")), None)
    return head

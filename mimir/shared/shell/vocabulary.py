"""The commands a shell line may hold, by what they do: read, write, run, refuse.

A classification, not a gate: the bash server refuses only ``DENIED_COMMANDS``, and the
client decides approval and plan-mode availability from the groups. Wrappers
(``timeout``, ``env``, ``srun``…) are looked through to the command they run.
"""

import os
import re
import shlex

# The command taxonomy, split by *effect* — read, search, inspect, write, execute,
# provision. It is a *classification*, not a gate: bash runs anything outside
# DENIED_COMMANDS, and these groups say what a command's effect is, which decides
# approval (read-only is waived) and plan-mode availability. A head in no group is
# still runnable — it classifies as unknown, hence always approval-gated.

# Build / execution. An interpreter or compiler takes a file operand exactly as ``cat``
# does, so ``python /tmp/evil.py`` is confined for the same reason ``cat /etc/passwd``
# is — and it additionally *executes* what it reads. The sandbox treats all four groups
# below identically; they are kept apart because what a green exit *proves* differs, and
# that difference is what the client's evidence layer keys off (see EXEC_EFFECTS).

# Checkers: they read the code, emit diagnostics, and exit non-zero when they found
# something. Nothing of the project runs, so there is no output for anyone to judge —
# the exit code is the whole finding. A compiler belongs here even when it emits an
# object: what it *reports* is diagnostics.
VALIDATOR_COMMANDS = frozenset({
    "gcc", "g++", "gfortran", "nvcc", "javac",
    "clang", "clang++", "icc", "icpc", "ifort", "ifx",
    # MPI compiler wrappers: they drive one of the compilers above. Named here so the
    # platform probe cannot advertise a toolchain whose runs owe no verdict.
    "mpicc", "mpicxx", "mpic++", "mpiCC", "mpifort", "mpif90", "mpif77",
    # Lint / typecheck / format, invocable by name or via ``python -m <tool>``. These
    # are the validator surface — there are no dedicated code-quality tools.
    "ruff", "pyflakes", "mypy", "black",
})

# Build drivers: they orchestrate compilers over a whole project. A Makefile recipe is
# effectively arbitrary execution, but no more so than the gcc already above, and like a
# compiler it is judged by its exit code — a build either produced its artefacts or said
# why not. TeX is a build for the same reason: it compiles a document.
BUILD_COMMANDS = frozenset({
    "make", "cmake", "pmake", "ninja", "meson",
    "pdflatex", "latex", "xelatex", "lualatex", "pdftex", "tex",
    "bibtex", "biber", "makeindex", "latexmk", "dvips", "dvipdf",
})

# Executions proper: they run the project's code, so exit 0 means the program reached
# its end and nothing more. What it printed is the result, and only a reader can say
# whether that result is right. A test runner is here, not above: a suite is a run
# judged on its own output, however green it exits.
RUN_COMMANDS = frozenset({
    "python", "python3", "java", "node", "pytest", "ctest",
})

# ``source env.sh`` runs the file's contents in the *current* shell, so the rest of the
# chain sees the environment it sets — which is why './env.sh' cannot replace it. It
# executes what it reads, like every entry above, and its file operand is confined the
# same way. The ``.`` spelling stays refused (see SHELL_INTERPRETERS). What it proves about
# the project, though, is nothing: it is preparation, not evidence.
ENV_SETUP_COMMANDS = frozenset({"source"})

EXEC_COMMANDS = (
    VALIDATOR_COMMANDS | BUILD_COMMANDS | RUN_COMMANDS | ENV_SETUP_COMMANDS
)

# head → which of the four groups it belongs to, for the client's evidence layer. Kept
# here beside the groups so a command added to one of them cannot be forgotten in the
# mapping; the sandbox side keeps consulting ``EXEC_COMMANDS`` alone.
EFFECT_VALIDATE: str = "validate"
EFFECT_BUILD: str = "build"
EFFECT_RUN: str = "run"
EFFECT_ENV_SETUP: str = "env_setup"

EXEC_EFFECTS = {
    **{c: EFFECT_VALIDATE for c in VALIDATOR_COMMANDS},
    **{c: EFFECT_BUILD for c in BUILD_COMMANDS},
    **{c: EFFECT_RUN for c in RUN_COMMANDS},
    **{c: EFFECT_ENV_SETUP for c in ENV_SETUP_COMMANDS},
    # Reached only as ``python -m py_compile``: a checker with no command of its own,
    # so it is deliberately absent from EXEC_COMMANDS (nothing should file it as a bare
    # head) while still being named here, where effects are read.
    "py_compile": EFFECT_VALIDATE,
}

# Package/env provisioning. Kept apart from EXEC_COMMANDS ("compiles or runs the
# project's code") because these mutate the *interpreter environment* instead. They
# still take file operands (requirements file, local wheel, env YAML, ``pip install .``)
# so they are path-sensitive; what they install lands in site-packages, outside the
# workspace by construction, governed by the approval prompt rather than this module.
ENV_MANAGER_COMMANDS = frozenset({
    "conda", "conda3", "mamba", "mamba3", "pip", "pip3",
})

# ``sed`` and ``sort`` sit here, not in WRITE: they only write when carrying an
# in-place/output flag, which the client detects per call (a group cannot express
# "depends on a flag").
READ_COMMANDS = frozenset({
    "cat", "head", "tail", "nl", "sed", "wc", "cut", "sort", "uniq", "comm",
    "tr", "fold", "column", "cksum", "md5sum", "sha256sum",
    # These open the file they are given, unlike the no-ops below whose args are words.
    "stat", "file",
})
SEARCH_COMMANDS = frozenset({"grep", "rg"})
INSPECT_COMMANDS = frozenset({"ls", "find", "du"})
# ``git`` is placed by its subcommand: these only read the repository (anything that
# writes, moves a ref, touches the worktree or a remote, and ``config``, is absent).
GIT_READ_SUBCOMMANDS = frozenset({
    "status", "log", "diff", "show", "branch", "tag", "remote",
    "rev-parse", "rev-list", "ls-files", "ls-tree", "cat-file",
    "blame", "describe", "shortlog", "whatchanged", "reflog", "grep",
})
# git's own flags that consume the token after them; skipped when looking for the
# subcommand so ``git -C /repo status`` is still a status.
GIT_VALUE_FLAGS = frozenset({"-C", "--git-dir", "--work-tree", "--namespace", "-c"})
# Unconditional writes. ``chmod`` writes a file's *mode* rather than its contents and is
# here for one reason: a script arriving without the x bit (fresh checkout, or one the
# agent just wrote) otherwise dead-ends on "Permission denied" with no allowed command
# that fixes it. It grants no new *kind* of power — ``python f.py``, ``make`` and a
# compiled ``./a.out`` already execute workspace code.
WRITE_COMMANDS = frozenset({"mv", "cp", "mkdir", "chmod"})
# No side effect, and no discovery evidence either. The no-ops are what makes a
# capability probe expressible end to end (``which pdflatex || true``).
NEUTRAL_COMMANDS = frozenset({
    "pwd", "echo", "which", "basename", "dirname", "realpath", "df",
    "true", "false", ":",
    # Prints its format and arguments, like ``echo``: they are text, and a script
    # passed line by line would otherwise have every quoted line judged as a path.
    "printf",
    # Read and set the environment. Their arguments are words (``VAR=value``), not
    # paths, and unlike ``env`` neither can run a command; an ``export`` holds only
    # for the rest of the one chain, which is fresh per call.
    "printenv", "export",
    # What the host and the user are, and a sequence of numbers. ``date`` and ``hostname``
    # set with some arguments: ``effects.readonly_arguments`` tells those apart.
    "nproc", "uname", "arch", "whoami", "id", "seq", "date", "hostname",
})

# ── What bash refuses outright ─────────────────────────────────────────────────
#
# Everything not named below runs, subject to the user's approval prompt and to path
# confinement. These three sets are the exceptions, each for its own structural reason,
# and each rejection names the route that replaces it.

# They execute a command this validator never sees, which would void segmentation —
# and with it path confinement and every classification keyed on the head. Refused in
# any spelling, including by absolute path and behind a wrapper. ``source`` is the
# deliberate exception (ENV_SETUP_COMMANDS): its operand is a *file*, confined like any
# other path. Only the readable spelling is offered, so ``.`` stays here.
SHELL_INTERPRETERS = frozenset({
    "bash", "sh", "zsh", "ksh", "dash", "csh", "tcsh", "fish",
    "eval", "exec", ".", "command", "builtin", "sudo", "su", "doas",
})

# The shell's own compound commands. Split into segments, their bodies read as commands
# whose head is a keyword (``then rm -rf x``): nothing would judge what runs as what it
# is. A chain says the same thing in words this validator reads.
COMPOUND_KEYWORDS = frozenset({
    "if", "then", "elif", "else", "fi", "for", "while", "until", "do", "done",
    "case", "esac", "select", "function", "coproc", "{", "}", "[[", "]]",
})

# Destroy data outside any notion of a workspace, or repartition the machine. No
# approval prompt makes these reviewable from a command line, and no coding task needs
# them. (``rm``/``rmdir`` are deliberately NOT here: destructive but reviewable, so they
# run under the approval prompt with their operands confined.)
DESTRUCTIVE_COMMANDS = frozenset({
    "shred", "dd", "mkfs", "fdisk", "parted", "swapoff", "mkswap",
})

# Job submission has one route: the typed HPC tools, which return the background-job
# descriptor the client's watcher polls. A second route through bash would submit jobs
# nothing tracks. Cancellation goes the same way, to a tool that takes one job the user
# owns: `scancel -u me` or `bkill 0` would cancel far more than one card shows. LSF's
# `bsub` (interactive `-I`/`-Is` included) and `bkill` are the same acts.
CLUSTER_SUBMIT_COMMANDS = frozenset({"sbatch", "salloc", "scancel", "bsub", "bkill"})

DENIED_COMMANDS = (
    SHELL_INTERPRETERS | COMPOUND_KEYWORDS | DESTRUCTIVE_COMMANDS | CLUSTER_SUBMIT_COMMANDS
)


# A shell ``VAR=value`` assignment word.
ASSIGNMENT_RE = re.compile(r"^[A-Za-z_]\w*=")

# ── Wrappers: commands whose argument list is another command ──────────────────
#
# ``timeout 60 pytest -q`` is a pytest run, and must be validated and classified as
# one. Unwrapping is what lets these through without letting them smuggle anything: the
# inner head is re-tested against DENIED_COMMANDS at every layer, so ``timeout 5 bash
# -c x`` is refused on ``bash``.

# Wrapper flags that take a separate value, which must be skipped with the flag or the
# value would be mistaken for the inner command. Glued (``-n1``) and ``=`` forms need no
# entry — they are one token.
_WRAPPER_VALUE_FLAGS = {
    "timeout": ("-k", "--kill-after", "-s", "--signal"),
    "nice": ("-n", "--adjustment"),
    "ionice": ("-c", "--class", "-n", "--classdata", "-p", "--pid"),
    "stdbuf": ("-i", "--input", "-o", "--output", "-e", "--error"),
    "xargs": ("-I", "-i", "--replace", "-n", "--max-args", "-L", "-P", "--max-procs",
              "-d", "--delimiter", "-E", "-s", "--max-chars", "-a", "--arg-file"),
    "nohup": (),
    "env": (),
    "srun": ("-n", "--ntasks", "-N", "--nodes", "-c", "--cpus-per-task",
             "-p", "--partition", "-t", "--time", "-J", "--job-name",
             "-A", "--account", "-w", "--nodelist", "--gres", "--mem",
             "--ntasks-per-node", "--cpu-bind", "-o", "--output", "-e", "--error"),
    "mpirun": ("-n", "-np", "--n", "--np", "-c", "-N", "--host", "--hostfile",
               "--machinefile", "--map-by", "--bind-to", "-x"),
    "mpiexec": ("-n", "-np", "--n", "--np", "-c", "-N", "--host", "--hostfile",
                "--machinefile", "--map-by", "--bind-to", "-x"),
    # GNU time (bash's keyword takes only -p), setsid, and the pipeline's negation.
    "time": ("-f", "--format", "-o", "--output"),
    "setsid": (),
    "!": (),
}
COMMAND_WRAPPERS = frozenset(_WRAPPER_VALUE_FLAGS)

# Wrappers whose first bare positional is their own argument, not the command:
# ``timeout 5s cmd``. Recognised by shape (a duration), so ``timeout cmd`` — invalid
# anyway — does not silently eat the command.
_WRAPPER_LEADING_DURATION = frozenset({"timeout"})
_DURATION_RE = re.compile(r"^\d+(?:\.\d+)?[smhd]?$")

# A wrapper chain deeper than this is not a shape any real call has; the bound is what
# keeps unwrapping terminating on adversarial input.
_MAX_UNWRAP_DEPTH = 4


def _unwrap_once(argv: list[str]) -> list[str] | None:
    """The command *argv* wraps, or None when argv[0] is not a wrapper (or wraps nothing)."""
    if not argv:
        return None
    if ASSIGNMENT_RE.match(argv[0]):
        # 'A=1 cmd' runs cmd; assignments alone wrap nothing.
        return next((argv[i:] for i, tok in enumerate(argv) if not ASSIGNMENT_RE.match(tok)), None)
    head = os.path.basename(argv[0]) if is_path_like_command(argv[0]) else argv[0]
    if head not in COMMAND_WRAPPERS:
        return None
    value_flags = _WRAPPER_VALUE_FLAGS[head]
    took_duration = False
    i, n = 1, len(argv)
    while i < n:
        tok = argv[i]
        if head == "env" and (tok in ("-S", "--split-string") or tok.startswith("--split-string=")
                              or (tok.startswith("-S") and len(tok) > 2)):
            # 'env -S "cmd args"' splits its value into the command, as env does.
            if tok in ("-S", "--split-string"):
                value, rest = (argv[i + 1] if i + 1 < n else ""), argv[i + 2:]
            else:
                value, rest = tok.split("=", 1)[1] if "=" in tok else tok[2:], argv[i + 1:]
            try:
                split = shlex.split(value)
            except ValueError:
                split = value.split()
            return (split + rest) or None
        if tok.startswith("-") and tok != "-":
            i += 2 if tok in value_flags and i + 1 < n else 1
            continue
        # 'env A=B cmd': assignments precede the command.
        if head == "env" and "=" in tok and not tok.startswith("="):
            i += 1
            continue
        if head in _WRAPPER_LEADING_DURATION and not took_duration and _DURATION_RE.match(tok):
            took_duration = True
            i += 1
            continue
        break
    inner = argv[i:]
    # No inner command: the wrapper is doing its own job ('env' prints the environment).
    return inner or None


def unwrap_argv(argv: list[str]) -> tuple[list[str], list[str]]:
    """(*argv* with its wrappers and leading assignments stripped, the heads stripped).

    Callers validate and classify the returned argv as if the wrappers were not there,
    which is what the shell effectively does — while the wrapper list lets a caller that
    cares (a rejection message) name what it went through.
    """
    wrappers: list[str] = []
    current = list(argv)
    for _ in range(_MAX_UNWRAP_DEPTH):
        inner = _unwrap_once(current)
        if inner is None:
            break
        wrappers.append(current[0])
        current = inner
    return current, wrappers


# They signal every process of the user a pattern matches, this session's and others'.
_SIGNAL_BY_NAME_COMMANDS = frozenset({"pkill", "killall"})


def signals_unnamed_processes(argv: list[str]) -> bool:
    """Whether *argv* stops processes it does not name by id: those a pattern matches
    (``pkill``, ``… | xargs kill``) or all the user's (``kill -9 -1``)."""
    inner, wrappers = unwrap_argv(argv)
    head = os.path.basename(inner[0]) if inner else ""
    if head in _SIGNAL_BY_NAME_COMMANDS:
        return True
    # A first '-1' is the signal's number; after it, it is the pid that means all.
    return head == "kill" and ("xargs" in wrappers or "-1" in inner[2:])


def denied_command(argv0: str) -> str | None:
    """The denylisted name *argv0* resolves to, or None.

    Matches by basename too, so ``/bin/bash`` is the ``bash`` that is refused.
    """
    if not argv0:
        return None
    for name in (argv0, os.path.basename(argv0)):
        if name in DENIED_COMMANDS:
            return name
    return None


# What may appear as a nested command (``find … -exec CMD {} \;``). Writers, execs and
# provisioners stay out: a nested command's operands include the ``{}`` placeholder,
# which no caller can resolve, so a nested write goes somewhere unknowable. Reading one
# is harmless — worst case, some file inside the allowed roots is read.
READONLY_NESTED_COMMANDS = frozenset(
    READ_COMMANDS | SEARCH_COMMANDS | INSPECT_COMMANDS | NEUTRAL_COMMANDS
)

# The commands whose arguments are *not* paths: their operands are words (``echo
# $HOME``), or character sets (``tr 'a-z' 'A-Z'``). Listing the exceptions rather than
# the path-takers is what makes an unknown command's operands confined by default —
# with a denylist, an unlisted head is the common case, and a head nobody classified is
# exactly the one whose operands most need the confinement. ``realpath`` is a no-op
# whose argument *is* a path, and ``date -r``/``-f`` read one, hence their exclusion.
PATH_INSENSITIVE_COMMANDS = frozenset((NEUTRAL_COMMANDS - {"realpath", "date"}) | {"tr"})


def is_path_like_command(argv0: str) -> bool:
    """True if *argv0* references a program by path (``./a.out``) rather than name.

    Existence is intentionally not checked: validation runs before a chained
    compile step has produced the binary. Such a command executes whatever it
    points at, so its own operands are path-sensitive too. An assignment names none.
    """
    return bool(argv0) and os.sep in argv0 and not ASSIGNMENT_RE.match(argv0)

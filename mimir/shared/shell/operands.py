"""Which paths a command's arguments name, resolved against where it runs.

The bash server confines them and the client prompts for those outside: one reading for
both. Whether a path is allowed is the caller's decision.
"""

import fnmatch
import os

from .vocabulary import (
    GIT_VALUE_FLAGS,
    PATH_INSENSITIVE_COMMANDS,
    is_path_like_command,
    unwrap_argv,
)


def _may_match_parent(part: str) -> bool:
    """Whether the glob *part* could match '..' (bash before 5.2 lets '.*' do so)."""
    return (part.startswith(".") and part != ".." and any(c in part for c in "*?[")
            and fnmatch.fnmatchcase("..", part))


def normalize_path_arg(raw_arg: str, cwd: str) -> str | None:
    """The real path a path-like argument names, against *cwd*; None for options, ``-`` and URLs."""
    arg = (raw_arg or "").strip()
    if not arg or arg == "-":
        return None
    if arg.startswith("-"):
        return None
    if "://" in arg:
        return None

    expanded = os.path.expanduser(os.path.expandvars(arg))
    # A glob part starting with '.' ('.*', '.?') matches '..' in bash before 5.2, so it
    # is read as the parent it may name.
    expanded = os.sep.join(".." if _may_match_parent(part) else part
                           for part in expanded.split(os.sep))
    if os.path.isabs(expanded):
        return os.path.realpath(expanded)
    return os.path.realpath(os.path.abspath(os.path.join(cwd, expanded)))


# Flags whose *value* is a pattern or a script — text, never a path to open.
# Skipping their value is what stops `grep -e /etc/passwd f.txt` from being read as
# a request for /etc/passwd when it is really a string to search for.
_TEXT_VALUE_FLAGS = {
    "grep": ("-e", "--regexp"),
    "rg": ("-e", "--regexp"),
    "sed": ("-e", "--expression"),
}

# Flags whose value IS a file the command opens (a pattern file, a sed script).
# They must stay path operands, or `rg -f /etc/patterns` would read out of bounds.
_FILE_VALUE_FLAGS = ("-f", "--file")

# Commands whose first bare positional is a pattern/script rather than a file:
# `grep foo bar.py`, `sed 's/a/b/' f.py`. Dropping it is what keeps a search for
# the *string* "/etc/passwd" from being mistaken for a read of that file. Only the
# first is dropped, and only when no -e/-f supplied the pattern instead.
_LEADING_PATTERN_COMMANDS = ("grep", "rg", "sed")

# Flags whose value is a file the command writes, so the glued form (``-o/tmp/x``,
# ``--output-file=...``) is confined like the separate one. Read paths (``-I``, ``-L``)
# stay unconfined on purpose; add only write flags here.
WRITE_VALUE_FLAGS_BY_CMD = {
    "gcc": ("-o",), "g++": ("-o",), "gfortran": ("-o",), "nvcc": ("-o",),
    "javac": ("-d", "-s", "-h"),
    "sort": ("-o", "--output"),
    "ruff": ("--output-file",),
    "mypy": ("--junit-xml", "--cache-dir"),
    "pytest": ("--junitxml", "--junit-xml"),
    **{cmd: ("-output-directory", "--output-directory", "-jobname", "--jobname",
             "-output-format", "-aux-directory", "--aux-directory")
       for cmd in ("pdflatex", "latex", "xelatex", "lualatex", "pdftex", "tex",
                   "latexmk")},
    "makeindex": ("-o", "-t", "-l"),
    "bibtex": ("-o",),
    "biber": ("--outfile", "--output-file", "--output-directory"),
    "dvips": ("-o",),
    "dvipdf": ("-o",),
    "cmake": ("-B",),
}


def write_value_operands(argv: list[str]) -> list[str]:
    """Raw values of *argv*'s write flags, in either spelling.

    ``-o out.o`` (separated), ``-oout.o`` (glued short) and ``--output-file=out.txt``
    (glued long) all yield ``out.o``/``out.txt``. Returned as raw tokens like every
    other operand, for the caller to resolve and judge.
    """
    if not argv:
        return []
    flags = WRITE_VALUE_FLAGS_BY_CMD.get(argv[0], ())
    if not flags:
        return []
    out: list[str] = []
    i, n = 1, len(argv)
    while i < n:
        arg = argv[i]
        for flag in flags:
            if arg == flag:
                if i + 1 < n:
                    out.append(argv[i + 1])
                    i += 1
                break
            if arg.startswith(flag + "="):
                out.append(arg[len(flag) + 1:])
                break
            # Glued short flag ('-oout.o'). Long flags need the '=' form above: '--o'
            # is a prefix of unrelated long options, so gluing without '=' is not a
            # spelling any of these tools accept.
            if not flag.startswith("--") and arg.startswith(flag) and len(arg) > len(flag):
                out.append(arg[len(flag):])
                break
        i += 1
    return [t for t in out if t and not t.startswith("-")]


def path_operand_tokens(argv: list[str]) -> list[str]:
    """The arguments of *argv* in path position, command-family aware (a grep pattern is text).

    Conservative: a token that might be a path is kept; write-flag values
    (:data:`WRITE_VALUE_FLAGS_BY_CMD`) are included.
    """
    if not argv:
        return []
    head = argv[0]
    # A program named by path (``./a.out``, ``../tools/x.sh``) is itself a path this
    # call opens — the most consequential one, since it is what executes — so it gets
    # the same treatment as any other operand rather than being skipped as argv[0].
    leading_path = [head] if is_path_like_command(head) else []
    text_flags = _TEXT_VALUE_FLAGS.get(head, ())
    saw_text_flag = False
    positionals: list[str] = []
    files_from_flags: list[str] = []

    i, n = 1, len(argv)
    while i < n:
        arg = argv[i]
        if arg.startswith("-"):
            if arg in text_flags:
                saw_text_flag = True
                i += 2  # the value is the pattern/script
                continue
            if any(arg.startswith(f) and len(arg) > len(f) for f in text_flags):
                saw_text_flag = True  # glued form, e.g. -efoo / --regexp=foo
                i += 1
                continue
            if arg in _FILE_VALUE_FLAGS and i + 1 < n:
                saw_text_flag = True  # the pattern came from a file, not a positional
                files_from_flags.append(argv[i + 1])
                i += 2
                continue
            i += 1
            continue
        positionals.append(arg)
        i += 1

    if head in _LEADING_PATTERN_COMMANDS and not saw_text_flag and positionals:
        positionals = positionals[1:]
    written = [t for t in write_value_operands(argv) if t not in positionals]
    return leading_path + files_from_flags + written + positionals


def takes_path_operands(argv0: str) -> bool:
    """True when *argv0*'s arguments name files (the default); False for ``echo``, ``which``."""
    return bool(argv0) and argv0 not in PATH_INSENSITIVE_COMMANDS


def expansion_operands(argv: list[str]) -> list[str]:
    """Path-position tokens carrying a shell expansion, for any command that takes paths.

    They cannot be validated (expansion happens in the child's environment), so callers
    refuse them. An unknown command's operands are confined like a known one's, so its
    expanded ones are refused alike.
    """
    if not argv or not takes_path_operands(argv[0]):
        return []
    return [t for t in path_operand_tokens(argv) if "$" in t or "`" in t]


# ``git config``: the flags and subcommands that only read, those that write whatever
# follows them, and the flags that take the next word.
_CONFIG_READS = frozenset({"--get", "--get-all", "--get-regexp", "--get-urlmatch",
                           "--get-color", "--get-colorbool", "-l", "--list"})
_CONFIG_WRITES = frozenset({"--add", "--replace-all", "--unset", "--unset-all",
                            "--rename-section", "--remove-section", "-e", "--edit"})
_CONFIG_VERBS = {"get": False, "list": False, "set": True, "unset": True, "edit": True,
                 "rename-section": True, "remove-section": True}
_CONFIG_VALUE_FLAGS = frozenset({"--type", "--default", "--comment", "--value", "--url",
                                 "--blob"})


def _repository_config(cwd: str) -> str:
    """The configuration of the repository *cwd* is in, ``cwd/.git/config`` outside one."""
    at = cwd
    while not os.path.exists(os.path.join(at, ".git")):
        parent = os.path.dirname(at)
        if parent == at:
            at = cwd
            break
        at = parent
    return os.path.join(at, ".git", "config")


def _user_config() -> str:
    """The file ``git config --global`` writes."""
    home = os.path.expanduser("~/.gitconfig")
    xdg = os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"),
                       "git", "config")
    return os.environ.get("GIT_CONFIG_GLOBAL") or (
        xdg if os.path.exists(xdg) and not os.path.exists(home) else home)


def git_config_written(argv: list[str], cwd: str) -> str | None:
    """The file a ``git config`` call writes, None for one that reads or another command.

    No argument names it: ``--global`` is the user's own file, which every repository of
    theirs reads, and without a scope it is the repository's ``.git/config``.
    """
    argv, _ = unwrap_argv(argv)
    if not argv or os.path.basename(argv[0]) != "git":
        return None
    i = 1
    while i < len(argv) and argv[i].startswith("-"):
        if argv[i] == "-C" and i + 1 < len(argv):
            cwd = normalize_path_arg(argv[i + 1], cwd) or cwd
        i += 2 if argv[i] in GIT_VALUE_FLAGS else 1
    if argv[i:i + 1] != ["config"]:
        return None

    flags: set[str] = set()
    words: list[str] = []
    file = None
    args = iter(argv[i + 1:])
    for arg in args:
        if arg in ("-f", "--file"):
            file = next(args, None)
        elif arg.startswith("--file="):
            file = arg.split("=", 1)[1]
        elif arg in _CONFIG_VALUE_FLAGS:
            next(args, None)
        elif arg.startswith("-"):
            flags.add(arg)
        else:
            words.append(arg)
    if flags & _CONFIG_READS:
        return None
    # A name alone is read; a name and a value set it.
    writes = _CONFIG_VERBS.get(words[0], len(words) > 1) if words else False
    if not (writes or flags & _CONFIG_WRITES):
        return None
    if file is not None:
        return normalize_path_arg(file, cwd)
    if "--global" in flags:
        return os.path.realpath(_user_config())
    if "--system" in flags:
        return "/etc/gitconfig"
    return os.path.realpath(_repository_config(cwd))


def segment_path_operands(argv: list[str], cwd: str) -> list[str]:
    """Resolved paths one command names, relative to *cwd*, and what its ``git config`` writes.

    Empty for a command that takes no file operand. Tokens carrying an expansion are left
    to :func:`expansion_operands`, which the server rejects on separately.
    """
    if not argv or not takes_path_operands(argv[0]):
        return []
    out: list[str] = []
    for arg in path_operand_tokens(argv):
        if "$" in arg or "`" in arg:
            continue
        resolved = normalize_path_arg(arg, cwd)
        if resolved is not None and resolved not in out:
            out.append(resolved)
    written = git_config_written(argv, cwd)
    if written is not None and written not in out:
        out.append(written)
    return out


def cd_destination(argv: list[str], cwd: str, call_cwd: str) -> str:
    """Where a ``cd`` segment moves the shell, resolved against *cwd*.

    Later relative paths resolve against it. A bare ``cd``/``~`` is the real ``$HOME``;
    ``cd -`` resets to *call_cwd*.
    """
    args = argv[1:]
    # '-' is tested before the operand scan below, which skips it as a flag.
    if "-" in args:
        return call_cwd
    target = next((a for a in args if not a.startswith("-")), None)
    if target is None or target == "~":
        return os.path.realpath(os.path.expanduser("~"))
    return normalize_path_arg(target, cwd) or call_cwd

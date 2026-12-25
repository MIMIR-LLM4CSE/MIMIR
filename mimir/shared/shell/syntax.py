"""How a shell command splits into the commands the shell would run.

Shared by the bash server, which validates each, and the client, which classifies each:
they must agree. Also whether a line would ask a scheduler for an allocation. Stdlib
only.
"""

import functools
import os
import re
import shlex
import shutil
from collections.abc import Mapping
from dataclasses import dataclass, field, replace

from .effects import reads_only, takes_text
from .quoting import (
    UnreadableQuoting,
    expands_variable,
    flatten_unquoted_newlines,
    shield_quoted,
    substitution_spans,
    take_out_substitutions,
    unquoted_brace_expansion,
    unquoted_substitution_marker,
)
from .vocabulary import ASSIGNMENT_RE, unwrap_argv

# ── Segmentation: one shell string → the commands the shell would run ──────────

# Separators that join several commands in one call. Each command between them is
# a separate argv, validated (server) and classified (client) on its own.
# Whether any of these commands exists on this machine. Cached: the answer cannot change
# usefully within a call, and both sides ask it per segment.
@functools.lru_cache(maxsize=None)
def any_command_on_path(commands: tuple[str, ...]) -> bool:
    return any(shutil.which(c) for c in commands)


COMMAND_SEPARATORS = frozenset({";", "&&", "||", "|"})

# Characters that make a token a bare shell operator rather than an argument.
_OPERATOR_CHARS = "();<>|&"

# The redirections among the runs of those characters. Any other run holding an arrow
# (``;>``, ``&&>``) is a separator glued to one, which would hide the command after it.
_REDIRECTIONS = frozenset({"<", ">", ">>", ">|", "<>", "&>", "&>>", ">&", "<&"})

# Redirection targets that name no file: a file-descriptor reference ('1', '2-',
# '-') or the null sink. These only silence or merge a stream, so they carry no
# path and no side effect.
_FD_SINKS = ("/dev/null",)


class ShellParseError(Exception):
    """Raised by :func:`parse_segments` for a command it will not segment.

    Carries a stable *reason* slug so each caller can react in its own idiom — the
    server turns it into a rejection payload with a hint, the client treats it as
    "opaque" — without either re-deriving *why* the parse failed.
    """

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason
        self.message = message


@dataclass(frozen=True)
class Redirection:
    """One redirection attached to a command: ``> out.txt``, ``< in.txt``, ``>> log``.

    Only redirections naming a *file* are recorded; fd dups and ``/dev/null`` are
    dropped during parsing since they name no path. *writes* distinguishes the
    direction, which is what decides whether the segment gained a side effect.
    """
    op: str
    target: str
    writes: bool


@dataclass(frozen=True)
class ParsedSegment:
    """One command of a chain: its argv and the files its redirections touch."""
    argv: list[str]
    redirections: list[Redirection] = field(default_factory=list)
    # Lifted out of another's arguments (``find -exec``); it follows its owner.
    nested: bool = False
    # The separator after it, "" for the last.
    sep: str = ""
    # Run by a ``$(…)``, always a read; it stands before the command using what it prints.
    substituted: bool = False
    # A word of argv holds a ``$(…)``.
    expands: bool = False

    @property
    def in_chain(self) -> bool:
        """Whether it stands in the chain itself, not inside another command."""
        return not (self.nested or self.substituted)

    @property
    def write_targets(self) -> list[str]:
        return [r.target for r in self.redirections if r.writes]

    @property
    def redirect_targets(self) -> list[str]:
        return [r.target for r in self.redirections]


# Flags whose value is a whole nested command rather than an argument.
_NESTED_COMMAND_FLAGS = frozenset({"-exec", "-execdir"})
# What ends a `find -exec` payload. `;` is otherwise a chaining separator, so it must
# be consumed here or the command splits in the wrong place.
_EXEC_TERMINATORS = frozenset({";", "+"})


class _Literal(str):
    """A word holding operator characters the shell reads as text (``';'``, ``\\>``):
    never a separator, a redirection or a terminator of its own."""


class _Substituting(_Literal):
    """A word holding ``$(…)``, with the commands they run."""

    def __new__(cls, text: str, commands: list[ParsedSegment]) -> "_Substituting":
        word = super().__new__(cls, text)
        word.commands = commands
        return word

    commands: list[ParsedSegment]


def _substituted_commands(text: str) -> list[ParsedSegment]:
    """The commands ``$(…)`` runs, each refused unless it only reads.

    A word an expansion makes there is itself out of sight, so it may only reach a command
    that takes text.
    """
    inner = text[2:-1]
    segments = parse_segments(inner)
    expanding = expands_variable(inner)
    for seg in segments:
        shown = " ".join(seg.argv)
        if not reads_only(seg.argv) or seg.write_targets:
            raise ShellParseError(
                "substitution", f"Only a command that reads may run in $(…): '{shown}' is not one.")
        if (seg.expands or expanding and any("$" in word for word in seg.argv)) and not takes_text(seg.argv):
            raise ShellParseError(
                "substitution", f"An expansion inside $(…) may only be printed (echo, printf): '{shown}'.")
    return [replace(seg, substituted=True) for seg in segments]


def _tokenize(command: str) -> list[str]:
    """Quote-aware tokens of *command*: a quoted operator a ``_Literal`` word, one with
    ``$(…)`` a ``_Substituting``. Refuses the other expansions that run or inline a
    command, which only the quoted text can show (shlex strips the quotes)."""
    if not isinstance(command, str) or not command.strip():
        raise ShellParseError("empty", "Command must be a non-empty string.")
    try:
        command, taken = take_out_substitutions(command)
    except UnreadableQuoting as e:
        raise ShellParseError(e.reason, str(e)) from e
    command = flatten_unquoted_newlines(command)
    if unquoted_substitution_marker(command) is not None:
        raise ShellParseError(
            "substitution", "This command/parameter substitution is not allowed.")
    brace = unquoted_brace_expansion(command)
    if brace is not None:
        raise ShellParseError(
            "brace", f"Brace expansion ({brace.translate({ord(p): t for p, t in taken.items()})}) is "
            "not allowed: the words bash makes of it are not the ones checked.")
    shielded, restore = shield_quoted(command, _OPERATOR_CHARS)
    try:
        lexer = shlex.shlex(shielded, posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        lexer.commenters = ""  # '#' is a literal char, not a comment start
        words = list(lexer)
    except ValueError as e:
        raise ShellParseError("quoting", f"Invalid shell quoting: {e}") from e
    if not words:
        raise ShellParseError("empty", "Invalid command syntax.")
    restore |= {ord(p): text for p, text in taken.items()}
    tokens: list[str] = []
    for word in words:
        text = word.translate(restore)
        held = [taken[ch] for ch in word if ch in taken]
        if held:
            tokens.append(_Substituting(text, [seg for sub in held for seg in _substituted_commands(sub)]))
        else:
            tokens.append(_Literal(text) if text != word else word)
    return tokens


def _is_operator(tok: str) -> bool:
    return bool(tok) and not isinstance(tok, _Literal) and all(ch in _OPERATOR_CHARS for ch in tok)


def _operator_error(tok: str) -> ShellParseError:
    # An unquoted parenthesis starts a subshell whatever was meant; for a `find`
    # expression, saying which shape works saves a planning phase a detour.
    hint = ""
    if tok in ("(", ")"):
        hint = (" An unquoted parenthesis starts a subshell. For a `find`"
                " expression, drop the grouping: `-name a -o -name b` already"
                " means either.")
    elif "<" in tok or ">" in tok:
        hint = " Put a space between the separator and the redirection."
    return ShellParseError("operator", f"Shell operator '{tok}' is not allowed.{hint}")


class _SegmentBuilder:
    """Folds tokens into segments: argv, redirections, separators, the `find -exec`
    payloads, nested segments after their find, and what `$(…)` runs, before its user."""

    def __init__(self) -> None:
        self.segments: list[ParsedSegment] = []
        self.argv: list[str] = []
        self.redirections: list[Redirection] = []
        # Open while inside a `-exec` payload: its tokens belong to a nested command, and
        # the `;`/`+` ending it is a terminator, not a separator.
        self.nested_argv: list[str] | None = None
        self.nested: list[ParsedSegment] = []
        # What the `$(…)` of the open segment run, and whether one is in its argv.
        self.substituted: list[ParsedSegment] = []
        self.expands = False

    def feed(self, tokens: list[str], i: int) -> int:
        """Consume the token at *i* (and any it owns); return the next index."""
        tok = tokens[i]
        if self.nested_argv is not None and not self._redirects(tok):
            return self._nested_token(tok, i)
        if tok in _NESTED_COMMAND_FLAGS and self.argv:
            # Dropped from find's argv: keeping it would trip the flag denylist on the
            # very token whose payload has just been made inspectable.
            self.nested_argv = []
            return i + 1
        if _is_operator(tok) and tok in COMMAND_SEPARATORS:
            if not self.argv:
                raise ShellParseError(
                    "separator", "A command separator must join two real commands.")
            self._close(sep=str(tok))
            return i + 1
        if self._redirects(tok):
            return self._redirection(tokens, i)
        if _is_operator(tok):
            raise _operator_error(tok)
        self.argv.append(self._word(tok))
        return i + 1

    def _word(self, tok: str) -> str:
        """*tok* as an argument, noting what it runs."""
        if isinstance(tok, _Substituting):
            self.substituted += tok.commands
            self.expands = True
        return str(tok)

    def _close(self, sep: str = "") -> None:
        """End the open segment. All of it runs where the shell stands now, so what it
        holds stays beside it: a later `cd` must not rebase their paths."""
        head = unwrap_argv(self.argv)[0][0]
        if "$" in head and not ASSIGNMENT_RE.match(head):
            raise ShellParseError(
                "name", f"A command name built from an expansion cannot be checked: {head}")
        self.segments += [
            *self.substituted,
            ParsedSegment(self.argv, self.redirections, sep=sep, expands=self.expands),
            *self.nested,
        ]
        self.argv, self.redirections, self.nested, self.substituted = [], [], [], []
        self.expands = False

    @staticmethod
    def _redirects(tok: str) -> bool:
        return _is_operator(tok) and (tok in _REDIRECTIONS or tok.startswith("<<"))

    def _nested_token(self, tok: str, i: int) -> int:
        assert self.nested_argv is not None
        if _is_operator(tok):
            # The shell reads it as its own and ends find's command first: find's ';'
            # is the quoted or escaped one (``\\;``, ``';'``), which find receives.
            raise ShellParseError(
                "separator", f"Shell operator '{tok}' inside -exec/-execdir ends the "
                "command before its ';' or '+': write the terminator as \\; or ';'.")
        if tok in _EXEC_TERMINATORS:
            if self.nested_argv:
                self.nested.append(ParsedSegment(self.nested_argv, [], nested=True, expands=self.expands))
            self.nested_argv = None
        else:
            self.nested_argv.append(self._word(tok))
        return i + 1

    def _redirection(self, tokens: list[str], i: int) -> int:
        """A redirection belongs to the outer command, inside a payload too (the shell
        applies it to find). An fd dup or the null sink names no file."""
        tok = tokens[i]
        if tok.startswith("<<"):
            # A heredoc body is not an argv; its lines would each read as a command.
            raise ShellParseError(
                "heredoc", f"Redirection operator '{tok}' is not supported.")
        # The source fd ('2' in '2>/dev/null') was tokenized on its own.
        words = self.nested_argv if self.nested_argv is not None else self.argv
        if words and len(words[-1]) == 1 and words[-1].isdigit():
            words.pop()
        target = tokens[i + 1] if i + 1 < len(tokens) else None
        if target is None or target in COMMAND_SEPARATORS or _is_operator(target):
            raise ShellParseError("redirect", "Redirection is missing a target.")
        if not (target == "-" or target.rstrip("-").isdigit() or target in _FD_SINKS):
            if isinstance(target, _Substituting):
                self.substituted += target.commands
            self.redirections.append(Redirection(tok, str(target), writes=">" in tok))
        return i + 2

    def finish(self) -> list[ParsedSegment]:
        if self.nested_argv is not None:
            raise ShellParseError(
                "separator",
                "A nested command (-exec/-execdir) must be terminated by ';' or '+'.")
        if self.argv:
            self._close()
        elif self.redirections:
            raise ShellParseError("redirect", "A redirection must belong to a command.")
        if not self.segments:
            raise ShellParseError("empty", "Invalid command syntax.")
        return self.segments


def parse_segments(command: str) -> list[ParsedSegment]:
    """Split *command* into the commands the shell would run, with their redirections.

    Those of a ``$(…)`` stand before the one using it. Raises :class:`ShellParseError` on one
    that does more than read, any other substitution, a subshell, backgrounding, a heredoc.
    """
    tokens = _tokenize(command)
    builder = _SegmentBuilder()
    i = 0
    while i < len(tokens):
        i = builder.feed(tokens, i)
    return builder.finish()


def unquoted_pipe_offsets(command: str) -> list[int]:
    """Offsets of each unquoted ``|`` of *command*'s own chain (not ``||``, nor inside a
    ``$(…)``), to splice at the k-th pipe."""
    offsets: list[int] = []
    skips = dict(substitution_spans(command))
    in_single = in_double = False
    i, n = 0, len(command)
    while i < n:
        if i in skips:
            i = skips[i]
            continue
        ch = command[i]
        if ch == "\\" and not in_single and i + 1 < n:
            i += 2  # the escape and whatever it protects, '|' included
            continue
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif ch == "|" and not in_single and not in_double:
            if i + 1 < n and command[i + 1] == "|":
                i += 2  # '||' chains two commands, it pipes nothing
                continue
            offsets.append(i)
        i += 1
    return offsets


# Wrappers that request cluster resources of their own when nothing already holds an
# allocation: outside one, ``srun`` is a submission — it queues, then spends node hours —
# and must be treated like the typed submitters. Inside one (``SLURM_JOB_ID`` set, as
# under salloc or in a batch job) it launches a step on resources already granted.
ALLOCATING_WRAPPERS = frozenset({"srun"})
_ALLOCATING_TEXT_RE = re.compile(r"(?:^|[\s;&|(])(?:\S*/)?srun(?:\s|$)")


def allocates_cluster(command: str, env: Mapping[str, str] | None = None) -> bool:
    """Whether running *command* here would request a new cluster allocation.

    A command the parser cannot read is scanned textually instead — erring toward
    "allocates", since what it guards is the most expensive action there is.
    """
    env = os.environ if env is None else env
    if env.get("SLURM_JOB_ID") or not isinstance(command, str):
        return False
    try:
        segments = parse_segments(command)
    except ShellParseError:
        return bool(_ALLOCATING_TEXT_RE.search(command))
    for seg in segments:
        inner, wrappers = unwrap_argv(seg.argv)
        heads = [os.path.basename(h) for h in [*wrappers, *inner[:1]]]
        if any(h in ALLOCATING_WRAPPERS for h in heads):
            return True
    return False

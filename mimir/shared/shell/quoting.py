"""What of a command string the shell acts on, outside its quotes.

Read on the raw string, before any split: a substitution, a brace expansion, a newline
that chains like ';'. Single quotes make all of it text; double quotes only some.
"""

import re

# What runs or inlines another command. ``$(`` is taken out first, where its command can be
# read (:func:`take_out_substitutions`); the rest is refused. Only where the shell would *act* on them: inside single quotes these are ordinary
# text (a search pattern is the usual place). See :func:`unquoted_substitution_marker`.
SUBSTITUTION_MARKERS = ("$(", "`", "${", "<(", ">(")
# The two markers bash reads only outside any quotes.
_PROCESS_SUBSTITUTION = frozenset({"<(", ">("})


class UnreadableQuoting(ValueError):
    """A command whose quoting bash and these scanners could read differently, or that does
    not close; *reason* is the slug ``ShellParseError`` carries."""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason


# How deep ``$(…)`` may nest, and how many one command may hold.
_MAX_SUBSTITUTION_DEPTH = 4
_MAX_SUBSTITUTIONS = 64
# Where the k-th ``$(…)`` of a command stands once taken out: past the shield's characters.
_SUBSTITUTED_BASE = 0xE100
_WORD_BREAKS = frozenset(" \t\r\n;&|()<>")


def _single_quoted_end(command: str, i: int) -> int:
    """The index past the single-quoted string opening at *i*."""
    end = command.find("'", i + 1)
    if end < 0:
        raise UnreadableQuoting("quoting", "Invalid shell quoting: No closing quotation")
    return end + 1


def _check_ansi_string(command: str, i: int) -> None:
    """Refuse a ``$'…'`` opening at *i* that holds an escaped quote: bash reads on past it,
    where a single-quoted string ends."""
    i += 2
    while i < len(command) and command[i] != "'":
        if command.startswith("\\'", i):
            raise UnreadableQuoting("quoting", "An escaped quote inside $'…' is not allowed.")
        i += 2 if command[i] == "\\" else 1


def _comment_end(command: str, i: int, inside: bool) -> int:
    """The index past the comment at *i*. One whose text would read as quoting, or that
    may hide the ``)`` of the ``$(…)`` it is *inside*, is refused."""
    end = command.find("\n", i)
    end = len(command) if end < 0 else end
    if inside or any(ch in command[i:end] for ch in "'\"\\`"):
        raise UnreadableQuoting(
            "comment", "A comment holding a quote or a backslash, or inside $(…), is not allowed.")
    return end


def _scan_substitutions(command: str, i: int, depth: int, spans: list[tuple[int, int]]) -> int:
    """Read from *i* as bash does, noting each ``$(…)`` in *spans*; the index past the ``)``
    closing the one it is in, at a *depth* above 0, else the end."""
    n, parens = len(command), 0
    in_double, word_start = False, True
    while i < n:
        ch = command[i]
        if ch == "\\":
            continued = command.startswith("\n", i + 1)
            i += 2
            word_start = word_start and continued
        elif command.startswith("$(", i):
            if command.startswith("$((", i):
                raise UnreadableQuoting("substitution", "Arithmetic expansion $((…)) is not allowed.")
            if depth >= _MAX_SUBSTITUTION_DEPTH or len(spans) >= _MAX_SUBSTITUTIONS:
                raise UnreadableQuoting("substitution", "Too many $(…) in one command.")
            end = _scan_substitutions(command, i + 2, depth + 1, [])
            spans.append((i, end))
            i, word_start = end, False
        elif ch == '"':
            in_double = not in_double
            i, word_start = i + 1, False
        elif in_double:
            i += 1
        elif ch == "'":
            i, word_start = _single_quoted_end(command, i), False
        elif ch == "#" and word_start:
            i = _comment_end(command, i, depth > 0)
        elif ch == ")" and depth and not parens:
            return i + 1
        else:
            if command.startswith("$'", i):
                _check_ansi_string(command, i)
            parens += (ch == "(") - (ch == ")")
            word_start = ch in _WORD_BREAKS
            i += 1
    if depth:
        raise UnreadableQuoting("quoting", "Invalid shell quoting: No closing ')' for $(")
    return n


def substitution_spans(command: str) -> list[tuple[int, int]]:
    """Where each outermost ``$(…)`` the shell would run stands in *command*.

    Raises :class:`UnreadableQuoting` for a command whose quotes bash may read otherwise:
    every other scan of this module relies on that refusal.
    """
    spans: list[tuple[int, int]] = []
    _scan_substitutions(command, 0, 0, spans)
    return spans


def take_out_substitutions(command: str) -> tuple[str, dict[str, str]]:
    """*command* with one placeholder character per ``$(…)``, and the text each stands for."""
    parts: list[str] = []
    taken: dict[str, str] = {}
    at = 0
    for k, (start, end) in enumerate(substitution_spans(command)):
        placeholder = chr(_SUBSTITUTED_BASE + k)
        taken[placeholder] = command[start:end]
        parts += [command[at:start], placeholder]
        at = end
    return "".join([*parts, command[at:]]), taken


def expands_variable(command: str) -> bool:
    """Whether the shell would expand something in *command* besides its ``$(…)``, which
    are read too."""
    outer, taken = take_out_substitutions(command)
    return (unquoted_shell_char(outer, frozenset("$")) is not None
            or any(expands_variable(text[2:-1]) for text in taken.values()))


_TRAILING_SEPARATOR = re.compile(r"(?:^|\s)(?:&&|\|\||\||;|&)$")
_LEADING_SEPARATOR = re.compile(r"^(?:&&|\|\||\||;)(?:\s|$)")


def flatten_unquoted_newlines(command: str) -> str:
    """*command* with each unquoted newline turned into ``;``, for validation only.

    So every line is judged as its own command; quoted newlines stay data and a
    backslash-newline is removed, as the shell does.
    """
    parts: list[str] = []
    buf: list[str] = []
    in_single = in_double = False
    i, n = 0, len(command)
    while i < n:
        ch = command[i]
        if ch == "\\" and not in_single and i + 1 < n:
            nxt = command[i + 1]
            if nxt == "\n":  # line continuation: the shell removes both
                i += 2
                continue
            buf.append(ch)
            buf.append(nxt)
            i += 2
            continue
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif ch in "\r\n" and not in_single and not in_double:
            parts.append("".join(buf))
            buf = []
            i += 1
            continue
        buf.append(ch)
        i += 1
    parts.append("".join(buf))

    # Each part is quote-balanced (a boundary only lands outside quotes), so the
    # whitespace around a boundary is unquoted and safe to strip; blank lines drop.
    kept = [p.strip() for p in parts]
    kept = [p for p in kept if p]
    if not kept:
        return command.strip()
    out = kept[0]
    for part in kept[1:]:
        joined = bool(_TRAILING_SEPARATOR.search(out) or _LEADING_SEPARATOR.match(part))
        out = f"{out} {part}" if joined else f"{out} ; {part}"
    return out


def unquoted_substitution_marker(command: str) -> str | None:
    """The first substitution marker the shell would act on, read on the raw string, or None.

    Single quotes make markers text; double quotes do not, except for ``<(``/``>(``.
    """
    i, n = 0, len(command)
    in_single = in_double = False
    while i < n:
        ch = command[i]
        if ch == "\\" and not in_single and i + 1 < n:
            i += 2  # the shell drops the backslash and takes the next char literally
            continue
        if ch == "'" and not in_double:
            in_single = not in_single
            i += 1
            continue
        if ch == '"' and not in_single:
            in_double = not in_double
            i += 1
            continue
        if not in_single:
            for marker in SUBSTITUTION_MARKERS:
                if in_double and marker in _PROCESS_SUBSTITUTION:
                    continue
                if command.startswith(marker, i):
                    return marker
        i += 1
    return None


_BRACE_RE = re.compile(r"\{[^{}\s'\"]*(?:,|\.\.)[^{}\s'\"]*\}")


def unquoted_brace_expansion(command: str) -> str | None:
    """The first ``{a,b}`` or ``{1..3}`` bash would expand in *command*, or None."""
    i, n = 0, len(command)
    in_single = in_double = False
    while i < n:
        ch = command[i]
        if ch == "\\" and not in_single and i + 1 < n:
            i += 2
            continue
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif ch == "{" and not in_single and not in_double:
            match = _BRACE_RE.match(command, i)
            if match:
                return match.group(0)
        i += 1
    return None


# Characters bash still acts on inside double quotes. Everything else in a double-quoted
# string is text, parentheses and redirection arrows included.
_DOUBLE_QUOTE_ACTIVE = frozenset("$`")


def unquoted_shell_char(command: str, chars: frozenset[str]) -> str | None:
    """The first of *chars* the shell would act on in *command* (quote- and escape-aware), or None."""
    i, n = 0, len(command)
    in_single = in_double = False
    while i < n:
        ch = command[i]
        if ch == "\\" and not in_single and i + 1 < n:
            i += 2
            continue
        if ch == "'" and not in_double:
            in_single = not in_single
            i += 1
            continue
        if ch == '"' and not in_single:
            in_double = not in_double
            i += 1
            continue
        if ch in chars and not in_single and not (
            in_double and ch not in _DOUBLE_QUOTE_ACTIVE
        ):
            return ch
        i += 1
    return None


# Where a quoted or escaped character of *chars* stands while a lexer that drops quotes
# reads the string: Unicode's private use area, which no command spells.
_SHIELD_BASE = 0xE000


def shield_quoted(command: str, chars: str) -> tuple[str, dict[int, str]]:
    """*command* with each of *chars* the shell reads as text (quoted, or escaped outside
    quotes) in a placeholder, and the ``str.translate`` table that puts them back: a lexer
    that strips quotes then spells only the operators the shell acts on as operators. An
    escape outside quotes goes with its character; inside double quotes it is text."""
    shield = {ch: chr(_SHIELD_BASE + k) for k, ch in enumerate(chars)}
    out: list[str] = []
    in_single = in_double = False
    i, n = 0, len(command)
    while i < n:
        ch = command[i]
        if ch == "\\" and not in_single and i + 1 < n:
            nxt = command[i + 1]
            out.append(shield[nxt] if nxt in shield and not in_double else ch + nxt)
            i += 2
            continue
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif ch in shield and (in_single or in_double):
            ch = shield[ch]
        out.append(ch)
        i += 1
    return "".join(out), {ord(p): ch for ch, p in shield.items()}

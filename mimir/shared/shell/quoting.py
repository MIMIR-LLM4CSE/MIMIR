"""What of a command string the shell acts on, outside its quotes.

Read on the raw string, before any split: a substitution, a brace expansion, a newline
that chains like ';'. Single quotes make all of it text; double quotes only some.
"""

import re

# head tells us nothing about what the substitution executes.
# Only where the shell would *act* on them: inside single quotes these are ordinary
# text (a search pattern is the usual place). See :func:`unquoted_substitution_marker`.
SUBSTITUTION_MARKERS = ("$(", "`", "${", "<(", ">(")
# The two markers bash reads only outside any quotes.
_PROCESS_SUBSTITUTION = frozenset({"<(", ">("})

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
            if nxt in "\r\n":  # line continuation: the shell removes both
                i += 2
                if nxt == "\r" and i < n and command[i] == "\n":
                    i += 1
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

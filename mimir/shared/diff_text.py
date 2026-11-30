"""A diff bounded for reading: each line cut short, and the whole held to a size.

A diff is there to be checked. A data file written on one line (a JSON of 400 kB) made
a one-line diff of the whole file, read back at every later step.
"""
from __future__ import annotations

DIFF_LINE_MAX_CHARS = 1_000
DIFF_MAX_CHARS = 40_000


def bound_line(line: str) -> str:
    """*line*, cut at ``DIFF_LINE_MAX_CHARS`` with how much was left out."""
    if len(line) <= DIFF_LINE_MAX_CHARS:
        return line
    end = "\n" if line.endswith("\n") else ""
    left = len(line.rstrip("\n")) - DIFF_LINE_MAX_CHARS
    return f"{line[:DIFF_LINE_MAX_CHARS]}… ({left:,} more characters on this line){end}"


def bound_lines(lines: list[str]) -> list[str]:
    """*lines* each bounded, and no more of them than ``DIFF_MAX_CHARS`` holds."""
    out: list[str] = []
    used = 0
    for i, line in enumerate(lines):
        line = bound_line(line)
        if used + len(line) > DIFF_MAX_CHARS:
            out.append(f"… {len(lines) - i} more diff lines")
            break
        out.append(line)
        used += len(line)
    return out


def bound_diff(text: str) -> str:
    """The diff *text*, bounded as :func:`bound_lines` does."""
    if len(text) <= DIFF_MAX_CHARS and all(
            len(ln) <= DIFF_LINE_MAX_CHARS for ln in text.splitlines()):
        return text
    bounded = bound_lines(text.splitlines(keepends=True))
    return "".join(ln if ln.endswith("\n") else ln + "\n" for ln in bounded)

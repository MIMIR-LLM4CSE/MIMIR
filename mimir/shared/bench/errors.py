"""What failed in a bench, and why: a cause always, and the command, its exit code and the
end of what it printed when a command is what failed. Nothing in the library answers a
failure with a bare ``None``."""

from __future__ import annotations

from dataclasses import dataclass

# How much of a failed command's stderr an error carries: its end, where the cause is.
TAIL_LINES, TAIL_CHARS = 20, 2000


def tail(text: str | bytes | None) -> str:
    """The last lines of *text*, bounded."""
    if isinstance(text, bytes):
        text = text.decode("utf-8", errors="replace")
    lines = (text or "").rstrip().splitlines()[-TAIL_LINES:]
    return "\n".join(lines)[-TAIL_CHARS:]


@dataclass
class BenchError(Exception):
    """A failure with its cause; *cmd*, *returncode* and *stderr_tail* when a command failed,
    *hint* when there is something to do about it."""

    cause: str
    cmd: str = ""
    returncode: int | None = None
    stderr_tail: str = ""
    hint: str = ""

    def __str__(self) -> str:
        return self.cause

    def fields(self) -> dict:
        """The error's fields that are set, ``cause`` first."""
        out: dict = {"cause": self.cause}
        if self.cmd:
            out["cmd"] = self.cmd
        if self.returncode is not None:
            out["returncode"] = self.returncode
        if self.stderr_tail:
            out["stderr_tail"] = self.stderr_tail
        if self.hint:
            out["hint"] = self.hint
        return out

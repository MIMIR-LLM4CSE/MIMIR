"""Running a command where a scheduler lives, here or over ``ssh``: the one seam every
call to a scheduler goes through. Called by attribute (``commands.run_bash``), so a test
replaces it in one place; the server's secrets never reach the command."""
from __future__ import annotations

import os
import subprocess

from ..responses import err, ok
from ..secret_env import without_secrets
from .site import LOCAL as _LOCAL_HOST, InvalidHost, argv_for, exec_argv

TIMEOUT_READ = 15


TIMEOUT_SUBMIT = 30


MAX_OUTPUT = 128 * 1024


def _exec(argv: list[str], timeout: int, stdin: str | None = None) -> subprocess.CompletedProcess:
    """*argv* run with *stdin* on a pipe of ours, or no stdin at all: the server's own
    stdin is its MCP pipe. Raises as ``subprocess.run`` does."""
    return subprocess.run(argv, input=stdin, stdin=None if stdin is not None else subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=timeout,
                          # sbatch exports this environment to the job, whose log the
                          # model reads: the embedding key this server holds stays here.
                          env=without_secrets(os.environ))


def _answer(argv: list[str], timeout: int, stdin: str | None = None) -> dict:
    try:
        return command_result(_exec(argv, timeout, stdin))
    except subprocess.TimeoutExpired:
        return err(f"Command timed out after {timeout}s.",
                   hint="Narrow the query or increase timeout.")
    except Exception as e:
        return err(str(e))


def run_bash(script: str, timeout: int, stdin: str | None = None, *,
              host: str = _LOCAL_HOST) -> dict:
    """Run *script* on *host*'s scheduler through a login shell; ``sbatch`` gets its
    script through *stdin*."""
    try:
        argv = argv_for(script, host=host, piped=stdin is not None)
    except InvalidHost as e:
        return err(str(e))
    return _answer(argv, timeout, stdin)


def run_argv(argv: list[str], timeout: int, *, host: str = _LOCAL_HOST) -> dict:
    """Run *argv* on *host* without a shell (over ``ssh``, each element quoted)."""
    try:
        full = exec_argv(argv, host=host)
    except InvalidHost as e:
        return err(str(e))
    return _answer(full, timeout)


def capture(script: str, timeout: int, *, host: str = _LOCAL_HOST) -> str | None:
    """*script*'s whole stdout on *host*, None when it failed: for the reads parsed here,
    which no answer's size limit may cut."""
    try:
        res = _exec(argv_for(script, host=host), timeout)
    except (OSError, subprocess.SubprocessError, InvalidHost):
        return None
    return res.stdout if res.returncode == 0 else None


def command_result(res: subprocess.CompletedProcess) -> dict:
    """A finished command as a tool answer; a non-zero exit is an error."""
    fields = {"returncode": res.returncode,
              "stdout": res.stdout[:MAX_OUTPUT], "stderr": res.stderr[:MAX_OUTPUT]}
    if len(res.stdout) > MAX_OUTPUT or len(res.stderr) > MAX_OUTPUT:
        fields["truncated"] = True
    if res.returncode == 0:
        return ok(fields)
    return err(res.stderr.strip() or f"Exited with code {res.returncode}.", **fields)

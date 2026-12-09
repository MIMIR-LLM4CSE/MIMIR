"""One ssh connection per scheduler host, shared by every call MIMIR makes to it.

A tool reading a remote scheduler makes several round trips, each a whole handshake. A
master per host, started apart from any call, carries them once its socket answers;
before that, or where the client cannot multiplex, a call goes alone. Only MIMIR's own
calls (``cluster_site.argv_for``) join, never a command the model runs over ``ssh``.
``MIMIR_SSH_MULTIPLEX=0`` turns it off, for a sshd refusing sessions over a shared one.
"""
from __future__ import annotations

import hashlib
import os
import socket
import stat
import subprocess
import tempfile
import time

PERSIST = "10m"
RETRY_SECS = 60.0

_started: dict[str, float] = {}
_masters: list[subprocess.Popen] = []


def enabled() -> bool:
    """Whether MIMIR's calls share a connection per host (``MIMIR_SSH_MULTIPLEX``)."""
    return os.environ.get("MIMIR_SSH_MULTIPLEX", "1").strip() not in ("0", "false", "no", "off")


def _socket_dir() -> str | None:
    """A directory only this user can enter, for the control sockets; None when there is none.

    Under ``$XDG_RUNTIME_DIR`` when the session has one, else ``<tmp>/mimir-ssh-<uid>``,
    short because a socket path is limited to about a hundred bytes.
    """
    runtime = os.environ.get("XDG_RUNTIME_DIR", "")
    path = (os.path.join(runtime, "mimir-ssh") if runtime and os.path.isdir(runtime)
            else os.path.join(tempfile.gettempdir(), f"mimir-ssh-{os.getuid()}"))
    try:
        os.mkdir(path, 0o700)
    except FileExistsError:
        pass
    except OSError:
        return None
    try:
        info = os.lstat(path)
    except OSError:
        return None
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
            or info.st_mode & 0o077):
        return None
    return path


def socket_path(host: str) -> str | None:
    """Where *host*'s master listens, or None when no private directory can hold it."""
    folder = _socket_dir()
    if folder is None:
        return None
    return os.path.join(folder, hashlib.sha1(host.encode()).hexdigest()[:16])


def _answers(path: str) -> bool:
    """Whether a master listens at *path* (a socket left by one that died does not)."""
    probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        probe.settimeout(0.5)
        probe.connect(path)
        return True
    except OSError:
        return False
    finally:
        probe.close()


# Detached, its stdio on /dev/null: a master a call starts (``ControlMaster=auto``)
# inherits that call's pipes, and an older OpenSSH keeps its stderr open for the
# ``ControlPersist`` time, so the call reading it waits that long.
def _start(host: str, path: str, base: list[str]) -> None:
    """Start *host*'s master in the background, at most once per ``RETRY_SECS``."""
    now = time.monotonic()
    if now - _started.get(host, -RETRY_SECS) < RETRY_SECS:
        return
    _started[host] = now
    _masters[:] = [p for p in _masters if p.poll() is None]
    if os.path.lexists(path):
        try:
            os.unlink(path)
        except OSError:
            return
    try:
        _masters.append(subprocess.Popen(
            [*base, "-o", "ControlMaster=yes", "-o", f"ControlPersist={PERSIST}",
             "-o", f"ControlPath={path}", "-N", "-f", "--", host],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, start_new_session=True))
    except OSError:
        pass


def options(host: str, base: list[str]) -> list[str]:
    """The ssh options joining *host*'s master: none until it answers, which this starts.

    *base* is the ssh argv the master is started with (its batch mode and timeout).
    ``ControlMaster=no``: a call never becomes a master, and goes alone when the socket
    fails.
    """
    if not enabled():
        return []
    path = socket_path(host)
    if path is None:
        return []
    if _answers(path):
        return ["-o", "ControlMaster=no", "-o", f"ControlPath={path}"]
    _start(host, path, base)
    return []

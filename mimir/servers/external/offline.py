"""What to say when a request reached no server at all, rather than an error page.

A compute node of a cluster often has no route out, and every fetch from it fails the
same way: retried, it fails again. The hint says so, so the model tells the user or
works from what the workspace holds instead of trying variants of the address.
"""
from __future__ import annotations

import errno
import socket
import urllib.error

_UNREACHED = frozenset({errno.ENETUNREACH, errno.EHOSTUNREACH, errno.ECONNREFUSED,
                        errno.ETIMEDOUT})

NO_NETWORK_HINT = (
    "No connection could be made, so nothing was fetched. If this machine has no network "
    "(a cluster's compute node often has none, or only through a proxy), retrying will not "
    "help: tell the user, or work from what the workspace already holds."
)


def unreached(exc: BaseException) -> bool:
    """Whether *exc* means the request never reached a server (name, route, timeout)."""
    if isinstance(exc, urllib.error.HTTPError):
        return False
    if isinstance(exc, urllib.error.URLError):
        reason = exc.reason
        return isinstance(reason, BaseException) and unreached(reason) or isinstance(
            reason, str) and "timed out" in reason
    if isinstance(exc, (socket.gaierror, socket.timeout, TimeoutError)):
        return True
    cause = exc.__cause__ or exc.__context__
    if isinstance(exc, OSError) and exc.errno in _UNREACHED:
        return True
    return cause is not None and cause is not exc and unreached(cause)

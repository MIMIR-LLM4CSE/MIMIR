"""What the HPC tools say about a scheduler: which one a call goes to, what to do when
none answered, a job's comment and a command's lines. The commands themselves run through
``shared/cluster/commands``."""
from __future__ import annotations

import os
from ...shared.responses import err
from ...shared.cluster.site import (
    LOCAL as _LOCAL_HOST,
    hosts as scheduler_hosts,
    scheduler_for,
    name_of as _host_name,
    resolve_host as _resolve_host,
)

TIMEOUT_ALLOC = 20


def no_scheduler_hint(host: str = _LOCAL_HOST) -> str:
    """What to do when a scheduler command did not answer: check the named host, or reach
    a scheduler over ``ssh`` once, which adds it.
    """
    known = scheduler_hosts()
    if host:
        return (f"That went to {host}, which runs {scheduler_for(host).label}; check the "
                "host answers — cluster_schedulers() lists what this workspace reaches.")
    if known:
        return ("No scheduler command answered on this host. Reachable instead: "
                + ", ".join(_host_name(h) for h in known)
                + " — pass one as scheduler=.")
    return ("No Slurm or LSF command answered on this host, and no other scheduler has "
            "been reached yet. If one lives elsewhere, read its queue through the shell "
            "once — ssh <host> \"squeue -u $USER\" (or \"bjobs\") — and it joins this "
            "workspace's schedulers, or name it with cluster_schedulers(add=\"<host>\").")


def chosen_host(scheduler: str) -> tuple[str, dict | None]:
    """The scheduler a call goes to, or the refusal naming the choice left to make.

    The refusal is the useful half: with two schedulers reachable, "which one" is a
    decision about the work — where the inputs are, which has the GPUs — and this says
    so rather than picking one. See ``cluster_site.resolve_host``.
    """
    host, refusal = _resolve_host(scheduler)
    return host, (err(refusal) if refusal else None)


def failed(result: dict, what: str, host: str) -> dict:
    """A read that did not answer, as a tool answer: the scheduler's own words, and what to check."""
    return err(result.get("stderr") or result.get("error", f"{what} failed"), hint=no_scheduler_hint(host))


def current_user() -> str:
    import getpass
    try:
        return getpass.getuser()
    except Exception:
        return os.environ.get("USER", "")


COMMENT_MAX = 512


def validate_comment(value: str) -> str | None:
    """Why *value* cannot be a job's comment (too long, or several lines), else None."""
    if not value:
        return None
    if len(value) > COMMENT_MAX:
        return f"comment is too long ({len(value)} chars). Keep it under {COMMENT_MAX}."
    bad = [ch for ch in value if ord(ch) < 0x20 or ord(ch) == 0x7F]
    if bad:
        return ("Invalid comment: control characters are not allowed "
                f"(found {bad[0]!r}). Keep it to a single line of plain text.")
    return None


def lines_of(result: dict) -> list[str]:
    """The non-empty lines of a command's output. [] when it failed."""
    if result.get("status") != "ok":
        return []
    return [line.strip()
            for line in (result.get("stdout") or "").splitlines() if line.strip()]

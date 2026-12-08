"""What the act and the observe ops of an optimization session share: the next-step
hints, the log tail, the background descriptor of a run."""

from __future__ import annotations

from .._lib.store import Store


from .._lib.procs import (
    read_log,
    background_descriptor,
)



NEXT_RUN       = "proxy_eval(op='run', confirm=True)"


NEXT_STATUS    = "proxy_eval_status() to monitor (state 'done' means finished)"


NEXT_RESULTS   = "proxy_eval_status(op='results')"


NEXT_STILL_RUNNING = ("the run is still going: a watched run resumes you with the results, "
                      "so end your turn rather than polling; once state is 'done', "
                      "proxy_eval_status(op='results')")


NEXT_RESET_BEST = "proxy_eval(op='reset_to_best', confirm=True)"


NEXT_DETACHED  = ("this run continues without you; if the result says it is being "
                   "watched, end your turn on it rather than polling — you are resumed "
                   "with the results")


def _machine_said(machine: dict) -> str:
    return f"{machine.get('host') or '?'} ({machine.get('cpu_model') or machine.get('arch') or '?'})"


def said_of_reference_elsewhere(found: dict, before_run: bool = False) -> tuple[str, str]:
    """``(meaning, next_step)`` for an error bounded against a reference sealed on another
    machine than the run's (``ratchet.reference_elsewhere``, with the session's ``proxy``):
    of a run settled, or of one refused *before_run*."""
    ref, metrics = found["reference"], ", ".join(found["metrics"])
    proxy = found.get("proxy") or "<proxy>"
    meaning = (
        f"{'Not run' if before_run else 'Not compared'}: {metrics} is measured against the "
        f"reference '{ref}', sealed on {_machine_said(found['sealed_on'])}, and this run executes on "
        f"{_machine_said(found['run_on'])}. Another architecture, SIMD width or GPU rounds "
        "differently, so under an absolute threshold that error holds the two machines as much "
        "as the code. "
        + ("Nothing was measured." if before_run else "Best, stall and baseline are unchanged."))
    next_step = (
        f"seal '{ref}' again where the session runs: proxy_cluster(op='reference', "
        f"proxy_name='{proxy}', reference_name='{ref}', partition=<the session's>, "
        "constraint=<its node kind>, confirm=True) for a compute node, proxy_exec(op='reference', "
        "...) on this machine; or bound the error by the baseline's own: proxy_eval(op='configure', "
        f"spec={{'change': [{{'metric': '{found['metrics'][0]}', 'of_baseline': 10, "
        "'threshold': None}], 'reason': ...}, confirm=True). Then run again.")
    return meaning, next_step


# Above this measured build time, a run is worth detaching rather than waiting out.
# One minute: short enough to catch any real compiled project, long enough that a
# scripted proxy with a trivial build never triggers it.
LONG_BUILD_S = 60.0


def opt_tail_log(run_dir: str, n: int) -> list[str]:
    lines = read_log(run_dir).splitlines()
    return lines[-n:]


def eval_background_descriptor(st: Store, name: str, run_dir: str) -> dict:
    """The watcher handle for an optimization run: it polls the session, not the run, in the
    store the proxy lives in."""
    at = st.call_args(name)
    return background_descriptor(
        run_dir, kind="proxy-optimization",
        status_op={"tool": "proxy_eval_status", "args": at},
        summary_op={"tool": "proxy_eval_status", "args": {"op": "results", **at}},
        cancel_op={"tool": "proxy_eval", "args": {"op": "stop", **at}})


def where_time_goes_read(view: dict | None) -> str:
    """How a ``where_time_goes`` file view is read, said beside it; the GPU part when it has one."""
    said = ("choose the next edit where the time goes, not where the code looks expensive; "
            "`harness` is the harness's own share, never an edit's. For the costliest file's "
            "functions, then lines: op='profile', level='function' (then 'line'), focus=<that "
            "file>, read from this profile")
    gpu = (view or {}).get("gpu") or {}
    if gpu and not gpu.get("unavailable"):
        said += (". gpu: a high idle is the CPU and GPU waiting on each other (synchronisation, "
                 "no overlap), fixed first; a high memcpy is data crossing to and from the "
                 "device, kept there next; then the costliest kernel: op='profile', "
                 "level='kernel', focus=<it>, which replays it, so once per kernel")
    return said

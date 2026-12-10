"""Where the optimisations stand, as data (``mimir.optimisation/1``): the sessions the
reader may follow, those of proxies living elsewhere included, and the one followed —
its state, its runs with the best after each, its machine and where its best spends its
time. How it is shown is the frontend's.
"""

from __future__ import annotations

import os
import time

from . import eval_observe
from .._lib.store import Store


# A session is pinned to the machine its baseline ran on: a timing describes the
# machine as much as the code, so a run taken elsewhere is settled as "incomparable"
# and moves neither the best nor the stall counter (_ops._eval_ratchet).
# That verdict arrives after the run — after the build, the measurement and the wait.
# The same comparison costs nothing before it, which is what this says.
_MACHINE_TTL_SECS = 300
_MACHINE: dict = {"at": 0.0, "value": {}}


def _this_machine() -> dict:
    """This host's identity, probed at most once every few minutes.

    ``local_machine`` shells out to lscpu and nvidia-smi; the panel refreshes on a
    timer, and neither answer changes between two refreshes.
    """
    now = time.time()
    if not _MACHINE["value"] or now - _MACHINE["at"] > _MACHINE_TTL_SECS:
        try:
            from ....shared.cluster import cpu_facts as cpu_facts
            _MACHINE["value"] = cpu_facts.local_machine()
            _MACHINE["at"] = now
        except Exception:
            return dict(_MACHINE["value"])
    return dict(_MACHINE["value"])


# The ledger summed up for the drawer, keyed on the file's own mtime. The panel refreshes
# on a timer while a turn runs; the ledger changes only when a run settles, which is
# minutes apart at best. Keyed on mtime rather than on a clock so there is no staleness
# to reason about: the moment the file changes, the next refresh re-reads it.
_STEPS: dict = {"key": None, "value": {}}


def _hottest(st: Store, proxy_name: str, run_id: str) -> dict | None:
    """The costliest workspace file of *run_id*'s profile and its share, and its costliest
    GPU kernel when it ran any; None when it was not profiled."""
    from ....shared.bench import profiling
    from ....shared.atomic import read_json
    prof = read_json(profiling.profile_path(os.path.join(st.opt_session_runs_dir(proxy_name), run_id))) if run_id else None
    files = (prof or {}).get("files") or {}
    kernels = ((prof or {}).get("gpu") or {}).get("kernels") or {}
    if not files and not kernels:
        return None
    out: dict = {"run_id": run_id}
    if files:
        path, share = next(iter(files.items()))
        out.update(file=path, share=share)
    if kernels:
        name, row = next(iter(kernels.items()))
        out.update(kernel=profiling.gpu.kernel_base(name) or name, kernel_share=row.get("share", 0))
    return out


def _runs(rows: list[dict], base) -> list[dict]:
    """Every run in the order it settled, with the best so far after it: the ratchet's
    incumbent, which only a kept run moves (a neutral refactor moves the code, not the
    value to beat; a retired best was never one)."""
    def num(v):
        return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None

    incumbent = num(base)
    out: list[dict] = []
    for row in rows:
        value = num(row.get("primary_value"))
        verdict = row.get("verdict") or ""
        feasible = row.get("feasible") is not False
        if (verdict == "accept" and value is not None and feasible
                and not row.get("retired") and not row.get("neutral")):
            incumbent = value
        out.append({"n": len(out) + 1, "run_id": row.get("run_id", ""), "axis": row.get("axis") or "",
                    "value": value, "verdict": verdict, "feasible": feasible,
                    "retired": bool(row.get("retired")), "neutral": bool(row.get("neutral")),
                    "best": incumbent})
    return out


def _session_view(st: Store, proxy_name: str, cfg: dict) -> dict:
    """The runs after the baseline, the baseline's value and where the best run spends its
    time; cached on the ledger's mtime, since only a settled run changes them."""
    from ....shared.bench.ratchet import baseline_value
    from .._lib.ratchet_store import load_best, read_ledger
    try:
        key = (st.dir, proxy_name, os.path.getmtime(st.opt_ledger_file(proxy_name)))
    except OSError:
        return {}                       # no ledger yet: nothing tried
    if key == _STEPS["key"]:
        return _STEPS["value"]
    baseline_run = cfg.get("baseline_run_id", "")
    try:
        ledger = read_ledger(st, proxy_name)
        best_rec = load_best(st, proxy_name) or {}
    except Exception:
        return {}                       # one store that cannot be read costs its session
    base = baseline_value(cfg, ledger)
    view = {"baseline": base,
            "runs": _runs([r for r in ledger if r.get("run_id") != baseline_run], base),
            "hottest": _hottest(st, proxy_name, best_rec.get("run_id") or baseline_run)}
    _STEPS.update({"key": key, "value": view})
    return view


def machine_of(cfg: dict) -> dict | None:
    """Where this session's numbers were taken, and whether this host is that machine
    (``same``, ``different``, ``unknown``); None for a metric the machine does not move,
    or before a baseline has pinned one."""
    from ....shared.bench.ratchet import NOISY_METRICS

    pinned = cfg.get("machine") or {}
    signature = pinned.get("machine_signature") or ""
    if not signature or cfg.get("primary_metric", "time_s") not in NOISY_METRICS:
        return None
    here = _this_machine().get("machine_signature")
    return {"host": pinned.get("host") or pinned.get("cpu_model") or "",
            "here": "unknown" if not here else "same" if here == signature else "different"}


def pick_of(st: Store, name: str, here: Store) -> str:
    """The value that pins *name* of *st*: its name in *here*, ``<name>@<root>`` elsewhere
    (a proxy's name holds no ``@``)."""
    return name if st == here else f"{name}@{st.root}"


def _choices(here: Store) -> list[tuple[Store, str]]:
    """Every session the reader may pin: *here*'s, then those of the user's other stores."""
    others = [k for k in Store.known() if os.path.realpath(k.dir) != os.path.realpath(here.dir)]
    return [(st, n) for st in [here, *others] for n in st.initialized_sessions()]


def report(here: Store, pick: str = "") -> dict:
    """Where the optimisations stand (``mimir.optimisation/1``): every session the reader
    may follow, those of the user's other trees included, and the one *pick* names, else
    *here*'s only one."""
    from .._lib.ratchet_store import load_best

    options = _choices(here)
    own = [n for st, n in options if st == here]
    pinned = next(((st, n) for st, n in options if pick_of(st, n, here) == pick), None)
    st, name = pinned or ((here, own[0]) if len(own) == 1 else (here, ""))
    out: dict = {"sessions": [{"name": n, "root": s.root, "here": s == here, "pick": pick_of(s, n, here)}
                              for s, n in options],
                 "selected": pick_of(st, name, here) if name else "", "pinned": bool(pinned)}
    if not name:
        return out
    cfg = st.load_opt_config(name) or {}
    best = load_best(st, name) or {}
    view = _session_view(st, name, cfg)
    out["session"] = {
        "name": name, "root": st.root, "here": st == here,
        "state": eval_observe.status(st, name).get("state", "unknown"),
        "metric": cfg.get("primary_metric", "time_s"), "goal": cfg.get("primary_goal", "min"),
        "benchmark": cfg.get("benchmark_name") or "",
        "baseline": view.get("baseline"),
        "best": {"run_id": best.get("run_id") or "", "value": best.get("primary_value")} if best else None,
        "machine": machine_of(cfg),
        "hottest": view.get("hottest"),
        "runs": view.get("runs") or [],
    }
    return out

"""The ratchet's records in a proxy store: best-so-far, ledger, and the references a session
is bounded by. The decisions are ``shared.bench.ratchet``'s."""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone

from ....shared.atomic import read_json, write_json
from ....shared.bench import metric_catalog
from ....shared.bench.spec import absolute
from .store import Store


# ── best-so-far persistence + ledger ──────────────────────────────────────────

def load_best(st: Store, proxy_name: str) -> dict | None:
    """Return the best-so-far record, or ``None`` if none has been recorded yet."""
    return read_json(st.opt_best_file(proxy_name))


def save_best(st: Store, proxy_name: str, run_id: str, primary_value: float | None,
               tree_snapshot_id: str, wall_value: float | None = None,
               memory: dict | None = None, measured: float | None = None,
               values: dict | None = None, replicates: list[float] | None = None) -> str | None:
    """Record *run_id* as best, pointing at the tree snapshot taken at its launch.

    One snapshot for the whole set, so a restore is a measured combination. *measured* is
    the run's own value when *primary_value*, the value to beat, is another run's; *values*
    are each objective's values to beat.
    """
    snapped = tree_snapshot_id or None
    record = {
        "run_id":        run_id,
        "primary_value": primary_value,
        "wall_value":    wall_value,
        **({"measured_value": measured} if measured is not None else {}),
        **(memory or {}),
        **({"values": values} if values else {}),
        # The draws the value to beat was measured with: the next run is ranked against them.
        **({"replicates": list(replicates)} if replicates else {}),
        "tree_snapshot": snapped,
        "updated_at":    datetime.now(timezone.utc).isoformat(),
    }
    try:
        write_json(st.opt_best_file(proxy_name), record, indent=2)
    except OSError:
        pass
    return snapped


def append_ledger(st: Store, proxy_name: str, entry: dict) -> None:
    """Append one JSON entry as a line to the session ledger (best-effort)."""
    path = st.opt_ledger_file(proxy_name)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    try:
        with open(path, "a") as fh:
            fh.write(json.dumps(entry) + "\n")
    except OSError:
        pass


def rewrite_ledger(st: Store, proxy_name: str, rows: list[dict]) -> None:
    """Write the whole ledger again: a judgement changes a row already settled."""
    path = st.opt_ledger_file(proxy_name)
    temp = f"{path}.{os.getpid()}.tmp"
    with open(temp, "w", encoding="utf-8") as fh:
        fh.writelines(json.dumps(row) + "\n" for row in rows)
    os.replace(temp, path)


def read_ledger(st: Store, proxy_name: str) -> list[dict]:
    """Every settled run of *proxy_name*, oldest first.

    One JSON object per line, appended as runs settle. A line that does not parse is
    dropped rather than failing the read: the file is written by another process and
    its last line can be half there. An entry may carry no axis.
    """
    rows = []
    try:
        with open(st.opt_ledger_file(proxy_name), encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    rows.append(json.loads(line))
                except ValueError:
                    continue
    except OSError:
        return []
    return rows


def bounded_references(st: Store, cfg: dict) -> list[dict]:
    """The session's references an absolute threshold bounds an error to, with the metrics
    bounded and the machine that sealed each. A bound of_baseline is read against the
    baseline's own error, measured where the session runs, so it is not listed; nor is a
    reference sealed before machines were recorded: nothing says where it came from."""
    out, seen = [], set()
    session = cfg.get("requirements") or []
    for case in (st.load_suite(cfg.get("benchmark_name", "")) or {}).get("cases") or []:
        reference = case.get("reference_name") or ""
        bounded = [r["metric"] for r in absolute(case.get("requirements") or session)
                   if r.get("metric") in metric_catalog.REFERENCE_ERRORS]
        sealed = ((st.load_ref_config(reference) or {}).get("machine") or {}) if reference else {}
        if bounded and sealed.get("machine_signature") and reference not in seen:
            seen.add(reference)
            out.append({"reference": reference, "metrics": bounded, "sealed_on": sealed})
    return out


def reference_elsewhere(st: Store, cfg: dict, machine: dict,
                        bounded: list[dict] | None = None) -> dict | None:
    """The first of *bounded* (``bounded_references``) sealed on another machine than
    *machine*, with where the run is; else None. An error to it holds both machines: a
    login node and a GPU node differ in their last bits whatever the edit. A run that
    recorded no machine is not held back."""
    ran = machine.get("machine_signature") or ""
    if not ran:
        return None
    for found in bounded_references(st, cfg) if bounded is None else bounded:
        if found["sealed_on"]["machine_signature"] != ran:
            return {**found, "run_on": machine}
    return None

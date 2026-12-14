"""The out-of-workspace roots read without approval: the state dir, where MIMIR keeps its
run artefacts, the bench store when ``MIMIR_BENCH_DIR`` moves it out of there, and each
bench its index places elsewhere (``bench_setup(store_dir=...)``). Shared by the servers and
the client gate; stdlib only.
"""

import json
import os


def relocated_bench_dirs(stores: list[str]) -> list[str]:
    """The directories the indexes of the bench *stores* place a bench in, outside them."""
    out: list[str] = []
    for store in stores:
        try:
            with open(os.path.join(store, "index.json"), encoding="utf-8") as fh:
                rows = json.load(fh)
        except (OSError, ValueError):
            continue
        if not isinstance(rows, dict):
            continue
        for row in rows.values():
            where = row.get("dir") if isinstance(row, dict) else None
            if isinstance(where, str) and where and where not in out:
                out.append(where)
    return out


def state_read_roots(state: str) -> list[str]:
    """What the state dir *state* places outside itself and is read as its own: the
    benches its store's index keeps elsewhere."""
    return relocated_bench_dirs([os.path.join(state, "bench")])


def trusted_read_roots() -> list[str]:
    """The central state dir (``MIMIR_STATE_DIR``) and the bench store (``MIMIR_BENCH_DIR``)
    when set, unresolved, and the benches their index places elsewhere.

    The client adds its own ``STATE_DIR``, which its process has no variable for.
    """
    state, benches = os.environ.get("MIMIR_STATE_DIR"), os.environ.get("MIMIR_BENCH_DIR")
    roots = [d for d in (state, benches) if d]
    store = benches or (os.path.join(state, "bench") if state else "")
    return roots + (relocated_bench_dirs([store]) if store else [])

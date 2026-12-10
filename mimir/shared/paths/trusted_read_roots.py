"""The out-of-workspace roots read without approval: the state dir, where MIMIR keeps its
run artefacts, and the bench store when ``MIMIR_BENCH_DIR`` moves it out of there. Shared
by the servers and the client gate; stdlib only.
"""

import os


def trusted_read_roots() -> list[str]:
    """The central state dir (``MIMIR_STATE_DIR``) and the bench store (``MIMIR_BENCH_DIR``)
    when set, unresolved.

    The client adds its own ``STATE_DIR``, which its process has no variable for.
    """
    return [d for d in (os.environ.get("MIMIR_STATE_DIR"), os.environ.get("MIMIR_BENCH_DIR")) if d]

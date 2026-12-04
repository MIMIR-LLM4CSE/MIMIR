"""Reference-dataset ops: list (read-only) and create (blocking seal)."""

from __future__ import annotations

import os

from . import check_name, with_next, ok
from .._lib.execute import DEFAULT_MAX_OUTPUT_MB, REF_RUN_TIMEOUT, seal_reference
from ....shared.atomic import read_json
from .._lib.store import Store


def list_references(st: Store) -> dict:
    if not os.path.isdir(st.refs_dir()):
        return ok(with_next({"references": [], "count": 0},
                             "proxy_exec(op='reference', ...) to seal a first reference."))

    out = []
    for name in sorted(os.listdir(st.refs_dir())):
        rd = st.reference_dir(name)
        if not os.path.isdir(rd):
            continue
        entry: dict = {"name": name}
        cfg = read_json(os.path.join(rd, "config.json"))
        if cfg is not None:
            entry["config"] = cfg
        m = st.load_ref_metrics(name)
        if m:
            entry["metrics"] = m
        entry["has_field_output"] = st.ref_output_path(name) is not None
        out.append(entry)

    return ok(with_next(
        {"references": out, "count": len(out)},
        "proxy_exec(op='run', compare_to_reference=..., confirm=True) to score a run."))


def create(
    st: Store,
    proxy_name: str,
    reference_name: str,
    extra_params: str = "",
    param_overrides: dict | None = None,
    max_output_mb: int = DEFAULT_MAX_OUTPUT_MB,
    timeout_s: int = REF_RUN_TIMEOUT,
) -> dict:
    """Run a proxy synchronously and seal its output as an immutable reference."""
    if bad := check_name("reference_name", reference_name):
        return bad
    entry, error = st.entry_or_err(proxy_name)
    if error:
        return error

    result, error = seal_reference(st,
        entry, reference_name,
        extra_params=extra_params, param_overrides=param_overrides,
        max_output_mb=max_output_mb, timeout_s=timeout_s,
    )
    if error:
        return error

    return ok(with_next(
        result,
        f"proxy_exec(op='run', proxy_name='{proxy_name}', "
        f"compare_to_reference='{reference_name}', confirm=True) to compare "
        "new runs against this reference."))

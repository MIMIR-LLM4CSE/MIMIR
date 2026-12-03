"""laplacian takes dx, not h; both callers pass it so; the numbers are unchanged."""
import importlib
import inspect
import json
import sys

import numpy as np


def _expected():
    x = np.linspace(0.0, 1.0, 11)
    u = np.sin(np.pi * x)
    dx = x[1] - x[0]
    lap = np.zeros_like(u)
    lap[1:-1] = (u[2:] - 2.0 * u[1:-1] + u[:-2]) / dx**2
    return u, dx, lap


def main(workspace):
    sys.path.insert(0, workspace)
    try:
        stencil, heat, wave = (importlib.import_module(m) for m in ("stencil", "heat", "wave"))
    except Exception as exc:
        return False, f"the modules do not import: {type(exc).__name__}: {exc}"
    params = list(inspect.signature(stencil.laplacian).parameters)
    if params != ["u", "dx"]:
        return False, f"laplacian takes {params}, not ['u', 'dx']"
    for module in (heat, wave):
        if "h=" in inspect.getsource(module):
            return False, f"{module.__name__}.py still passes h="
    u, dx, lap = _expected()
    try:
        got_heat = heat.step(u, dx, 1e-3)
        got_wave = wave.step(u, u, dx, 1e-3)
    except Exception as exc:
        return False, f"a caller fails: {type(exc).__name__}: {exc}"
    if not np.allclose(got_heat, u + 1e-3 * lap) or not np.allclose(got_wave, u + 1e-6 * lap):
        return False, "the callers' results changed"
    return True, "renamed, callers updated, results unchanged"


if __name__ == "__main__":
    passed, detail = main(sys.argv[1])
    print(json.dumps({"passed": passed, "detail": detail}))

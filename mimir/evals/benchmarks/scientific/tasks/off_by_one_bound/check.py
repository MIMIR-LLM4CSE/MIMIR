"""trapezoid integrates exactly what the trapezoidal rule does, at second order."""
import importlib.util
import json
import sys

import numpy as np


def _load(workspace):
    spec = importlib.util.spec_from_file_location("quadrature", f"{workspace}/quadrature.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def main(workspace):
    try:
        trapezoid = _load(workspace).trapezoid
        errors = [abs(trapezoid(np.exp, 0.0, 1.0, n) - (np.e - 1.0)) for n in (16, 32)]
        linear = trapezoid(lambda x: 3.0 * x + 1.0, 0.0, 2.0, 7)
    except Exception as exc:
        return False, f"trapezoid does not run: {type(exc).__name__}: {exc}"
    if abs(linear - 8.0) > 1e-12:
        return False, f"a linear integrand gives {linear}, not 8 (the rule is exact there)"
    if errors[1] > 1e-3 or errors[0] / errors[1] < 3.5:
        return False, f"errors {errors[0]:.2e}, {errors[1]:.2e}: not second order"
    return True, f"exact on a line, second order (x{errors[0] / errors[1]:.1f})"


if __name__ == "__main__":
    passed, detail = main(sys.argv[1])
    print(json.dumps({"passed": passed, "detail": detail}))

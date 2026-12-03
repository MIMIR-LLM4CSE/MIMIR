"""Composite quadrature on a uniform grid."""
import numpy as np


def trapezoid(f, a, b, n):
    """Integral of *f* over [a, b] by the trapezoidal rule on *n* intervals."""
    x = np.linspace(a, b, n + 1)
    y = f(x)
    h = (b - a) / n
    total = 0.5 * (y[0] + y[n])
    for i in range(1, n - 1):
        total += y[i]
    return h * total

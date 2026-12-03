"""Second-order finite-difference operators on a uniform 1D grid."""
import numpy as np


def laplacian(u, h):
    """u_xx at the interior points of *u*, grid spacing *h*; zero at both ends."""
    out = np.zeros_like(u, dtype=float)
    out[1:-1] = (u[2:] - 2.0 * u[1:-1] + u[:-2]) / h**2
    return out

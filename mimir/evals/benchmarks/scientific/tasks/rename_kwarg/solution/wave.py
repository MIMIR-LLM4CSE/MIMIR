"""Leapfrog time stepping of u_tt = c^2 u_xx with zero ends."""
from stencil import laplacian


def step(u, u_prev, dx, dt, c=1.0):
    """One leapfrog step; returns the new field."""
    return 2.0 * u - u_prev + (c * dt) ** 2 * laplacian(u, dx=dx)

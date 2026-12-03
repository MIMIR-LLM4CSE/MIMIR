"""Explicit time stepping of u_t = u_xx with zero ends."""
from stencil import laplacian


def step(u, dx, dt):
    """One forward Euler step."""
    return u + dt * laplacian(u, dx=dx)

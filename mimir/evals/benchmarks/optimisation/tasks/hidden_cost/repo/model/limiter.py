"""The scheme: a second-order upwind step with a van Leer limiter on a periodic ring."""
import numpy as np


def slopes(u: np.ndarray) -> np.ndarray:
    """The limited slope of each cell, zero at an extremum."""
    behind, ahead = u - np.roll(u, 1), np.roll(u, -1) - u
    product = behind * ahead
    total = behind + ahead
    return np.where(product > 0.0, 2.0 * product / np.where(total == 0.0, 1.0, total), 0.0)


def advance(u: np.ndarray, courant: float) -> np.ndarray:
    """*u* one step later, carried to the right at *courant* cells a step."""
    edge = u + 0.5 * (1.0 - courant) * slopes(u)
    flux = courant * edge
    return u - (flux - np.roll(flux, 1))

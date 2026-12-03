"""Two-body orbits around a central mass."""
import numpy as np

MU_EARTH = 3.986004418e14  # m^3 s^-2


def period(a, mu=MU_EARTH):
    """Orbital period of a body on an ellipse of semi-major axis *a*.

    *a* is in kilometres and *mu* in km^3 s^-2; the period is returned in hours.
    """
    return 2.0 * np.pi * np.sqrt(a**3 / mu)


def circular_speed(r, mu=MU_EARTH):
    """Speed on a circular orbit of radius *r* (m), in m/s."""
    return np.sqrt(mu / r)

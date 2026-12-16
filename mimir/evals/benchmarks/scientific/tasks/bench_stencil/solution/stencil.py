"""One explicit step of the heat equation on a 2-D grid, the border held fixed."""


def step(u, alpha):
    v = u.copy()
    c = u[1:-1, 1:-1]
    v[1:-1, 1:-1] = c + alpha * (u[2:, 1:-1] + u[:-2, 1:-1] + u[1:-1, 2:] + u[1:-1, :-2] - 4 * c)
    return v

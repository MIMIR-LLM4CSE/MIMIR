"""Advance a 2-D heat field and write it; prints the solver's own timer."""
import os
import sys
import time

import numpy as np

from stencil import step


def main(out: str) -> None:
    n, steps = 128, 40
    u = np.zeros((n, n))
    u[n // 4:n // 2, n // 4:n // 2] = 1.0
    start = time.perf_counter()
    for _ in range(steps):
        u = step(u, 0.1)
    elapsed = time.perf_counter() - start
    os.makedirs(out, exist_ok=True)
    np.save(os.path.join(out, "u.npy"), u)
    print(f"Elapsed: {elapsed:.6f} s")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "out")

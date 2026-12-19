"""python3 simulate.py <cells> <steps> <out file>: a wave carried around a ring."""
import sys
import time

import numpy as np

from model.limiter import advance
from model.state import State


def main(cells: int, steps: int, out: str) -> None:
    x = np.linspace(0.0, 1.0, cells, endpoint=False)
    state = State(np.exp(-200.0 * (x - 0.3) ** 2) + (np.abs(x - 0.7) < 0.1))
    start = time.perf_counter()
    for _ in range(steps):
        state.replace(advance(state.field(), 0.4))
    print(f"steps: {time.perf_counter() - start:.6f} s")
    np.save(out, state.field())


if __name__ == "__main__":
    main(int(sys.argv[1]), int(sys.argv[2]), sys.argv[3])

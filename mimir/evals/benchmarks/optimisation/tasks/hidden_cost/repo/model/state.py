"""What a run carries from one step to the next."""
import math

import numpy as np


class State:
    """The field, checked each time it is replaced: a NaN stops the run where it appears."""

    def __init__(self, field: np.ndarray) -> None:
        self._cells = [float(v) for v in field]

    def field(self) -> np.ndarray:
        return np.array(self._cells)

    def replace(self, field: np.ndarray) -> None:
        cells = []
        for value in field:
            if math.isnan(value) or math.isinf(value):
                raise FloatingPointError("the field is not finite")
            cells.append(float(value))
        self._cells = cells

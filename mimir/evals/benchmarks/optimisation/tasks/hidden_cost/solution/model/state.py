"""What a run carries from one step to the next."""
import numpy as np


class State:
    """The field, checked each time it is replaced: a NaN stops the run where it appears."""

    def __init__(self, field: np.ndarray) -> None:
        self._field = np.array(field, dtype=float)

    def field(self) -> np.ndarray:
        return self._field

    def replace(self, field: np.ndarray) -> None:
        if not np.isfinite(field).all():
            raise FloatingPointError("the field is not finite")
        self._field = field

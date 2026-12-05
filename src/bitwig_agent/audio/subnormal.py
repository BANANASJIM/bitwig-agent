"""IIR filtering that stays out of the subnormal float range."""

from __future__ import annotations

from collections.abc import Callable

import numpy as np
from numpy.typing import NDArray

OFFSET = 1e-18
FLOOR = 1e-15

Signal = NDArray[np.float64]


def filtered(run: Callable[[Signal], Signal], x: Signal) -> Signal:
    y = run(x + OFFSET)
    y[np.abs(y) < FLOOR] = 0.0
    return y

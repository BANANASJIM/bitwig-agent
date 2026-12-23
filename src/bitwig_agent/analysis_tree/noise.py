"""How far renders of the same project state differ, per source: the noise floor a change must exceed.

null = 10 log10(mean((a-b)^2) / mean(a^2)) dB over both channels; about +3 dB means two renders are
uncorrelated, a very negative value or `exact` means a render of this source repeats. Needs the audio extra."""

from __future__ import annotations

import itertools
import math
from collections.abc import Sequence
from typing import Any

import numpy as np
from numpy.typing import NDArray

from bitwig_agent.audio import source

PAIR_SIZE = 2


def _mean_square_db(values: NDArray[np.float64]) -> float | None:
    scale = float(np.max(np.abs(values)))
    if scale <= 0.0:
        return None
    scaled = values / scale
    return 20.0 * math.log10(scale) + 10.0 * math.log10(float(np.mean(scaled * scaled)))


def null_residual(first: str, second: str) -> dict[str, Any]:
    """{exact, nullDb, residualDb} of two matching-shape files; nullDb and residualDb are None when the
    renders are identical (nothing differs) and nullDb also when the first is silent."""
    a, b = source.load(first), source.load(second)
    if len(a.channels) != len(b.channels):
        raise ValueError(f"channel count mismatch: {len(a.channels)} vs {len(b.channels)}")
    if a.frames == 0 or b.frames == 0:
        raise ValueError("cannot compute null residual of empty audio")
    if a.frames != b.frames:
        raise ValueError(f"frame count mismatch: {a.frames} vs {b.frames}")
    x = np.stack(a.channels)
    y = np.stack(b.channels)
    if np.array_equal(x, y):
        return {"exact": True, "nullDb": None, "residualDb": None}
    residual_db = _mean_square_db(x - y)
    assert residual_db is not None
    power_db = _mean_square_db(x)
    return {
        "exact": False,
        "nullDb": round(residual_db - power_db, 2) if power_db is not None else None,
        "residualDb": round(residual_db, 2),
    }


def worst_null_residual(paths: Sequence[str]) -> dict[str, Any]:
    """The null residual of the worst pair among the renders (the one with the largest residual); exact only when
    every pair is."""
    if len(paths) < PAIR_SIZE:
        raise ValueError("worst_null_residual requires at least two files")
    pairs = [null_residual(a, b) for a, b in itertools.combinations(paths, PAIR_SIZE)]
    return max(pairs, key=lambda r: -math.inf if r["exact"] else r["residualDb"])

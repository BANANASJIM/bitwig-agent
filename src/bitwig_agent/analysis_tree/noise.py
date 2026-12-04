"""How far two renders of the same project state differ, per source: the noise floor a change must exceed.

null = 10 log10(mean((a-b)^2) / mean(a^2)) dB over both channels; about +3 dB means the two renders are
uncorrelated, a very negative value or `exact` means a render of this source repeats. Needs the audio extra."""

from __future__ import annotations

import itertools
import math
from collections.abc import Sequence
from typing import Any

import numpy as np

from bitwig_agent.audio import source


def null_residual(first: str, second: str) -> dict[str, Any]:
    """{exact, nullDb, residualDb} of two files over their common length; nullDb and residualDb are None when the
    renders are identical (nothing differs) and nullDb also when the first is silent."""
    a, b = source.load(first), source.load(second)
    frames = min(a.frames, b.frames)
    x = np.stack([c[:frames] for c in a.channels])
    y = np.stack([c[:frames] for c in b.channels])
    if np.array_equal(x, y):
        return {"exact": True, "nullDb": None, "residualDb": None}
    residual = float(np.mean((x - y) ** 2))
    power = float(np.mean(x**2))
    return {
        "exact": False,
        "nullDb": round(10 * math.log10(residual / power), 2) if power > 0 else None,
        "residualDb": round(10 * math.log10(residual), 2),
    }


def worst_null_residual(paths: Sequence[str]) -> dict[str, Any]:
    """The null residual of the worst pair among the renders (the one with the largest residual); exact only when
    every pair is."""
    pairs = [null_residual(a, b) for a, b in itertools.combinations(paths, 2)]
    return max(pairs, key=lambda r: -math.inf if r["exact"] else r["residualDb"])

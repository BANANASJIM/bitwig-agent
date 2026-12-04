"""The 1/3-octave grid and the integration of a power spectrum into it, for the metrics that report band levels.

Centres are 1000 * 2^(k/3) Hz (exact base-two thirds, as the reference measurements use); a band spans the centre
divided and multiplied by 2^(1/6) (lower edge included, upper excluded).
"""

from __future__ import annotations

import numpy as np
from numpy.typing import NDArray

EDGE_RATIO = 2 ** (1 / 6)
REFERENCE_HZ = 1000.0
MAX_STEPS = 40  # thirds either side of the reference: far wider than any audible range
SILENT_POWER = 1e-20  # summed band power below this counts as no signal

Vector = NDArray[np.float64]


def centers(lo_hz: float, hi_hz: float) -> list[float]:
    """Band centres from lo_hz to hi_hz inclusive; a caller wanting the whole band under Nyquist passes
    rate / 2 / EDGE_RATIO as hi_hz, a caller capping the range passes the smaller of the two."""
    return [c for c in (REFERENCE_HZ * 2.0 ** (k / 3) for k in range(-MAX_STEPS, MAX_STEPS + 1)) if lo_hz <= c <= hi_hz]


def band_power(freqs: Vector, power: Vector, band_centers: list[float]) -> Vector:
    """The sum of the power-spectrum bins inside each band."""
    return np.array([power[(freqs >= c / EDGE_RATIO) & (freqs < c * EDGE_RATIO)].sum() for c in band_centers])


def levels_db(bands: Vector, reference: float | None = None) -> Vector | None:
    """10 log10 of each band's power over reference, or over the bands' total power when reference is None; None when
    that reference is below SILENT_POWER (no signal)."""
    ref = float(bands.sum()) if reference is None else reference
    if ref < SILENT_POWER:
        return None
    return np.asarray(10 * np.log10(np.maximum(bands, SILENT_POWER) / ref), dtype=np.float64)

"""Frequency bands for audio metrics: the requested [lo, hi] Hz pairs fitted to a sample rate and zero-phase filtered.

Shared by the audio metrics that look at a band at a time (stereo, pump). numpy and scipy are the optional [audio] extra.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from scipy.signal import butter, sosfiltfilt

from bitwig_agent.audio.source import Signal, WavError

DEFAULT_BANDS: tuple[tuple[float, float], ...] = ((0, 120), (120, 500), (500, 2000), (2000, 6000), (6000, 16000))
ORDER = 4  # Butterworth order of each edge (a band-pass is twice that); applied forward and backward, so zero phase
TOP_FRACTION = 0.99  # a band's upper edge stops this fraction of the way to Nyquist
MIN_SAMPLES = 256  # fewer than this and the filter's edge padding does not fit


@dataclass(frozen=True)
class Band:
    name: str  # the band as requested, "lo-hi" in Hz
    lo: float
    hi: float  # as used: at most TOP_FRACTION of Nyquist
    clamped: bool


def band_name(lo: float, hi: float) -> str:
    return f"{lo:g}-{hi:g}"


def fit(bands: Sequence[Sequence[float]] | None, rate: int) -> tuple[list[Band], list[str]]:
    """The bands that fit under Nyquist (the requested ones, or DEFAULT_BANDS) and the names of those that start above it."""
    top = rate / 2 * TOP_FRACTION
    fitted: list[Band] = []
    skipped: list[str] = []
    for lo, hi in bands or DEFAULT_BANDS:
        name = band_name(lo, hi)
        if lo >= top:
            skipped.append(name)
        else:
            fitted.append(Band(name, lo, min(hi, top), hi > top))
    return fitted, skipped


def band_fields(band: Band) -> dict[str, object]:
    return {
        "band": band.name,
        "loHz": band.lo,
        "hiHz": round(band.hi, 1),
        **({"clamped": True} if band.clamped else {}),
    }


def bandpass(x: Signal, rate: int, band: Band) -> Signal:
    """x through a zero-phase Butterworth band-pass (a low-pass for a band starting at 0 Hz)."""
    if len(x) < MIN_SAMPLES:
        raise WavError(f"{len(x)} samples are too few to filter into bands (at least {MIN_SAMPLES})")
    nyquist = rate / 2
    if band.lo <= 0:
        sos = butter(ORDER, band.hi / nyquist, btype="lowpass", output="sos")
    else:
        sos = butter(ORDER, [band.lo / nyquist, band.hi / nyquist], btype="bandpass", output="sos")
    filtered: Signal = sosfiltfilt(sos, x)
    return filtered

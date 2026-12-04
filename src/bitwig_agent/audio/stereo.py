"""audio.stereo: how left and right relate, per band and as a whole, and what folding to mono costs in loudness."""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any

import numpy as np

from bitwig_agent.analysis.metrics import Metric
from bitwig_agent.audio import bandsplit, loudness
from bitwig_agent.audio.source import Signal, WavError
from bitwig_agent.audio.spans import Clip

SILENT_POWER = 1e-12  # mean square below this counts as no signal (-120 dBFS)

UNITS = {
    "correlation": "Pearson r, -1..1",
    "sideFraction": "side power / (mid + side power), 0..1",
    "sideToMidDb": "dB",
    "loHz": "Hz",
    "hiHz": "Hz",
    "stereoLufs": "LUFS",
    "monoLufs": "LUFS",
    "monoFoldLu": "LU",
}
RESOLUTION = {
    "correlation": 0.001,
    "sideFraction": 0.0001,
    "sideToMidDb": 0.01,
    "stereoLufs": 0.01,
    "monoLufs": 0.01,
    "monoFoldLu": 0.01,
}
METHOD = (
    "Pearson correlation of L and R, side (L-R)/2 against mid (L+R)/2 power, per zero-phase Butterworth band "
    f"(order {bandsplit.ORDER} per edge); mono fold = ITU-R BS.1770-4 integrated loudness of the mid signal on both "
    "channels minus that of L and R"
)


def _power(x: Signal) -> float:
    return float(np.mean(x * x))


def pearson(a: Signal, b: Signal) -> float | None:
    """Correlation of two equally long signals; None when either has no power."""
    a, b = a - a.mean(), b - b.mean()
    if _power(a) < SILENT_POWER or _power(b) < SILENT_POWER:
        return None
    return float(a @ b) / math.sqrt(float(a @ a) * float(b @ b))


def balance(left: Signal, right: Signal) -> dict[str, Any]:
    """Correlation, side fraction and side-to-mid ratio of one pair of signals."""
    side, mid = _power((left - right) / 2), _power((left + right) / 2)
    total = side + mid
    corr = pearson(left, right)
    return {
        "correlation": None if corr is None else round(corr, 3),
        "sideFraction": round(side / total, 4) if total >= SILENT_POWER else None,
        "sideToMidDb": round(10 * math.log10(side / mid), 2) if side > 0 and mid > 0 else None,
    }


def mono_fold(left: Signal, right: Signal, rate: int) -> dict[str, Any]:
    """BS.1770 integrated loudness of L and R, of their mid signal on both channels, and the difference (negative =
    the fold loses level)."""
    mid = (left + right) / 2
    stereo = loudness.integrated_lufs([left, right], rate)
    mono = loudness.integrated_lufs([mid, mid], rate)
    fold = None if stereo is None or mono is None else round(mono - stereo, 2)
    return {"stereoLufs": stereo, "monoLufs": mono, "monoFoldLu": fold}


def stereo_metric(clip: Clip, args: Mapping[str, Any]) -> dict[str, Any]:
    if len(clip.source.channels) < 2:  # noqa: PLR2004 - left and right
        raise WavError("stereo needs a file with two channels")
    left, right = clip.channels[:2]
    fitted, skipped = bandsplit.fit(args.get("bands"), clip.rate)
    lead = bandsplit.lead_samples(fitted, clip.rate) if fitted else 0
    whole = clip.source.channels[:2]  # the filters start before the span, where the file has audio
    rows = [
        {
            **bandsplit.band_fields(band),
            **balance(*(bandsplit.bandpass_span(ch, clip.rate, band, (clip.start, clip.end), lead) for ch in whole)),
        }
        for band in fitted
    ]
    out: dict[str, Any] = {**balance(left, right), **mono_fold(left, right, clip.rate), "bands": rows}
    if skipped:
        out["skippedBands"] = skipped
    return out


METRIC = Metric("audio.stereo", ("audio",), METHOD, stereo_metric, UNITS, requires="audio", resolution=RESOLUTION)

"""audio.pump: the beat-synchronous envelope of each band: how deep it dips after a beat and how long it takes to come back.

Measures sidechain-style ducking (or any pulsing) from the file alone. The envelope is the 5 ms RMS of a zero-phase
band-pass; each analysis window starts on a beat of the stepBeats grid, and the level before the beat is the reference.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import numpy as np
from numpy.typing import NDArray
from scipy.ndimage import uniform_filter1d

from bitwig_agent.analysis.metrics import Metric
from bitwig_agent.audio import bandsplit
from bitwig_agent.audio.source import Signal
from bitwig_agent.audio.spans import Clip

ENVELOPE_SECONDS = 0.005  # RMS window of the envelope
PRE_FAR_SECONDS, PRE_NEAR_SECONDS = 0.030, 0.010  # the pre-beat level is the median over this span before the beat
SILENT_DB = -80.0  # a pre-beat level under this (dBFS of the band) is no signal: the beat is not measured
FLOOR_POWER = 1e-12
FILTER_LEAD_SECONDS = 0.25  # audio read before a section start, so the band-pass has settled by the first beat
MAX_POINTS = 200  # points of the averaged beat envelope
MIN_HOP_SECONDS = 0.01
SETTLED_PERCENTILE = 90  # the settled level: this percentile of the envelope over the second half of the window
DEFAULT_STEP_BEATS = 1.0
DEFAULT_RECOVERY_DB = 1.0
DEFAULT_DIP_SECONDS = 0.12  # the dip is searched this long after the beat, or half the window if that is shorter

Matrix = NDArray[np.float64]

UNITS = {
    "medianDipDb": "dB re reference level",
    "dipDbP25": "dB re reference level",
    "dipDbP75": "dB re reference level",
    "medianDipMs": "ms after the beat",
    "medianRecoveryMs": "ms after the dip",
    "recoveredFraction": "fraction of measured beats",
    "envelopeDb": "dB re reference level, mean over beats",
    "envelopeTimesMs": "ms after the beat",
    "loHz": "Hz",
    "hiHz": "Hz",
}
METHOD = (
    f"{ENVELOPE_SECONDS * 1000:g} ms RMS envelope of a zero-phase Butterworth band-pass (order {bandsplit.ORDER} per "
    "edge) in a window from each beat of the stepBeats grid; dip = lowest envelope within dipWindowMs of the beat "
    f"against the reference level (referenceLevel pre: median envelope {PRE_FAR_SECONDS * 1000:g}-{PRE_NEAR_SECONDS * 1000:g} ms "
    f"before the beat; settled: {SETTLED_PERCENTILE}th percentile over the second half of the window); recovery = time "
    "from the dip until the envelope is within recoveryDb of that level"
)


def _beat_samples(clip: Clip, step_beats: float, window: int, origin: int, available: int) -> NDArray[np.intp]:
    """Sample index (relative to origin) of every beat of the step grid whose window and pre-beat span lie in the signal."""
    tempo, rate = clip.tempo, clip.rate
    assert tempo is not None  # the schema requires bpm for pump
    first = math.ceil(tempo.beat(clip.start / rate) / step_beats - 1e-9)
    last = math.floor(tempo.beat(clip.end / rate) / step_beats + 1e-9)
    samples = [round(tempo.seconds(k * step_beats) * rate) - origin for k in range(first, last + 1)]
    pre = round(PRE_FAR_SECONDS * rate)
    return np.array([s for s in samples if s - pre >= 0 and s + window <= available], dtype=np.intp)


def _envelope_db(x: Signal, rate: int) -> Signal:
    power = uniform_filter1d(x * x, size=max(1, round(ENVELOPE_SECONDS * rate)), mode="nearest")
    return np.asarray(10 * np.log10(np.maximum(power, FLOOR_POWER)))


def _hop(window: int, rate: int) -> int:
    return max(round(MIN_HOP_SECONDS * rate), math.ceil(window / MAX_POINTS))


@dataclass(frozen=True)
class Plan:
    """What one beat window is measured with: its length and the dip search in samples, the recovery threshold and the reference."""

    rate: int
    window: int
    dip_window: int
    recovery_db: float
    settled: bool


def _measure(env: Signal, beats: NDArray[np.intp], plan: Plan) -> dict[str, Any]:
    """Dip and recovery statistics of one band's envelope over the beats whose pre-beat level is above SILENT_DB."""
    rate, window = plan.rate, plan.window
    near, far = round(PRE_NEAR_SECONDS * rate), round(PRE_FAR_SECONDS * rate)
    pre_cols = beats[:, None] + np.arange(-far, -near)
    pre = np.median(env[pre_cols], axis=1)
    keep = pre > SILENT_DB
    if not keep.any():
        return {"beats": 0}
    raw: Matrix = env[beats[keep][:, None] + np.arange(window)]
    level = np.percentile(raw[:, window // 2 :], SETTLED_PERCENTILE, axis=1) if plan.settled else pre[keep]
    windows: Matrix = raw - level[:, None]
    dip_at = windows[:, : plan.dip_window].argmin(axis=1)
    depth = windows[np.arange(len(windows)), dip_at]
    after = np.arange(window)[None, :] >= dip_at[:, None]
    back = after & (windows >= -plan.recovery_db)
    recovered = back.any(axis=1)
    recovery_ms = (back.argmax(axis=1) - dip_at)[recovered] / rate * 1000
    p25, p75 = np.percentile(depth, [25, 75])
    hop = _hop(window, rate)
    return {
        "beats": int(keep.sum()),
        "medianDipDb": round(float(np.median(depth)), 2),
        "dipDbP25": round(float(p25), 2),
        "dipDbP75": round(float(p75), 2),
        "medianDipMs": round(float(np.median(dip_at)) / rate * 1000, 1),
        "medianRecoveryMs": round(float(np.median(recovery_ms)), 1) if recovered.any() else None,
        "recoveredFraction": round(float(recovered.mean()), 3),
        "envelopeDb": [round(float(v), 2) for v in windows.mean(axis=0)[::hop]],
    }


def pump_metric(clip: Clip, args: Mapping[str, Any]) -> dict[str, Any]:
    rate = clip.rate
    step_beats = float(args.get("stepBeats", DEFAULT_STEP_BEATS))
    recovery_db = float(args.get("recoveryDb", DEFAULT_RECOVERY_DB))
    settled = args.get("referenceLevel") == "settled"
    tempo = clip.tempo
    assert tempo is not None  # the schema requires bpm for pump
    window = round((tempo.seconds(step_beats) - tempo.seconds(0)) * rate)
    dip_window = min(window // 2, round(float(args.get("dipWindowMs", DEFAULT_DIP_SECONDS * 1000)) / 1000 * rate))
    origin = max(0, clip.start - round(FILTER_LEAD_SECONDS * rate))  # the pre-beat span may reach before the section
    segment = clip.signal[origin : clip.end]
    plan = Plan(rate, window, dip_window, recovery_db, settled)
    beats = _beat_samples(clip, step_beats, window, origin, len(segment))
    fitted, skipped = bandsplit.fit(args.get("bands"), rate)
    rows = []
    for band in fitted:
        env = _envelope_db(bandsplit.bandpass(segment, rate, band), rate)
        rows.append(
            {
                **bandsplit.band_fields(band),
                **(_measure(env, beats, plan) if len(beats) else {"beats": 0}),
            }
        )
    out: dict[str, Any] = {
        "stepBeats": step_beats,
        "recoveryDb": recovery_db,
        "windowMs": round(window / rate * 1000, 1),
        "referenceLevel": "settled" if settled else "pre",
        "dipWindowMs": round(dip_window / rate * 1000, 1),
        "envelopeTimesMs": [round(i / rate * 1000, 1) for i in range(0, window, _hop(window, rate))],
        "bands": rows,
    }
    if skipped:
        out["skippedBands"] = skipped
    return out


SHARED = ("stepBeats", "recoveryDb", "windowMs", "dipWindowMs", "referenceLevel", "envelopeTimesMs")
METRIC = Metric("audio.pump", ("audio",), METHOD, pump_metric, UNITS, SHARED, requires="audio")

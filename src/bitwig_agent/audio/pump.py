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
from bitwig_agent.audio.beatgrid import grid_beats
from bitwig_agent.audio.source import Signal, WavError
from bitwig_agent.audio.spans import Clip

ENVELOPE_SECONDS = 0.005  # RMS window of the envelope
PRE_FAR_SECONDS, PRE_NEAR_SECONDS = 0.030, 0.010  # the pre-beat level is the median over this span before the beat
SILENT_DB = -80.0  # a pre-beat level under this (dBFS of the band) is no signal: the beat is not measured
FLOOR_POWER = 1e-12
CHUNK_SAMPLES = 1 << 21  # beat windows are measured this many envelope samples at a time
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
RESOLUTION = {
    "medianDipDb": 0.01,
    "dipDbP25": 0.01,
    "dipDbP75": 0.01,
    "medianDipMs": 0.1,
    "medianRecoveryMs": 0.1,
    "recoveredFraction": 0.001,
}
METHOD = (
    f"{ENVELOPE_SECONDS * 1000:g} ms RMS envelope of a zero-phase Butterworth band-pass (order {bandsplit.ORDER} per "
    "edge) in a window from each beat of the stepBeats grid; dip = lowest envelope within dipWindowMs of the beat "
    f"against the reference level (referenceLevel pre: median envelope {PRE_FAR_SECONDS * 1000:g}-{PRE_NEAR_SECONDS * 1000:g} ms "
    f"before the beat; settled: {SETTLED_PERCENTILE}th percentile over the second half of the window); recovery = time "
    "from the dip until the envelope is within recoveryDb of that level"
)


def _window_samples(clip: Clip, beat: float, step_beats: float) -> int:
    """Length of the step window that starts at beat, through the clip's tempo map."""
    tempo = clip.tempo
    assert tempo is not None  # the schema requires bpm or tempoChanges for pump
    return round((tempo.seconds(beat + step_beats) - tempo.seconds(beat)) * clip.rate)


def _beat_samples(
    clip: Clip, beats: list[float], step_beats: float, window: int, segment: tuple[int, int]
) -> NDArray[np.intp]:
    """Sample index (relative to origin) of every beat of the step grid whose window and pre-beat span lie in the
    signal (segment is its origin and length). The beats are averaged, so their windows must be as long as window: a tempo change between them is refused."""
    tempo, rate = clip.tempo, clip.rate
    assert tempo is not None
    origin, available = segment
    pre = round(PRE_FAR_SECONDS * rate)
    found = []
    for beat in beats:
        s = round(tempo.seconds(beat) * rate) - origin
        if s - pre < 0 or s + window > available:
            continue
        if abs(_window_samples(clip, beat, step_beats) - window) > 1:
            raise WavError(
                f"pump averages beats of one length: the {step_beats:g}-beat window is {window / rate * 1000:g} ms at the "
                f"first beat and {_window_samples(clip, beat, step_beats) / rate * 1000:g} ms at beat {beat:g}, so the "
                "span crosses a tempo change; analyze a section on each side of it"
            )
        found.append(s)
    return np.array(found, dtype=np.intp)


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


def _chunk(env: Signal, beats: NDArray[np.intp], plan: Plan) -> dict[str, Any] | None:
    """The dip and recovery of each beat of one chunk whose pre-beat level is above SILENT_DB; None when none is."""
    rate, window = plan.rate, plan.window
    near, far = round(PRE_NEAR_SECONDS * rate), round(PRE_FAR_SECONDS * rate)
    pre = np.median(env[beats[:, None] + np.arange(-far, -near)], axis=1)
    keep = pre > SILENT_DB
    if not keep.any():
        return None
    raw: Matrix = env[beats[keep][:, None] + np.arange(window)]
    level = np.percentile(raw[:, window // 2 :], SETTLED_PERCENTILE, axis=1) if plan.settled else pre[keep]
    windows: Matrix = raw - level[:, None]
    dip_at = windows[:, : plan.dip_window].argmin(axis=1)
    back = (np.arange(window)[None, :] >= dip_at[:, None]) & (windows >= -plan.recovery_db)
    recovered = back.any(axis=1)
    return {
        "depth": windows[np.arange(len(windows)), dip_at],
        "dip_at": dip_at,
        "recovered": recovered,
        "recovery": (back.argmax(axis=1) - dip_at)[recovered],
        "sum": windows.sum(axis=0),
    }


def _measure(env: Signal, beats: NDArray[np.intp], plan: Plan) -> dict[str, Any]:
    """Dip and recovery statistics of one band's envelope, a chunk of beats at a time (at most CHUNK_SAMPLES
    envelope samples in memory)."""
    rate = plan.rate
    step = max(1, CHUNK_SAMPLES // plan.window)
    parts = [p for i in range(0, len(beats), step) if (p := _chunk(env, beats[i : i + step], plan)) is not None]
    if not parts:
        return {"beats": 0}
    depth, dip_at, recovered = (np.concatenate([p[k] for p in parts]) for k in ("depth", "dip_at", "recovered"))
    recovery_ms = np.concatenate([p["recovery"] for p in parts]) / rate * 1000
    p25, p75 = np.percentile(depth, [25, 75])
    out: dict[str, Any] = {
        "beats": len(depth),
        "medianDipDb": round(float(np.median(depth)), 2),
        "dipDbP25": round(float(p25), 2),
        "dipDbP75": round(float(p75), 2),
        "medianDipMs": round(float(np.median(dip_at)) / rate * 1000, 1),
        "medianRecoveryMs": round(float(np.median(recovery_ms)), 1) if len(recovery_ms) else None,
        "recoveredFraction": round(float(recovered.mean()), 3),
        "envelopeDb": [
            round(float(v), 2) for v in (sum(p["sum"] for p in parts) / len(depth))[:: _hop(plan.window, rate)]
        ],
    }
    if out["medianDipDb"] > -plan.recovery_db:
        out.update(
            medianDipMs=None,
            medianRecoveryMs=None,
            reason=f"no dip: the median lowest envelope is within recoveryDb ({plan.recovery_db:g} dB) of the reference level",
        )
    return out


def pump_metric(clip: Clip, args: Mapping[str, Any]) -> dict[str, Any]:
    rate = clip.rate
    step_beats = float(args.get("stepBeats", DEFAULT_STEP_BEATS))
    recovery_db = float(args.get("recoveryDb", DEFAULT_RECOVERY_DB))
    settled = args.get("referenceLevel") == "settled"
    beats = grid_beats(clip, step_beats)
    tempo = clip.tempo
    assert tempo is not None  # the schema requires bpm or tempoChanges for pump
    window = _window_samples(clip, beats[0] if beats else tempo.beat(clip.start / rate), step_beats)
    dip_window = min(window // 2, round(float(args.get("dipWindowMs", DEFAULT_DIP_SECONDS * 1000)) / 1000 * rate))
    fitted, skipped = bandsplit.fit(args.get("bands"), rate)
    lead = max(bandsplit.lead_samples(fitted, rate) if fitted else 0, round(PRE_FAR_SECONDS * rate))
    origin = max(0, clip.start - lead)  # the filter and the pre-beat span reach back before the section
    segment = clip.signal[origin : clip.end]
    plan = Plan(rate, window, dip_window, recovery_db, settled)
    samples = _beat_samples(clip, beats, step_beats, window, (origin, len(segment)))
    rows = []
    for band in fitted:
        measured = {"beats": 0}
        if len(samples):  # nothing to filter for a span without a whole beat window
            measured = _measure(_envelope_db(bandsplit.bandpass(segment, rate, band), rate), samples, plan)
        rows.append({**bandsplit.band_fields(band), **measured})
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
METRIC = Metric("audio.pump", ("audio",), METHOD, pump_metric, UNITS, SHARED, requires="audio", resolution=RESOLUTION)

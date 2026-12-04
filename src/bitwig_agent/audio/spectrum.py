"""audio.spectrum: the long-term average spectrum, its tilt, and how spiky the high band is over time.

The LTAS is Welch's averaged periodogram summed into 1/3-octave bands (ISO 266 centres) as dB relative to the total;
the tilt is the least-squares slope of those levels over log2(frequency). The high-band envelope is the RMS (10 ms hops)
of a zero-phase band-pass (default 4-12 kHz); its p99 minus p50 says how far the loudest moments stand above the
typical level, and a spike is an envelope peak that stands spikeDb over the median of the surrounding half second.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any

import numpy as np
from scipy.ndimage import median_filter
from scipy.signal import find_peaks, welch

from bitwig_agent.analysis.metrics import Metric
from bitwig_agent.audio import bandsplit, thirdoctave
from bitwig_agent.audio.source import Signal, WavError
from bitwig_agent.audio.spans import Clip

FFT_SIZE = 8192
LTAS_RANGE_HZ = (25.0, 16000.0)  # centres kept
LTAS_FLOOR_DB = -100.0  # a band below this (re total) does not count towards the tilt
MIN_SAMPLES = 1024
DEFAULT_HF_BAND = (4000.0, 12000.0)
DEFAULT_SPIKE_DB = 8.0
DEFAULT_MAX_SPIKES = 10
HOP_SECONDS = 0.010
BASELINE_SECONDS = 0.5
MIN_SPIKE_GAP_SECONDS = 0.05
DEFAULT_BEATS_PER_BAR = 4.0
MIN_ENVELOPE_FRAMES = 10
MIN_TILT_BANDS = 3
SILENT_DB = -120.0  # a band whose RMS envelope never rises above this has no signal to measure
SILENCE_NOTE = "no signal in the high band: its level figures and spikes are null (the envelope has no level to report)"

UNITS = {
    "ltasDb": "dB re total power",
    "ltasCentersHz": "Hz",
    "tiltDbPerOctave": "dB/octave",
    "hfP50Db": "dBFS",
    "hfP99Db": "dBFS",
    "hfP99MinusP50Db": "dB",
    "hfSpikes": "count",
    "hfSpikesPerMinute": "per minute",
    "t": "s",
    "excessDb": "dB over the local median",
}
RESOLUTION = {
    "ltasDb": 0.01,
    "tiltDbPerOctave": 0.001,
    "hfP50Db": 0.01,
    "hfP99Db": 0.01,
    "hfP99MinusP50Db": 0.01,
    "hfSpikes": 1,
    "hfSpikesPerMinute": 0.01,
    "excessDb": 0.1,
}
METHOD = (
    f"Welch averaged periodogram ({FFT_SIZE}-point Hann segments) summed into 1/3-octave bands in dB re total power; "
    "tilt = least-squares slope of the band levels over log2(frequency); high-band envelope = "
    f"{HOP_SECONDS * 1000:g} ms RMS of a zero-phase Butterworth band-pass (order {bandsplit.ORDER} per edge); "
    f"spike = envelope peak at least spikeDb above the median of {BASELINE_SECONDS:g} s around it, peaks "
    f"{MIN_SPIKE_GAP_SECONDS * 1000:g} ms apart at least"
)


def ltas(x: Signal, rate: int) -> tuple[list[float], list[float]]:
    """1/3-octave levels in dB re the summed power of the bands, and their centres."""
    freqs, power = welch(x, rate, nperseg=min(FFT_SIZE, len(x)))
    band_centers = thirdoctave.centers(LTAS_RANGE_HZ[0], min(LTAS_RANGE_HZ[1], rate / 2 / thirdoctave.EDGE_RATIO))
    levels = thirdoctave.levels_db(thirdoctave.band_power(freqs, power, band_centers))
    return ([] if levels is None else [round(float(v), 2) for v in levels]), band_centers


def tilt(levels: list[float], centers: list[float]) -> float | None:
    """Slope in dB per octave of the band levels above LTAS_FLOOR_DB; None with fewer than three bands."""
    pairs = [(math.log2(c), v) for c, v in zip(centers, levels, strict=True) if v > LTAS_FLOOR_DB]
    if len(pairs) < MIN_TILT_BANDS:
        return None
    octaves, db = np.array(pairs).T
    return round(float(np.polyfit(octaves, db, 1)[0]), 3)


def hf_envelope_db(clip: Clip, band: bandsplit.Band, hop: int) -> Signal:
    """dBFS of the band's RMS over hops of hop samples of the clip body."""
    rate = clip.rate
    lead = bandsplit.lead_samples([band], rate)
    filtered = bandsplit.bandpass_span(clip.signal, rate, band, (clip.start, clip.end), lead)
    frames = len(filtered) // hop
    rms = np.sqrt(np.mean(filtered[: frames * hop].reshape(frames, hop) ** 2, axis=1))
    return 20 * np.log10(np.maximum(rms, 1e-12))


def hf_spikes(
    clip: Clip, band: bandsplit.Band, spike_db: float, max_spikes: int, beats_per_bar: float
) -> dict[str, Any]:
    """p50, p99 and their difference of the band's envelope, and its spikes: count, rate and the strongest ones."""
    hop = max(1, round(HOP_SECONDS * clip.rate))
    hop_seconds = hop / clip.rate  # the frames are whole samples, so times and rates follow the actual hop
    env = hf_envelope_db(clip, band, hop)
    if len(env) < MIN_ENVELOPE_FRAMES:
        return {"hfNote": f"the span is too short for the {HOP_SECONDS * 1000:g} ms high-band envelope"}
    if np.max(env) < SILENT_DB:
        return {
            "hfBandHz": [band.lo, round(band.hi, 1)],
            **dict.fromkeys(("hfP50Db", "hfP99Db", "hfP99MinusP50Db", "hfSpikes", "hfSpikesPerMinute"), None),
            "spikeDb": spike_db,
            "spikes": [],
            "silenceNote": SILENCE_NOTE,
        }
    p50, p99 = (float(v) for v in np.percentile(env, [50, 99]))
    size = max(3, round(BASELINE_SECONDS / hop_seconds)) | 1
    excess = env - median_filter(env, size=size, mode="nearest")
    peaks, _ = find_peaks(excess, height=spike_db, distance=max(1, round(MIN_SPIKE_GAP_SECONDS / hop_seconds)))
    minutes = len(env) * hop_seconds / 60
    strongest = sorted(peaks, key=lambda i: -excess[i])[:max_spikes]
    rows = []
    for i in sorted(int(p) for p in strongest):
        t = clip.start / clip.rate + (i + 0.5) * hop_seconds
        row: dict[str, Any] = {"t": round(t, 3), "excessDb": round(float(excess[i]), 1)}
        if clip.tempo is not None:
            beat = clip.beat(t)
            row |= {"beat": round(beat, 3), "bar": math.floor(beat / beats_per_bar) + 1}
        rows.append(row)
    return {
        "hfBandHz": [band.lo, round(band.hi, 1)],
        "hfP50Db": round(p50, 2),
        "hfP99Db": round(p99, 2),
        "hfP99MinusP50Db": round(p99 - p50, 2),
        "spikeDb": spike_db,
        "hfSpikes": len(peaks),
        "hfSpikesPerMinute": round(len(peaks) / minutes, 2),
        "spikes": rows,
    }


def spectrum_metric(clip: Clip, args: Mapping[str, Any]) -> dict[str, Any]:
    """LTAS, tilt and the high-band spike statistics of the analyzed channel."""
    body = clip.body
    if len(body) < MIN_SAMPLES:
        raise WavError(f"{len(body)} samples are too few for a spectrum (at least {MIN_SAMPLES})")
    levels, centers = ltas(body, clip.rate)
    out: dict[str, Any] = {"ltasCentersHz": [round(c, 1) for c in centers], "ltasDb": levels or None}
    out["tiltDbPerOctave"] = tilt(levels, centers) if levels else None
    lo, hi = args.get("hfBand", DEFAULT_HF_BAND)
    fitted, _ = bandsplit.fit([[lo, hi]], clip.rate)
    if not fitted:
        return {**out, "hfNote": f"the high band starts at or above Nyquist ({clip.rate / 2:g} Hz)"}
    return out | hf_spikes(
        clip,
        fitted[0],
        float(args.get("spikeDb", DEFAULT_SPIKE_DB)),
        int(args.get("maxSpikes", DEFAULT_MAX_SPIKES)),
        float(args.get("beatsPerBar", DEFAULT_BEATS_PER_BAR)),
    )


METRIC = Metric(
    "audio.spectrum",
    ("audio",),
    METHOD,
    spectrum_metric,
    UNITS,
    shared=("ltasCentersHz",),
    requires="audio",
    resolution=RESOLUTION,
)

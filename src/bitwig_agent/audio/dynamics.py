"""audio.dynamics: how much headroom the peaks keep over the loudness, and how hard the downbeats hit."""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any

import numpy as np

from bitwig_agent.analysis.metrics import Metric
from bitwig_agent.audio import loudness
from bitwig_agent.audio.beatgrid import grid_samples
from bitwig_agent.audio.source import Signal
from bitwig_agent.audio.spans import Clip

DEFAULT_NEAR_PEAK_DB = 1.0
DEFAULT_BEATS_PER_BAR = 4.0
PUNCH_POST_SECONDS = 0.030  # the peak is taken over this long from the downbeat
PUNCH_PRE_SECONDS = (0.060, 0.010)  # the reference RMS is taken from 60 ms to 10 ms before it
SILENT_POWER = 1e-12
MIN_LOUDNESS_SECONDS = loudness.SUB_BLOCK_SECONDS * loudness.MOMENTARY_SUB  # one 400 ms block

UNITS = {
    "crestFactorDb": "dB",
    "peakDbfs": "dBFS",
    "rmsDbfs": "dBFS",
    "integratedLufs": "LUFS",
    "truePeakDbtp": "dBTP",
    "shortTermMaxLufs": "LUFS",
    "plrLu": "LU",
    "psrLu": "LU",
    "nearPeakRatio": "fraction of samples",
    "downbeatPunchMedianDb": "dB",
    "downbeatPunchDbP25": "dB",
    "downbeatPunchDbP75": "dB",
}
RESOLUTION = {
    "crestFactorDb": 0.01,
    "peakDbfs": 0.01,
    "rmsDbfs": 0.01,
    "integratedLufs": 0.01,
    "truePeakDbtp": 0.01,
    "shortTermMaxLufs": 0.01,
    "plrLu": 0.01,
    "psrLu": 0.01,
    "nearPeakRatio": 0.00001,
    "downbeatPunchMedianDb": 0.01,
    "downbeatPunchDbP25": 0.01,
    "downbeatPunchDbP75": 0.01,
}
METHOD = (
    "crest factor = sample peak over RMS; PLR = BS.1770-4 true-peak estimate minus integrated loudness, PSR = the same "
    "peak minus the highest short-term (3 s) loudness (ITU-R BS.1770-4, EBU Tech 3342); near-peak ratio = share of "
    "samples within nearPeakDb of the peak; downbeat punch = peak over the first "
    f"{PUNCH_POST_SECONDS * 1000:g} ms of each downbeat over the RMS {PUNCH_PRE_SECONDS[0] * 1000:g}-"
    f"{PUNCH_PRE_SECONDS[1] * 1000:g} ms before it"
)


def _peak(channels: list[Signal]) -> float:
    return max(float(np.max(np.abs(ch))) for ch in channels)


def _power(channels: list[Signal]) -> float:
    return float(np.mean([np.mean(ch * ch) for ch in channels]))


def near_peak_ratio(channels: list[Signal], peak: float, within_db: float) -> float:
    """Share of the samples (of every channel) at or above peak less within_db."""
    level = peak * 10 ** (-within_db / 20)
    return sum(int(np.count_nonzero(np.abs(ch) >= level)) for ch in channels) / sum(len(ch) for ch in channels)


def downbeat_punch(clip: Clip, channels: list[Signal], beats_per_bar: float) -> dict[str, Any]:
    """Peak after each downbeat over the RMS just before it, in dB: median and quartiles over the downbeats whose
    surroundings lie in the file and whose lead-in is not silent."""
    rate = clip.rate
    post = round(PUNCH_POST_SECONDS * rate)
    far, near = (round(s * rate) for s in PUNCH_PRE_SECONDS)
    values = []
    for s in grid_samples(clip, beats_per_bar):
        if s - far < 0 or s + post > clip.end:
            continue
        pre_power = _power([ch[s - far : s - near] for ch in channels])
        if pre_power >= SILENT_POWER:
            values.append(
                20 * math.log10(max(_peak([ch[s : s + post] for ch in channels]), SILENT_POWER) / math.sqrt(pre_power))
            )
    out: dict[str, Any] = {"downbeats": len(values), "beatsPerBar": beats_per_bar}
    if values:
        p25, p75 = np.percentile(values, [25, 75])
        out.update(
            downbeatPunchMedianDb=round(float(np.median(values)), 2),
            downbeatPunchDbP25=round(float(p25), 2),
            downbeatPunchDbP75=round(float(p75), 2),
        )
    return out


def _loudness(channels: list[Signal], rate: int) -> tuple[dict[str, Any], str | None]:
    """The BS.1770 figures of the channels and why any are missing: a span must hold one 400 ms block and at most
    loudness.MAX_SECONDS, and the short-term maximum needs 3 s."""
    seconds = len(channels[0]) / rate
    if seconds < MIN_LOUDNESS_SECONDS:
        return {}, f"loudness needs at least {MIN_LOUDNESS_SECONDS:g} s (one block); this span has {seconds:.3f} s"
    if seconds > loudness.MAX_SECONDS:
        return {}, f"loudness is limited to {loudness.MAX_SECONDS} s per span; this span has {seconds:.0f} s"
    measured = loudness.analyze(channels, rate)
    short_needs = loudness.SHORT_TERM_SUB * loudness.SUB_BLOCK_SECONDS
    if measured.get("silenceNote"):
        return measured, measured["silenceNote"]
    return measured, None if measured[
        "shortTermMaxLufs"
    ] is not None else f"shortTermMaxLufs and psrLu need at least {short_needs:g} s"


def dynamics_metric(clip: Clip, args: Mapping[str, Any]) -> dict[str, Any]:
    """Crest factor, PLR, PSR and near-peak ratio of every channel (or of the one `channel` names), and with bpm the
    downbeat punch."""
    rate = clip.rate
    named = "channel" in args
    channels = [clip.body] if named else clip.channels
    measured, note = _loudness(channels, rate)
    peak, power = _peak(channels), _power(channels)
    tp, integrated, short = (measured.get(k) for k in ("truePeakDbtp", "integratedLufs", "shortTermMaxLufs"))
    out: dict[str, Any] = {
        "crestFactorDb": loudness.db(peak / math.sqrt(power)) if power >= SILENT_POWER else None,
        "peakDbfs": loudness.db(peak),
        "rmsDbfs": loudness.db(math.sqrt(power)) if power >= SILENT_POWER else None,
        "integratedLufs": integrated,
        "shortTermMaxLufs": short,
        "truePeakDbtp": tp,
        "plrLu": None if tp is None or integrated is None else round(tp - integrated, 2),
        "psrLu": None if tp is None or short is None else round(tp - short, 2),
        "nearPeakDb": float(args.get("nearPeakDb", DEFAULT_NEAR_PEAK_DB)),
        "nearPeakRatio": None,
    }
    if note:
        out["loudnessNote"] = note
    if peak > 0:
        out["nearPeakRatio"] = round(near_peak_ratio(channels, peak, out["nearPeakDb"]), 5)
    if clip.tempo is not None:
        full = [clip.signal] if named else clip.source.channels
        out.update(downbeat_punch(clip, full, float(args.get("beatsPerBar", DEFAULT_BEATS_PER_BAR))))
    return out


METRIC = Metric("audio.dynamics", ("audio",), METHOD, dynamics_metric, UNITS, requires="audio", resolution=RESOLUTION)

"""audio.hits: what each note-aligned hit of a stem sounds like, so drum categories can be judged without project writes.

Each hit (a note time from project data, in beats through the tempo map or in seconds) is refined to the onset the
audio shows within +-refineMs, given a window that ends at the next present hit on the stem, at the decay to
-decayDb or at maxWindowMs, and measured: level, 1/3-octave spectrum, band shares, centroid, flatness, attack, decay
and the energy before the onset. A hit is clean when nothing cut its window short and the residue before it is at
least cleanMarginDb below its peak; a pad's (key's) features are the median of its clean hits. A pad with no clean hit
falls back to the spectrum of the hit minus the spectrum just before it, at low confidence, with levels withheld.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np
from numpy.typing import NDArray
from scipy.signal import get_window, welch
from scipy.stats import gmean

from bitwig_agent.analysis.metrics import Metric
from bitwig_agent.audio import bandsplit, thirdoctave
from bitwig_agent.audio.source import Signal, rms
from bitwig_agent.audio.spans import Clip

DEFAULT_REFINE_MS = 20.0  # groove and humanize move a note this far from its grid time (Bitwig's own range for them)
DEFAULT_MAX_WINDOW_MS = 500.0  # a cap, not a style: a hit never owns more than this
DEFAULT_DECAY_DB = 30.0  # the tail below this holds under 0.1 % of the hit's power
DEFAULT_CLEAN_MARGIN_DB = 20.0  # a residue peak at 10 % of the hit's moves its level by under 0.9 dB
DEFAULT_MAX_HITS = 100  # hit rows per result (about 60 KB)
DEFAULT_PRESENCE_DB = 6.0  # a hit sounds when its first 30 ms peak at twice the amplitude of what came before
FRAME_MS = 2.0  # envelope frame; hop is 1 ms
HOP_MS = 1.0
ONSET_FRACTION = 0.1  # the onset sample is the first to reach this share of the peak of the frame found
PRE_MS = 15.0  # residue is the peak this long before the refined onset
PRESENCE_MS = 30.0
MIN_WINDOW_MS = 5.0  # shorter windows carry no spectrum
MIN_FFT = 2048
DIFFERENCE_SEGMENT = 512  # Welch segment of the hit-minus-pre-hit spectra (10.7 ms at 48 kHz)
FLOOR_DB = -120.0
SILENT_AMPLITUDE = 1e-4  # about -80 dBFS: no hit is present below this
THIRD_OCTAVE_LOW_HZ = 25.0
MEDIAN_FEATURES = ("peakDb", "rmsDb", "centroidHz", "flatness", "attackMs", "decayMs")

UNITS = {
    "t": "s",
    "offsetMs": "ms",
    "windowMs": "ms",
    "peakDb": "dBFS",
    "rmsDb": "dBFS",
    "preDb": "dBFS",
    "residueDb": "dB re peak",
    "centroidHz": "Hz",
    "flatness": "geometric/arithmetic mean of the power spectrum",
    "attackMs": "ms",
    "decayMs": "ms",
    "thirdOctaveDb": "dB re the summed band power",
    "thirdOctaveCentersHz": "Hz",
    "bandShares": "fraction of window power",
}
RESOLUTION = {
    "offsetMs": 0.01,
    "windowMs": 0.1,
    "peakDb": 0.01,
    "rmsDb": 0.01,
    "preDb": 0.01,
    "residueDb": 0.1,
    "centroidHz": 0.01,
    "flatness": 0.01,
    "attackMs": 0.01,
    "decayMs": 0.01,
    "thirdOctaveDb": 0.1,
    "bandShares": 0.0001,
}
"""The coarsest rounding a field has in a hit row or in a pad's medians."""
METHOD = (
    "note times refined to the audio's onset (largest 1 ms log-envelope rise within refineMs, then the first sample at "
    f"{ONSET_FRACTION:.0%} of the frame peak); window to the next present hit, the decay to -decayDb of a "
    f"{FRAME_MS:g} ms RMS envelope or maxWindowMs; Hann-windowed FFT power for 1/3-octave bands (IEC 61260 base-2 "
    "centers), band shares, centroid and flatness (Wiener entropy); clean = window not cut by another hit and "
    "residue (peak in the 15 ms before the onset) at least cleanMarginDb below the peak; pad features are medians of clean hits, else the "
    "hit-minus-pre-hit power spectrum at low confidence"
)


@dataclass(frozen=True)
class Params:
    refine: int
    max_window: int
    decay_db: float
    clean_margin_db: float
    presence_db: float
    rate: int


@dataclass(frozen=True)
class Stem:
    """The signal, its 1 ms envelope and the spectral grids every hit is measured against."""

    x: Signal
    env: Signal
    rise: Signal  # per frame, the rise of the log envelope over the frame before (from silence at the start)
    hop: int
    centers: Sequence[float]
    bands: Sequence[Any]
    p: Params


@dataclass
class Hit:
    index: int
    key: int | None
    nominal: int  # sample of the note time
    reason: str | None = None  # why the hit lies outside the file and was not measured
    group: int = 1  # hits with the same onset: their audio cannot be told apart
    onset: int = 0  # sample the audio shows
    present: bool = False
    end: int = 0
    ended_by: str = "max"
    peak: float = 0.0
    peak_at: int = 0
    pre: float = 0.0


def _ms(ms: float, rate: int) -> int:
    return round(ms * rate / 1000)


def _db(amplitude: float) -> float:
    return max(round(20 * math.log10(amplitude), 2), FLOOR_DB) if amplitude > 0 else FLOOR_DB


def _envelope(x: Signal, rate: int) -> tuple[Signal, Signal, int]:
    """RMS of frames of FRAME_MS every HOP_MS (frame k covers samples [k*hop, k*hop + frame)), the rise of its log
    over the frame before, and the hop."""
    frame, hop = _ms(FRAME_MS, rate), _ms(HOP_MS, rate)
    if len(x) < frame:
        return np.zeros(0), np.zeros(0), hop
    csum = np.concatenate([[0.0], np.cumsum(x * x)])
    starts = np.arange(0, len(x) - frame + 1, hop)
    env = np.sqrt(np.maximum(csum[starts + frame] - csum[starts], 0) / frame)
    log = 20 * np.log10(np.maximum(env, SILENT_AMPLITUDE))
    return env, np.diff(log, prepend=20 * np.log10(SILENT_AMPLITUDE)), hop


def refine(stem: Stem, nominal: int) -> int:
    """The onset sample the audio shows within p.refine of nominal (never outside that range or the file): the frame
    with the largest rise of the log envelope, then the first sample in it at ONSET_FRACTION of its peak."""
    x, hop, p = stem.x, stem.hop, stem.p
    lo, hi = max(0, nominal - p.refine), min(len(x) - 1, nominal + p.refine)
    k0, k1 = lo // hop, min(len(stem.rise), hi // hop + 1)
    if p.refine == 0 or k1 <= k0:
        return nominal
    start = (k0 + int(np.argmax(stem.rise[k0:k1]))) * hop
    seg = np.abs(x[start : start + _ms(FRAME_MS + HOP_MS, p.rate)])
    if not len(seg) or seg.max() <= 0:
        return nominal
    return min(max(start + int(np.argmax(seg >= ONSET_FRACTION * seg.max())), lo), hi)


def _measure_presence(x: Signal, hit: Hit, p: Params) -> None:
    """Set pre (the peak before the onset) and present: the peak of the first PRESENCE_MS rises presence_db over it."""
    before = x[max(0, hit.onset - _ms(PRE_MS, p.rate)) : hit.onset]
    hit.pre = float(np.max(np.abs(before))) if len(before) else 0.0
    first = np.abs(x[hit.onset : hit.onset + _ms(PRESENCE_MS, p.rate)])
    rise = float(first.max()) if len(first) else 0.0
    hit.present = rise >= SILENT_AMPLITUDE and (hit.pre == 0 or _db(rise) - _db(hit.pre) >= p.presence_db)


def _close_window(stem: Stem, hit: Hit, next_onset: int | None) -> None:
    """The window end and the peak: the next present hit, the decay below -decay_db of the envelope peak, or the cap."""
    x, env, hop, p = stem.x, stem.env, stem.hop, stem.p
    stop, ended = (len(x), "file") if hit.onset + p.max_window >= len(x) else (hit.onset + p.max_window, "max")
    if next_onset is not None and next_onset < stop:
        stop, ended = next_onset, "next"
    k0, k1 = hit.onset // hop, max(hit.onset // hop + 1, min(len(env), stop // hop))
    peak_k = k0 + int(np.argmax(env[k0:k1])) if k1 > k0 and k0 < len(env) else k0
    below: NDArray[np.intp] = (
        np.flatnonzero(env[peak_k:k1] < env[peak_k] * 10 ** (-p.decay_db / 20))
        if peak_k < len(env)
        else np.zeros(0, dtype=np.intp)
    )
    if len(below):
        stop, ended = min(stop, (peak_k + int(below[0])) * hop + hop), "decay"
    hit.end, hit.ended_by, hit.peak_at = stop, ended, max(hit.onset, peak_k * hop)
    hit.peak = float(np.max(np.abs(x[hit.onset : stop]))) if stop > hit.onset else 0.0


def _third_octave(rate: int) -> list[float]:
    """Band centres from THIRD_OCTAVE_LOW_HZ up to the last whole band under the band-split limit of Nyquist."""
    return thirdoctave.centers(THIRD_OCTAVE_LOW_HZ, rate / 2 * bandsplit.TOP_FRACTION / thirdoctave.EDGE_RATIO)


def _power(seg: Signal, size: int) -> NDArray[np.float64]:
    spectrum = np.fft.rfft(seg * get_window("hann", len(seg)), n=size)
    return np.abs(spectrum) ** 2


def _spectral(power: NDArray[np.float64], rate: int, centers: Sequence[float], bands: Sequence[Any]) -> dict[str, Any]:
    freqs = np.fft.rfftfreq((len(power) - 1) * 2, 1 / rate)
    total = float(power.sum())
    if total < thirdoctave.SILENT_POWER:
        return {}
    third = thirdoctave.levels_db(thirdoctave.band_power(freqs, power, list(centers)))
    audible = freqs >= THIRD_OCTAVE_LOW_HZ / thirdoctave.EDGE_RATIO
    positive = power[audible] + 1e-30
    return {
        "centroidHz": round(float((freqs * power).sum() / total), 1),
        "flatness": round(float(gmean(positive) / positive.mean()), 5),
        "thirdOctaveDb": [max(round(float(v), 1), FLOOR_DB) for v in third] if third is not None else [],
        "bandShares": {b.name: round(float(power[(freqs >= b.lo) & (freqs < b.hi)].sum() / total), 4) for b in bands},
    }


def _fft_size(n: int) -> int:
    return max(MIN_FFT, 1 << (n - 1).bit_length())


def _hit_features(stem: Stem, hit: Hit) -> dict[str, Any]:
    """Level, timing and the spectral features of the hit's window."""
    x, p = stem.x, stem.p
    seg = x[hit.onset : hit.end]
    peak = hit.peak
    decayed = hit.ended_by == "decay"
    out: dict[str, Any] = {
        "peakDb": _db(peak),
        "rmsDb": _db(rms(seg)),
        "attackMs": round((hit.peak_at - hit.onset) / p.rate * 1000, 1),
        "decayMs": round((hit.end - hit.peak_at) / p.rate * 1000, 1) if decayed else None,
        **_spectral(_power(seg, _fft_size(len(seg))), p.rate, stem.centers, stem.bands),
    }
    return out


def _difference(stem: Stem, hit: Hit) -> dict[str, Any]:
    """The spectral features of the hit's power spectral density (Welch) minus that of the same length before it."""
    x, p = stem.x, stem.p
    n = hit.end - hit.onset
    before = x[max(0, hit.onset - n) : hit.onset]
    segment = min(DIFFERENCE_SEGMENT, n)
    if len(before) >= _ms(MIN_WINDOW_MS, p.rate):
        segment = min(segment, len(before))
    window = welch(x[hit.onset : hit.end], p.rate, nperseg=segment, nfft=MIN_FFT)[1]
    pre = welch(before, p.rate, nperseg=segment, nfft=MIN_FFT)[1] if len(before) >= segment else 0.0
    return _spectral(np.maximum(window - pre, 0.0), p.rate, stem.centers, stem.bands)


def _median_row(rows: list[dict[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for name in MEDIAN_FEATURES:
        values = [r[name] for r in rows if r.get(name) is not None]
        if values:
            out[name] = round(float(np.median(values)), 2)
    third_rows = [r["thirdOctaveDb"] for r in rows if r.get("thirdOctaveDb")]
    if third_rows:
        width = len(third_rows[0])
        aligned = [row for row in third_rows if len(row) == width]
        out["thirdOctaveDb"] = [round(float(v), 1) for v in np.median(aligned, axis=0)]
    band_rows = [r["bandShares"] for r in rows if r.get("bandShares")]
    if band_rows:
        out["bandShares"] = {
            name: round(float(np.median([r[name] for r in band_rows if name in r])), 4) for name in band_rows[0]
        }
    return out


def _pad(key: int | None, rows: list[dict[str, Any]], diffs: list[dict[str, Any]]) -> dict[str, Any]:
    clean = [r for r in rows if r["clean"]]
    out: dict[str, Any] = {
        "key": key,
        "hits": len(rows),
        "detected": sum(1 for r in rows if r["detected"]),
        "clean": len(clean),
        **({"coincident": n} if (n := sum(1 for r in rows if "coincident" in r)) else {}),
    }
    if clean:
        return {**out, "method": "clean", "confidence": "high", "features": _median_row(clean)}
    if diffs:
        return {
            **out,
            "method": "difference",
            "confidence": "low",
            "levelsWithheld": True,
            "features": _median_row(diffs),
        }
    return {**out, "method": None}


def _close_windows(stem: Stem, sounding: Sequence[Hit]) -> None:
    """Group the sounding hits by onset (within one envelope hop) and close each window at the next distinct onset."""
    groups: list[list[Hit]] = []
    for hit in sounding:
        if groups and hit.onset - groups[-1][0].onset <= stem.hop:
            groups[-1].append(hit)
        else:
            groups.append([hit])
    for i, group in enumerate(groups):
        for hit in group:
            hit.group = len(group)
            _close_window(stem, hit, groups[i + 1][0].onset if i + 1 < len(groups) else None)


def _in_clip(hit: Hit, clip: Clip) -> bool:
    """A hit belongs to the clip it starts in; one before the file belongs to a clip at the file start, one after it
    to a clip at the file end."""
    if clip.start <= hit.nominal < clip.end:
        return True
    return (hit.nominal < 0 and clip.start == 0) or (hit.nominal >= len(clip.signal) and clip.end == len(clip.signal))


def _hit_times(hits: Sequence[Mapping[str, Any]], clip: Clip) -> list[float]:
    """Each hit's time in seconds from the file start: seconds as given, beats through the tempo map."""
    out = []
    for h in hits:
        if "seconds" in h:
            out.append(float(h["seconds"]))
        else:
            assert clip.tempo is not None  # the schema requires bpm or tempoChanges for a hit in beats
            out.append(clip.tempo.seconds(float(h["beat"])))
    return out


def hits_metric(clip: Clip, args: Mapping[str, Any]) -> dict[str, Any]:
    """Measure every hit of args["hits"] that starts inside the section, on the whole file (windows may run past the
    section end, and the next hit is looked up across all of them)."""
    rate, x = clip.rate, clip.signal
    p = Params(
        _ms(float(args.get("refineMs", DEFAULT_REFINE_MS)), rate),
        _ms(float(args.get("maxWindowMs", DEFAULT_MAX_WINDOW_MS)), rate),
        float(args.get("decayDb", DEFAULT_DECAY_DB)),
        float(args.get("cleanMarginDb", DEFAULT_CLEAN_MARGIN_DB)),
        float(args.get("presenceDb", DEFAULT_PRESENCE_DB)),
        rate,
    )
    given = args["hits"]
    times = _hit_times(given, clip)
    order = sorted(range(len(given)), key=lambda i: times[i])
    env, rise, hop = _envelope(x, rate)
    stem = Stem(x, env, rise, hop, _third_octave(rate), bandsplit.fit(args.get("bands"), rate)[0], p)
    hits = [Hit(i, given[i].get("key"), round(times[i] * rate)) for i in order]
    for hit in hits:
        if not 0 <= hit.nominal < len(x):
            hit.reason = "before the file start" if hit.nominal < 0 else "after the file end"
            continue
        hit.onset = refine(stem, hit.nominal)
        _measure_presence(x, hit, p)
    _close_windows(stem, sorted((h for h in hits if h.present), key=lambda h: (h.onset, h.index)))
    rows: dict[int | None, list[dict[str, Any]]] = {}
    diffs: dict[int | None, list[dict[str, Any]]] = {}
    out_rows = []
    for hit in sorted(hits, key=lambda h: h.index):
        if not _in_clip(hit, clip):
            continue
        row = _row(stem, hit, given[hit.index])
        out_rows.append(row)
        rows.setdefault(hit.key, []).append(row)
        if row["detected"] and not row["clean"] and row.get("measured") and (diff := _difference(stem, hit)):
            diffs.setdefault(hit.key, []).append(diff)
    first = int(args.get("hitOffset", 0))
    last = first + int(args.get("maxHits", DEFAULT_MAX_HITS))
    return {
        "hitCount": len(out_rows),
        "detectedCount": sum(1 for r in out_rows if r["detected"]),
        "cleanCount": sum(1 for r in out_rows if r["clean"]),
        "params": {
            "refineMs": args.get("refineMs", DEFAULT_REFINE_MS),
            "maxWindowMs": args.get("maxWindowMs", DEFAULT_MAX_WINDOW_MS),
            "decayDb": p.decay_db,
            "cleanMarginDb": p.clean_margin_db,
            "presenceDb": p.presence_db,
        },
        "thirdOctaveCentersHz": [round(c, 1) for c in stem.centers],
        "pads": [_pad(key, rows[key], diffs.get(key, [])) for key in rows],
        "hitOffset": first,
        **({"nextHitOffset": last, "truncated": len(out_rows) - last} if last < len(out_rows) else {}),
        "hits": out_rows[first:last],
    }


def _row(stem: Stem, hit: Hit, given: Mapping[str, Any]) -> dict[str, Any]:
    """One output row: where the hit was, whether it sounds, whether it is clean and (when it sounds) its features."""
    p = stem.p
    if hit.reason:
        return {
            "t": round(hit.nominal / p.rate, 4),
            **({"key": hit.key} if hit.key is not None else {}),
            "detected": False,
            "clean": False,
            "reason": hit.reason,
        }
    row: dict[str, Any] = {
        "t": round(hit.nominal / p.rate, 4),
        **({"key": hit.key} if hit.key is not None else {}),
        "offsetMs": round((hit.onset - hit.nominal) / p.rate * 1000, 2),
        "detected": hit.present,
        "clean": False,
    }
    if "velocity" in given:
        row["velocity"] = given["velocity"]
    if not hit.present:
        return row
    window_ms = (hit.end - hit.onset) / p.rate * 1000
    row.update(windowMs=round(window_ms, 1), endedBy=hit.ended_by, preDb=_db(hit.pre))
    if hit.group > 1:  # the composite of several notes belongs to none of them
        return {**row, "coincident": hit.group}
    if window_ms < MIN_WINDOW_MS or hit.peak <= 0:
        return row
    residue = _db(hit.pre) - _db(hit.peak)
    row.update(measured=True, residueDb=round(residue, 1))
    row["clean"] = hit.ended_by != "next" and residue <= -p.clean_margin_db
    row.update(_hit_features(stem, hit))
    return row


METRIC = Metric(
    "audio.hits",
    ("audio",),
    METHOD,
    hits_metric,
    UNITS,
    shared=("params", "thirdOctaveCentersHz"),
    requires="audio",
    resolution=RESOLUTION,
)

"""audio.analyze metrics (level, onsets, monophonic pitch, 10 ms probe, loudness, spectral bands) and the call.

Each mode is a Metric of the shared core (bitwig_agent.analysis) registered as audio.<mode>; its compute takes a
Clip (audio.spans) of the signal audio.source derived. analyze() only loads, cuts and wraps the result in the
core's envelope. numpy, scipy and soundfile are the optional [audio] extra; the caller imports this module only on
first use.
"""

from __future__ import annotations

import math
import struct
import zlib
from collections.abc import Mapping
from functools import cache
from itertools import pairwise
from statistics import fmean, median
from typing import Any

import numpy as np
import soundfile as sf
from numpy.lib.stride_tricks import sliding_window_view
from numpy.typing import ArrayLike, NDArray
from scipy.ndimage import median_filter
from scipy.signal import find_peaks, firwin, get_window, kaiserord, resample_poly

from bitwig_agent.analysis import pitch
from bitwig_agent.analysis.metrics import REGISTRY, Metric, evaluate
from bitwig_agent.analysis.pitch import MODES
from bitwig_agent.analysis.pitch import SHARP_NAMES as NAMES
from bitwig_agent.analysis.sections import (
    Bar,
    Bound,
    Section,
    bars,
    sections_from_args,
    tempo_from_args,
)
from bitwig_agent.audio import bandsplit, dynamics, hits, key_fit, loudness, pump, spectrum, stereo
from bitwig_agent.audio.source import Signal, Source, WavError, load, open_soundfile
from bitwig_agent.audio.source import rms as _rms
from bitwig_agent.audio.spans import Clip, cut, span_fields

FFT_SIZE = 4096
HOP_SECONDS = 0.005
SILENT_PEAK = 0.01  # below this the whole file is reported silent (about -40 dBFS)
CLIP_LEVEL = 0.999
MAX_ONSETS = 256
MAX_PROBE = 2000
MAX_WINDOWS = 600


QUIET_RMS = 0.001
LEAP_SEMITONES = 5
STEP_SEMITONES = 2
SEMITONE_CENTS = 100


def _peak(x: Signal) -> float:
    return float(np.max(np.abs(x))) if len(x) else 0.0


def _envelope(x: Signal, hop: int, *, include_tail: bool = False) -> Signal:
    """Peak of |x| over each hop, optionally including a trailing partial hop."""
    count, rem = divmod(len(x), hop)
    full = np.abs(x[: count * hop]).reshape(count, hop).max(axis=1) if count else np.empty(0, dtype=np.float64)
    if include_tail and rem:
        return np.concatenate((full, [_peak(x[count * hop :])]))
    return full


def window_bounds(frames: int, rate: int, seconds: float) -> list[tuple[int, int]]:
    """[begin, end) of consecutive windows of seconds, each starting at the nearest sample to its exact multiple so
    a long file does not drift off a beat grid; the last one may be shorter."""
    step = max(1.0, seconds * rate)
    bounds = ((round(i * step), min(frames, round((i + 1) * step))) for i in range(math.ceil(frames / step)))
    return [(begin, end) for begin, end in bounds if begin < end]


def level(x: Signal, rate: int, window_seconds: float) -> dict[str, Any]:
    """Peak and RMS over x and per window_seconds."""
    peak = _peak(x)
    rms = _rms(x)
    rows: list[dict[str, Any]] = []
    quiet = 0
    for i, end in window_bounds(len(x), rate, window_seconds):
        seg = x[i:end]
        r = _rms(seg)
        if r < QUIET_RMS:
            quiet += 1
        rows.append(
            {"t": round(i / rate, 3), "peak": round(_peak(seg), 4), "rms": round(r, 4), "rmsDb": loudness.db(r)}
        )
    return {
        "peak": round(peak, 4),
        "peakDb": loudness.db(peak),
        "rms": round(rms, 4),
        "rmsDb": loudness.db(rms),
        "clipping": peak >= CLIP_LEVEL,
        "windowSeconds": round(window_seconds, 3),
        "silenceRatio": round(quiet / len(rows), 3) if rows else 1.0,
        "windows": rows,
    }


def _skip_sample(skip: float, rate: int) -> int:
    if skip <= 0:
        return 0
    sample = int(skip * rate)
    if sample / rate < skip - 1e-12:
        sample += 1
    return sample


def _onset_time(sample: int, rate: int, skip: float) -> float:
    t = round(sample / rate, 4)
    if t < skip:
        t = round(math.ceil(skip * 10000 - 1e-9) / 10000, 4)
    return t


def onsets(x: Signal, rate: int, threshold: float, skip: float) -> tuple[list[float], dict[str, Any]]:
    """Rising crossings of threshold*max of a 5 ms peak envelope; times are seconds from file start."""
    hop = max(1, int(HOP_SECONDS * rate))
    first_sample = _skip_sample(skip, rate)
    body = x[first_sample:]
    env = _envelope(body, hop, include_tail=True)
    top = float(np.max(env)) if len(env) else 0.0
    if top < SILENT_PEAK:
        return [], {"silent": True, "peak": round(top, 4)}
    limit = threshold * top
    if first_sample == 0:
        rising = np.flatnonzero((env[1:] > limit) & (env[:-1] <= limit)) + 1
    else:
        prev_peak = _peak(x[max(0, first_sample - hop) : first_sample])
        prev = np.concatenate(([prev_peak], env[:-1]))
        rising = np.flatnonzero((env > limit) & (prev <= limit))
    times = [_onset_time(first_sample + int(i) * hop, rate, skip) for i in rising]
    return times, {"silent": False, "peak": round(top, 4)}


def _spectra(x: Signal, starts: Any, size: int) -> NDArray[np.complex128]:
    """rfft of the periodic-Hann-windowed frames x[s : s + size] for every start."""
    frames = sliding_window_view(x, size)[np.asarray(starts, dtype=np.intp)]
    return np.fft.rfft(frames * get_window("hann", size), axis=-1)


def _parabolic(a: float, b: float, c: float) -> float:
    """Offset (-0.5..0.5 bins) of the vertex of the parabola through three equally spaced points."""
    if b < a or b < c:
        return 0.0
    denom = a - 2 * b + c
    return max(-0.5, min(0.5, 0.5 * (a - c) / denom)) if denom < 0 else 0.0


def pitch_at(x: Signal, rate: int, start: int) -> float | None:
    """Dominant spectral peak 10 ms after an onset, as fractional MIDI (parabolic interpolation); None if too short."""
    begin = start + int(0.01 * rate)
    if len(x) - begin < FFT_SIZE:
        return None
    mags = np.abs(_spectra(x, [begin], FFT_SIZE)[0, : FFT_SIZE // 2])
    low = max(2, int(30 * FFT_SIZE / rate))
    k = low + int(np.argmax(mags[low:-1]))
    if mags[k] <= 0:
        return None
    a, b, c = np.log(np.maximum(mags[k - 1 : k + 2], 1e-12))
    hz = (k + _parabolic(a, b, c)) * rate / FFT_SIZE
    if hz <= 0:
        return None
    return 69 + 12 * math.log2(hz / 440)


FLUX_SIZE = 512  # at FLUX_RATE: 21 ms frames
FLUX_HOP = 240  # 10 ms
FLUX_RATE = 24000
FLUX_MAX_HZ = 8000
MIN_SEPARATION = 0.04  # seconds between onsets


def _decimate(x: Signal, rate: int) -> tuple[Signal, int]:
    """Anti-aliased (polyphase FIR) decimation to about FLUX_RATE; onsets need no high band."""
    factor = max(1, round(rate / FLUX_RATE))
    if factor == 1:
        return x, rate
    return resample_poly(x, 1, factor), rate // factor


def spectral_flux(x: Signal, rate: int) -> tuple[Signal, float]:
    """Half-wave rectified log-magnitude flux per 10 ms hop, and the hop length in seconds."""
    y, yrate = _decimate(x, rate)
    hop = max(1, round(FLUX_HOP * yrate / FLUX_RATE))
    bins = min(max(2, int(FLUX_MAX_HZ * FLUX_SIZE / yrate)), FLUX_SIZE // 2)
    hop_s = hop * (rate / yrate) / rate
    if len(y) < FLUX_SIZE:
        return np.zeros(0), hop_s
    mags = np.log1p(200 * np.abs(_spectra(y, range(0, len(y) - FLUX_SIZE + 1, hop), FLUX_SIZE)[:, 1:bins]) / FLUX_SIZE)
    rise = np.maximum(np.diff(mags, axis=0), 0.0).sum(axis=1)
    return np.concatenate(([0.0], rise)), hop_s


def flux_onsets(x: Signal, rate: int, threshold: float, skip: float) -> tuple[list[float], dict[str, Any]]:
    """Peaks of the spectral flux: a new note over a long decaying tail still adds new energy per bin, which an
    amplitude envelope cannot see. A peak is the largest value within 30 ms that beats its 1 s neighbourhood median by
    threshold*max(flux) and sits MIN_SEPARATION after the previous one; its time is refined to the steepest envelope rise."""
    top_peak = _peak(x[_skip_sample(skip, rate) :])
    info = {"silent": top_peak < SILENT_PEAK, "peak": round(top_peak, 4), "method": "flux"}
    if info["silent"]:
        return [], info
    flux, hop_s = spectral_flux(x, rate)
    first = max(1, int(skip / hop_s))
    top = float(np.max(flux[first:])) if len(flux) > first else 0.0
    found: list[float] = []
    if top <= 0:
        return found, info
    span = max(2, round(0.5 / hop_s))
    near = max(1, round(0.03 / hop_s))
    floor = median_filter(flux, size=2 * span + 1, mode="nearest") + threshold * top
    peaks, _ = find_peaks(flux, height=floor, distance=near + 1)
    env_hop = max(1, int(HOP_SECONDS * rate))
    for i in peaks[peaks >= first]:
        lo = int(max(0.0, i * hop_s - 0.01) * rate)
        env = _envelope(x[lo : lo + int((FLUX_SIZE / FLUX_RATE + 0.02) * rate)], env_hop)
        rise = int(np.argmax(np.diff(env))) + 1 if len(env) > 1 else 0
        sample = lo + rise * env_hop
        t = sample / rate
        if t < skip or (found and t - found[-1] < MIN_SEPARATION):
            continue
        found.append(_onset_time(sample, rate, skip))
    return found, info


def find_onsets(x: Signal, rate: int, threshold: float, skip: float, method: str) -> tuple[list[float], dict[str, Any]]:
    if method == "envelope":
        times, info = onsets(x, rate, threshold, skip)
        return times, {**info, "method": "envelope"}
    return flux_onsets(x, rate, threshold, skip)


def _melody_summary(notes: list[tuple[float, float]], rounded: list[int]) -> dict[str, Any]:
    ivs = [b - a for a, b in pairwise(rounded)]
    leaps = [i for i, v in enumerate(ivs) if abs(v) >= LEAP_SEMITONES]
    recovered = [i for i in leaps if i + 1 < len(ivs) and ivs[i + 1] * ivs[i] < 0 and abs(ivs[i + 1]) <= STEP_SEMITONES]
    pcs = sorted({m % 12 for m in rounded})
    summary: dict[str, Any] = {
        "pitchClasses": pcs,
        "pitchClassNames": [NAMES[p] for p in pcs],
        "range": {"min": min(rounded), "max": max(rounded), "semitones": max(rounded) - min(rounded)},
        "tuneError": round(sum(abs(m - r) for (_, m), r in zip(notes, rounded, strict=False)) / len(notes), 3),
    }
    if ivs:
        summary.update(
            intervals=ivs[:MAX_ONSETS],
            stepwiseRatio=round(sum(abs(v) <= STEP_SEMITONES for v in ivs) / len(ivs), 3),
            repeatRatio=round(sum(v == 0 for v in ivs) / len(ivs), 3),
            leaps=len(leaps),
            leapRecoveryRatio=round(len(recovered) / len(leaps), 3) if leaps else 1.0,
        )
    return summary


def _wrap_half(value: float, period: float) -> float:
    wrapped = (value + period / 2) % period - period / 2
    return period / 2 if wrapped <= -period / 2 else wrapped


def _step_grid(notes: list[tuple[float, float]], bpm: float) -> dict[str, Any]:
    step = 60.0 / bpm / 4
    angles = [2 * math.pi * (t % step) / step for t, _ in notes]
    center = math.atan2(sum(math.sin(a) for a in angles), sum(math.cos(a) for a in angles)) * step / (2 * math.pi)
    offset = _wrap_half(center + median(_wrap_half(t - center, step) for t, _ in notes), step)
    steps = [round((t - offset) / step) for t, _ in notes]
    return {
        "stepSeconds": round(step, 5),
        "offsetSeconds": round(offset, 4) + 0.0,
        "positions16": [s % 16 for s in steps][:MAX_ONSETS],
        "onBeatRatio": round(sum(s % 4 == 0 for s in steps) / len(steps), 3),
    }


def mono_pitch(x: Signal, rate: int, found: tuple[list[float], dict[str, Any]], bpm: float | None) -> dict[str, Any]:
    times, info = found
    notes = []
    for t in times:
        midi = pitch_at(x, rate, int(t * rate))
        if midi is not None:
            notes.append((t, midi))
    result: dict[str, Any] = {**info, "noteCount": len(notes)}
    if not notes:
        return {**result, "notes": []}
    result["summary"] = _melody_summary(notes, [round(m) for _, m in notes])
    if bpm:
        result["grid"] = _step_grid(notes, bpm)
    result["notes"] = [
        {"t": t, "midi": round(m, 2), "name": f"{NAMES[round(m) % 12]}{round(m) // 12 - 1}"}
        for t, m in notes[:MAX_ONSETS]
    ]
    result["truncated"] = len(notes) > MAX_ONSETS
    return result


def probe(x: Signal, rate: int, skip: float) -> dict[str, Any]:
    """Signed means over 10 ms windows: the file as a scope trace of a logic/CV signal."""
    size = max(1, rate // 100)
    start = int(skip * rate)
    count = (len(x) - start) // size
    means = x[start : start + count * size].reshape(count, size).mean(axis=1)
    return {
        "windowSeconds": 0.01,
        "startSeconds": round(start / rate, 3),
        "count": count,
        "truncated": count > MAX_PROBE,
        "min": round(float(np.min(means)), 4) if count else None,
        "max": round(float(np.max(means)), 4) if count else None,
        "means": [round(float(v), 4) for v in means[:MAX_PROBE]],
    }


BandEdges = tuple[tuple[str, float, float], ...]
BAND_EDGES: BandEdges = (
    ("sub", 0, 60),
    ("low", 60, 250),
    ("mid", 250, 2000),
    ("high", 2000, 8000),
    ("air", 8000, math.inf),
)
FRAMES_PER_WINDOW = 16  # frames sampled evenly across a window (FFT_SIZE samples each), not every sample
CHROMA_LOW, CHROMA_HIGH = 50.0, 1500.0
CHROMA_RATE = 4000  # chroma works on audio decimated to about this rate
CHROMA_PASS_HZ, CHROMA_STOP_HZ = 1600.0, 2000.0  # anti-alias low-pass band edges ahead of that decimation
CHROMA_STOP_DB = 80.0
CHROMA_FLOOR = 1e-6  # in-range power 60 dB below the window's total mean square (all frequencies) is no pitched content
CHROMA_MAX_SAMPLES = 65536  # longest single chroma FFT (about 16 s at CHROMA_RATE); longer windows are split
CHROMA_MIN_SAMPLES = 4000  # a leftover shorter than this (1 s) is dropped


def parse_key(key: str) -> tuple[int, str]:
    """'F:aeolian' / 'C#:dorian' / 'Bb:ionian' -> (tonic pitch class, mode)."""
    try:
        return pitch.parse_key(key)
    except ValueError as exc:
        raise WavError(str(exc)) from exc


def _frame_power(x: Signal, starts: Any) -> Signal:
    """Power of bins 0..N/2 of Hann-windowed FFT_SIZE frames, one row per start."""
    spectrum = _spectra(x, starts, FFT_SIZE)
    return spectrum.real**2 + spectrum.imag**2


@cache
def _chroma_lowpass(rate: int) -> Signal:
    """Kaiser FIR passing CHROMA_PASS_HZ and CHROMA_STOP_DB down from CHROMA_STOP_HZ (below the decimated Nyquist)."""
    numtaps, beta = kaiserord(CHROMA_STOP_DB, (CHROMA_STOP_HZ - CHROMA_PASS_HZ) / (rate / 2))
    taps: Signal = firwin(numtaps | 1, (CHROMA_PASS_HZ + CHROMA_STOP_HZ) / 2, window=("kaiser", beta), fs=rate)
    return taps


@cache
def _pitch_class_map(n: int, rate: float) -> tuple[int, NDArray[np.intp]]:
    lo, hi = max(1, math.ceil(CHROMA_LOW * n / rate)), min(n // 2, int(CHROMA_HIGH * n / rate))
    bins = np.arange(lo, hi + 1)
    return lo, np.rint(69 + 12 * np.log2(bins * rate / n / 440)).astype(np.intp) % 12


def _chroma(x: Signal, rate: int) -> Signal:
    """Pitch-class power of one window: anti-alias and decimate to ~CHROMA_RATE, Hann FFT(s) over the span
    (resolution 1/block seconds, enough to separate semitones at 50 Hz), fold every bin's power in CHROMA_LOW..CHROMA_HIGH.
    All zero when the duration-weighted in-range power is below CHROMA_FLOOR of the span's total mean square."""
    factor = max(1, rate // CHROMA_RATE)
    y = resample_poly(x, 1, factor, window=_chroma_lowpass(rate)) if factor > 1 else x
    total = len(y)
    if total < CHROMA_MIN_SAMPLES:
        return np.zeros(12)
    yrate = rate / factor
    blocks = math.ceil(total / CHROMA_MAX_SAMPLES)
    out = np.zeros(12)
    in_range_energy = 0.0
    for idx in range(blocks):
        begin = idx * total // blocks
        end = (idx + 1) * total // blocks
        seg = y[begin:end]
        n = len(seg)
        size = 1 << (n - 1).bit_length()
        w = get_window("hann", n)
        spectrum = np.fft.rfft((seg - seg.mean()) * w, size)
        lo, classes = _pitch_class_map(size, yrate)
        power = np.abs(spectrum[lo : lo + len(classes)]) ** 2
        norm = 2.0 / (size * float(np.sum(w * w)))
        block_chroma = np.bincount(classes, weights=power, minlength=12) * norm
        out += block_chroma * n
        in_range_energy += float(block_chroma.sum()) * n
    if in_range_energy / total < CHROMA_FLOOR * float(np.mean(x * x)):
        out[:] = 0.0
    return out


def _rel_db(part: float, total: float) -> float | None:
    return round(10 * math.log10(part / total), 1) if part > 0 and total > 0 else None


def _chroma_report(weights: Signal, scale: set[int]) -> dict[str, Any]:
    total = float(weights.sum())
    if total <= 0:
        return {"inKeyShare": None, "topPitchClasses": []}
    top = sorted(range(12), key=lambda p: -weights[p])[:3]
    return {
        "inKeyShare": round(float(sum(weights[p] for p in scale)) / total, 3),
        "topPitchClasses": [
            {"name": NAMES[p], "share": round(float(weights[p]) / total, 3)} for p in top if weights[p] > 0
        ],
    }


PEAK_COUNT = 8
PEAK_MIN_DB = -40.0  # peaks weaker than this relative to the strongest are ignored
FIRST_PEAK_BIN = 2  # bins 0 and 1 hold DC and its leakage


def spectral_peaks(power: ArrayLike, rate: int) -> list[dict[str, Any]]:
    """Strongest local maxima of a power spectrum (bins 0..N/2 of an FFT_SIZE frame), parabolic-interpolated in dB,
    with note name and cents. Resolution is rate/FFT_SIZE (about 12 Hz at 48 kHz): low notes are only approximate."""
    power = np.asarray(power, dtype=np.float64)
    top = float(np.max(power[FIRST_PEAK_BIN:])) if len(power) > FIRST_PEAK_BIN else 0.0
    if top <= 0:
        return []
    db = np.where(power > 0, 10 * np.log10(np.maximum(power, np.finfo(np.float64).tiny) / top), -200.0)
    peaks, _ = find_peaks(db, height=PEAK_MIN_DB)
    found = []
    for k in peaks[peaks >= FIRST_PEAK_BIN]:
        a, b, c = db[k - 1 : k + 2]
        shift = _parabolic(a, b, c)
        found.append((float(b - 0.25 * (a - c) * shift), float((k + shift) * rate / FFT_SIZE)))
    out = []
    for level, freq in sorted(found, reverse=True)[:PEAK_COUNT]:
        midi = 69 + 12 * math.log2(freq / 440)
        nearest = round(midi)
        row = {
            "hz": round(freq, 1),
            "db": round(level, 1),
            "midi": round(midi, 2),
            "note": f"{NAMES[nearest % 12]}{nearest // 12 - 1}",
            "cents": round((midi - nearest) * 100),
        }
        if (
            1200 * math.log2((freq + rate / FFT_SIZE) / freq) > SEMITONE_CENTS
        ):  # one bin is wider than a semitone here: the note name is a guess
            row["approximate"] = True
        out.append(row)
    return out


def _band_bins(band_edges: BandEdges, rate: int) -> tuple[list[tuple[str, int, int]], dict[str, list[float | None]]]:
    nyquist = rate / 2
    seen: set[str] = set()
    edges: list[tuple[str, int, int]] = []
    edges_hz: dict[str, list[float | None]] = {}
    for n, lo, hi in band_edges:
        if n in seen:
            raise WavError(f"duplicate frequency band: {n}")
        seen.add(n)
        if lo < nyquist:
            edges.append(
                (
                    n,
                    math.ceil(lo * FFT_SIZE / rate),
                    min(FFT_SIZE // 2 + 1, math.ceil(hi * FFT_SIZE / rate) if hi != math.inf else FFT_SIZE // 2 + 1),
                )
            )
            edges_hz[n] = [lo, None if hi == math.inf else hi]
    return edges, edges_hz


def bands(  # noqa: PLR0913, PLR0917 - the band edges are one more input of a signature that already took five
    x: Signal, rate: int, window_seconds: float, key: str | None, shift: float, band_edges: BandEdges = BAND_EDGES
) -> dict[str, Any]:
    """window_seconds holds at least FFT_SIZE samples. Per-window band energy relative to the window's total power (dB), spectral centroid and RMS; optional in-key chroma."""
    edges, edges_hz = _band_bins(band_edges, rate)
    scale: set[int] | None = None
    if key:
        tonic, mode = parse_key(key)
        scale = {(tonic + i) % 12 for i in MODES[mode]}
    freqs = np.arange(FFT_SIZE // 2 + 1) * rate / FFT_SIZE
    rows: list[dict[str, Any]] = []
    full_chroma: Signal | None = None
    all_power = np.zeros(FFT_SIZE // 2 + 1)
    for begin, end in window_bounds(len(x), rate, window_seconds):
        if end - begin < FFT_SIZE:
            break
        hop = max(FFT_SIZE, (end - begin - FFT_SIZE) // (FRAMES_PER_WINDOW - 1))
        power = _frame_power(x, range(begin, end - FFT_SIZE + 1, hop)).sum(axis=0)
        all_power += power
        total = float(power[1:].sum())
        row: dict[str, Any] = {"t": round(begin / rate + shift, 3), "rms": round(_rms(x[begin:end]), 4)}
        if total > 0:
            row["bandsDb"] = {n: _rel_db(float(power[max(lo, 1) : hi].sum()), total) for n, lo, hi in edges}
            row["centroidHz"] = round(float(freqs[1:] @ power[1:]) / total)
        else:
            row["bandsDb"], row["centroidHz"] = {n: None for n, _, _ in edges}, None
        if scale is not None:
            chroma = _chroma(x[begin:end], rate)
            if begin == 0 and end == len(x):
                full_chroma = chroma
            row["chroma"] = _chroma_report(chroma, scale)
        rows.append(row)
    out: dict[str, Any] = {
        "windowSeconds": round(window_seconds, 3),
        "windows": rows,
        "bandEdgesHz": edges_hz,
        "peaks": spectral_peaks(all_power, rate),
        "peakResolutionHz": round(rate / FFT_SIZE, 1),
        "note": f"each window samples up to {FRAMES_PER_WINDOW} Hann frames of {FFT_SIZE} samples; bandsDb are relative to the window's total power; "
        "peaks = strongest spectral maxima of the whole analyzed range (dB re the strongest), the way to pitch steady or noisy sources",
    }
    if scale is not None:
        overall_chroma = full_chroma if full_chroma is not None else _chroma(x, rate)
        out["key"] = key
        out["chroma"] = {
            **_chroma_report(overall_chroma, scale),
            "rangeHz": [CHROMA_LOW, CHROMA_HIGH],
            "note": "power of every FFT bin in the range folded to pitch classes (one long Hann FFT per window and over the whole span on audio low-passed and decimated to ~4 kHz); "
            "empty when that power is 60 dB or more below the window's total power (all frequencies); drums, noise and inharmonic partials pollute it, so use it on pitched stems",
        }
    return out


def stereo_correlation(channels: list[Signal]) -> float | None:
    """Pearson correlation of the two channels; None for mono or a silent channel."""
    if len(channels) < 2:  # noqa: PLR2004 - left and right
        return None
    corr = stereo.pearson(channels[0], channels[1])
    return None if corr is None else round(corr, 3)


SPEC_COLUMNS, SPEC_ROWS, SPEC_RANGE_DB, SPEC_LOW_HZ = 800, 256, 80.0, 30.0
_PALETTE = np.array(((0, 0, 0), (40, 0, 90), (160, 20, 120), (240, 110, 30), (255, 230, 120), (255, 255, 255)), float)


def _colors(levels: Signal) -> NDArray[np.uint8]:
    """RGB of each level in 0..1 (clipped), linear between the palette stops."""
    stops = np.linspace(0.0, 1.0, len(_PALETTE))
    clipped = np.clip(levels, 0.0, 1.0)
    rgb = [np.interp(clipped, stops, _PALETTE[:, channel]) for channel in range(3)]
    return np.rint(np.stack(rgb, axis=-1)).astype(np.uint8)


def write_png(path: str, width: int, height: int, rgb_rows: list[bytes]) -> None:
    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))

    raw = b"".join(b"\0" + row for row in rgb_rows)
    png = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw, 6))
        + chunk(b"IEND", b"")
    )
    try:
        with open(path, "wb") as handle:
            handle.write(png)
    except OSError as exc:
        raise WavError(f"Cannot write {path}: {exc.strerror}") from exc


def spectrogram(x: Signal, rate: int, path: str) -> dict[str, Any]:
    """Log-frequency PNG (low frequencies at the bottom, time left to right), SPEC_RANGE_DB below the loudest cell."""
    if len(x) < FFT_SIZE:
        raise WavError("Audio is shorter than one analysis frame; no spectrogram")
    columns = min(SPEC_COLUMNS, (len(x) - FFT_SIZE) // (FFT_SIZE // 4) + 1)
    hop = (len(x) - FFT_SIZE) / (columns - 1) if columns > 1 else 0
    top_hz = min(rate / 2, 16000.0)
    ratio = (top_hz / SPEC_LOW_HZ) ** (1 / SPEC_ROWS)
    mags = np.sqrt(_frame_power(x, [int(c * hop) for c in range(columns)]))
    cells = np.empty((SPEC_ROWS, columns))
    for r in range(SPEC_ROWS):
        lo, hi = SPEC_LOW_HZ * ratio**r, SPEC_LOW_HZ * ratio ** (r + 1)
        a, b = int(lo * FFT_SIZE / rate), int(hi * FFT_SIZE / rate)
        cells[r] = mags[:, a : max(b, a) + 1].max(axis=1)
    peak = float(np.max(cells))
    floor = peak * 10 ** (-SPEC_RANGE_DB / 20)
    levels = np.zeros_like(cells)
    loud = cells > floor
    levels[loud] = 1 + 20 * np.log10(cells[loud] / peak) / SPEC_RANGE_DB
    rgb = _colors(levels[::-1])
    write_png(path, columns, SPEC_ROWS, [row.tobytes() for row in rgb])
    return {
        "path": path,
        "width": columns,
        "height": SPEC_ROWS,
        "fMinHz": SPEC_LOW_HZ,
        "fMaxHz": round(top_hz),
        "axis": "log frequency, low at the bottom; time left to right",
        "dynamicRangeDb": SPEC_RANGE_DB,
    }


# ---- metrics: one compute function per mode, (clip, args) -> result fields; times are seconds from file start ---


def _window_seconds(args: Mapping[str, Any], default: float) -> float:
    if "windowBeats" in args:
        return float(args["windowBeats"] * 60 / args["bpm"])
    return float(args.get("windowSeconds", default))


def _beat_windows(out: dict[str, Any], clip: Clip, seconds: float) -> None:
    """windowBeats and each window's beat, from the exact window grid of window_bounds starting at the clip start."""
    start = clip.start / clip.rate
    out["windowBeats"] = round(clip.beat(start + seconds) - clip.beat(start), 3)
    for i, row in enumerate(out["windows"]):
        row["beat"] = round(clip.beat(start + i * seconds), 3)


def _covers_window(target_bound: tuple[int, int], rate: int, ref_bound: tuple[int, int], ref_rate: int) -> bool:
    t_begin, t_end = target_bound
    r_begin, r_end = ref_bound
    if rate == ref_rate:
        return r_begin == t_begin and r_end >= t_end
    tol = 1.0 / min(rate, ref_rate)
    return abs(r_begin / ref_rate - t_begin / rate) <= tol and r_end / ref_rate >= t_end / rate - tol


def _compare(out: dict[str, Any], clip: Clip, path: str, window_seconds: float) -> None:
    """Per-window RMS difference against the same span of a reference file, in dB."""
    assert clip.reference is not None
    ref_rate, ref = clip.reference
    target_bounds = window_bounds(len(clip.body), clip.rate, window_seconds)
    ref_bounds = window_bounds(len(ref), ref_rate, window_seconds)
    other = level(ref, ref_rate, window_seconds)["windows"]
    deltas = []
    for i, (row, t_bound) in enumerate(zip(out["windows"], target_bounds, strict=True)):
        covered = i < len(ref_bounds) and _covers_window(t_bound, clip.rate, ref_bounds[i], ref_rate)
        row["referenceRmsDb"] = other[i]["rmsDb"] if covered else None
        both = row["rmsDb"] is not None and row["referenceRmsDb"] is not None
        row["deltaDb"] = round(row["rmsDb"] - row["referenceRmsDb"], 2) if both else None
        if both:
            deltas.append(row["deltaDb"])
    out["reference"] = path
    out["summary"] = (
        {"meanDeltaDb": round(fmean(deltas), 2), "minDeltaDb": min(deltas), "maxDeltaDb": max(deltas)}
        if deltas
        else None
    )


def level_metric(clip: Clip, args: Mapping[str, Any]) -> dict[str, Any]:
    body, rate = clip.body, clip.rate
    seconds = max(_window_seconds(args, 0.5), len(body) / rate / MAX_WINDOWS)
    out = level(body, rate, seconds)
    for row in out["windows"]:
        row["t"] = round(row["t"] + clip.start / rate, 3)
    if clip.reference is not None:
        _compare(out, clip, args["reference"], seconds)
    if "windowBeats" in args:
        _beat_windows(out, clip, seconds)
    return out


def _onsets(clip: Clip, args: Mapping[str, Any]) -> tuple[list[float], dict[str, Any]]:
    return find_onsets(
        clip.head, clip.rate, args.get("threshold", 0.15), clip.start_seconds, args.get("method", "flux")
    )


def onsets_metric(clip: Clip, args: Mapping[str, Any]) -> dict[str, Any]:
    times, info = _onsets(clip, args)
    return {
        **info,
        "count": len(times),
        "onsets": times[:MAX_ONSETS],
        "truncated": len(times) > MAX_ONSETS,
        "intervals": [round(b - a, 4) for a, b in pairwise(times)][:MAX_ONSETS],
    }


def mono_pitch_metric(clip: Clip, args: Mapping[str, Any]) -> dict[str, Any]:
    return mono_pitch(clip.head, clip.rate, _onsets(clip, args), args.get("bpm"))


def probe_metric(clip: Clip, args: Mapping[str, Any]) -> dict[str, Any]:
    return probe(clip.head, clip.rate, clip.start_seconds)


def _shift_loudness_peaks(out: dict[str, Any], clip: Clip, beats_per_bar: float) -> None:
    shift = clip.start / clip.rate
    peak_at = out.get("truePeakAtSeconds")
    if peak_at is not None:
        t = shift + peak_at
        out["truePeakAtSeconds"] = round(t, 3)
        if clip.tempo is not None:
            beat = clip.beat(t)
            out["truePeakAtBeat"] = round(beat, 3)
            out["truePeakAtBar"] = math.floor(beat / beats_per_bar) + 1
    elif clip.tempo is not None:
        out["truePeakAtBeat"] = None
        out["truePeakAtBar"] = None
    if "truePeakOvers" in out:
        overs = []
        for row in out["truePeakOvers"]:
            t = shift + row["t"]
            entry: dict[str, Any] = {"t": round(t, 3), "truePeakDbtp": row["truePeakDbtp"]}
            if clip.tempo is not None:
                beat = clip.beat(t)
                entry["beat"] = round(beat, 3)
                entry["bar"] = math.floor(beat / beats_per_bar) + 1
            overs.append(entry)
        out["truePeakOvers"] = overs


def loudness_metric(clip: Clip, args: Mapping[str, Any]) -> dict[str, Any]:
    rate = clip.rate
    channels = [clip.body] if "channel" in args else clip.channels
    try:
        out = {"startSeconds": round(clip.start / rate, 3), **loudness.analyze(channels, rate, round_peaks=False)}
    except ValueError as exc:
        raise WavError(str(exc)) from exc
    beats_per_bar = args.get("beatsPerBar", 4.0)
    _shift_loudness_peaks(out, clip, beats_per_bar)
    if args.get("bars"):
        out["bars"] = [
            {**bar.fields(), "integratedLufs": loudness.integrated_lufs([ch[begin:end] for ch in channels], rate)}
            for bar, begin, end in _bar_bounds(clip, beats_per_bar)
        ]
        out["limits"] = [*out["limits"], BAR_LIMIT]
    return out


BAR_LIMIT = (
    "Each bar is measured on its own: the K-weighting filter restarts at the bar start, so its first milliseconds carry "
    "the filter's startup transient (negligible for a bar of music, as when measuring a bar cut out of the file)."
)


def _bar_bounds(clip: Clip, beats_per_bar: float) -> list[tuple[Bar, int, int]]:
    """Every full bar inside the clip with its sample range relative to the clip body."""
    tempo, rate = clip.tempo, clip.rate
    assert tempo is not None  # the schema requires bpm with bars
    found = bars(tempo.beat(clip.start / rate), tempo.beat(clip.end / rate), beats_per_bar)

    def sample(beat: float) -> int:  # the same truncation as audio.spans.cut
        return min(clip.end, max(clip.start, int(tempo.seconds(beat) * rate))) - clip.start

    return [(bar, sample(bar.start), sample(bar.end)) for bar in found]


def bands_metric(clip: Clip, args: Mapping[str, Any]) -> dict[str, Any]:
    body, rate = clip.body, clip.rate
    seconds = max(_window_seconds(args, 8.0), len(body) / rate / MAX_WINDOWS, FFT_SIZE / rate)
    edges = bandsplit.named_bands(args["bands"]) if "bands" in args else BAND_EDGES
    out = bands(body, rate, seconds, args.get("key"), clip.start / rate, edges)
    if "windowBeats" in args:
        _beat_windows(out, clip, seconds)
    out["stereoCorrelation"] = stereo_correlation(clip.channels)
    if args.get("spectrogramPath"):
        out["spectrogram"] = spectrogram(body, rate, args["spectrogramPath"])
    return out


LOUDNESS_UNITS = {
    "integratedLufs": "LUFS",
    "momentaryMaxLufs": "LUFS",
    "shortTermMaxLufs": "LUFS",
    "loudnessRangeLu": "LU",
    "truePeakDbtp": "dBTP",
    "samplePeakDbfs": "dBFS",
}


def _register(
    mode: str, method: str, compute: Any, units: dict[str, str], shared: tuple[str, ...] = (), **extra: Any
) -> None:
    REGISTRY.register(Metric(f"audio.{mode}", ("audio",), method, compute, units, shared, requires="audio", **extra))


_register(
    "level",
    "peak and RMS of the samples, whole span and per window",
    level_metric,
    {"peak": "FS", "rms": "FS", "peakDb": "dBFS", "rmsDb": "dBFS", "deltaDb": "dB", "t": "s"},
    resolution={"peak": 0.0001, "rms": 0.0001, "peakDb": 0.01, "rmsDb": 0.01, "silenceRatio": 0.001},
)
_register(
    "onsets",
    "spectral-flux peak picking (Bello et al. 2005, A Tutorial on Onset Detection in Music Signals) or a 5 ms peak-envelope threshold",
    onsets_metric,
    {"onsets": "s", "intervals": "s"},
)
_register(
    "mono_pitch",
    "onsets plus the dominant FFT peak 10 ms later, parabolic interpolation",
    mono_pitch_metric,
    {"t": "s", "midi": "MIDI note"},
)
_register("probe", "signed means over 10 ms windows", probe_metric, {"means": "FS"})
_register(
    "loudness",
    "ITU-R BS.1770-4 K-weighting and gating; EBU Tech 3342 loudness range; BS.1770-4 Annex 2 4x true peak",
    loudness_metric,
    LOUDNESS_UNITS,
    ("limits", "channelWeights", "channelLayout"),
    resolution=dict.fromkeys(LOUDNESS_UNITS, 0.01),
)
_register(
    "bands",
    "Hann-windowed FFT power summed per band and frame, spectral centroid, Pearson L/R correlation",
    bands_metric,
    {"bandsDb": "dB re window total", "centroidHz": "Hz", "stereoCorrelation": "Pearson r", "t": "s"},
    ("note", "bandEdgesHz", "peakResolutionHz"),
)
REGISTRY.register(stereo.METRIC)
REGISTRY.register(pump.METRIC)
REGISTRY.register(dynamics.METRIC)
REGISTRY.register(spectrum.METRIC)
REGISTRY.register(hits.METRIC)
REGISTRY.register(key_fit.METRIC)
ALL_CHANNEL_MODES = ("loudness", "stereo", "dynamics")  # read every channel unless `channel` names one


def analyze_source(source: Source, args: Mapping[str, Any]) -> dict[str, Any]:
    channel = args.get("channel", "mid")
    signal = source.signal(channel)
    reference = None
    if "reference" in args:
        other = load(args["reference"])
        reference = (other.rate, other.signal(channel))
    tempo = tempo_from_args(args)
    metric = REGISTRY[f"audio.{args['mode']}"]
    base: dict[str, Any] = {
        "path": args.get("path", source.path),
        "mode": args["mode"],
        "sampleRate": source.rate,
        "channels": len(source.channels),
        "durationSeconds": round(source.frames / source.rate, 3),
        "analyzedChannel": "all" if args["mode"] in ALL_CHANNEL_MODES and "channel" not in args else channel,
    }
    whole = Section(None, Bound(args.get("skipSeconds", 0.0), "Seconds"))

    def piece(section: Section | None) -> tuple[Clip, dict[str, Any]]:
        clip = cut(source, signal, section or whole, tempo, reference)
        return clip, {} if section is None else span_fields(section, clip)

    out = evaluate(metric, base, sections_from_args(args), piece, args)
    if "sections" in args and "sections" in out:
        try:
            overall = metric.compute(piece(None)[0], args)
        except WavError as exc:
            out["overall"] = {"unavailable": str(exc)}
        else:
            for name in metric.shared:
                if name in out and overall.get(name) == out[name]:
                    overall.pop(name, None)
            out["overall"] = overall
    return out


def analyze(args: dict[str, Any]) -> dict[str, Any]:
    """Load, then let the shared core cut the requested sections, run the mode's metric and wrap the result."""
    return analyze_source(load(args["path"]), args)


def capture_levels(path: str, *, allow_streamed: bool = False) -> dict[str, Any]:
    """Check a finalized Core Audio WAV in blocks, including long takes above the analysis file size limit."""
    peak = power = 0.0
    all_zero = True
    frames = 0
    try:
        with open_soundfile(path) if allow_streamed else sf.SoundFile(path) as take:
            if take.format not in {"WAV", "WAVEX"} or take.subtype != "PCM_32":
                raise WavError("Expected a 32-bit PCM WAV.")
            for block in take.blocks(blocksize=65536, dtype="float64", always_2d=True):
                all_zero = all_zero and not np.any(block)
                signal = block[:, 0]
                peak = max(peak, _peak(signal))
                power += float(np.sum(signal * signal))
                frames += len(signal)
            if not frames or frames != take.frames:
                raise WavError("Incomplete recording.")
            rms = math.sqrt(power / frames)
            return {
                "durationSeconds": round(frames / take.samplerate, 3),
                "sampleRate": take.samplerate,
                "allZero": all_zero,
                "channels": take.channels,
                "peak": round(peak, 4),
                "peakDb": loudness.db(peak),
                "rms": round(rms, 4),
                "rmsDb": loudness.db(rms),
                "clipping": peak >= CLIP_LEVEL,
                "silent": peak < SILENT_PEAK,
            }
    except (OSError, sf.SoundFileError) as exc:
        raise WavError("Cannot decode the recorded WAV.") from exc

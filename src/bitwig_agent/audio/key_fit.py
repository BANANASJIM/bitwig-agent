"""audio.key_fit: polyphonic key fit of a bass band and a harmonic body band.

Spectral peaks of high-resolution Hann-windowed frames, after anti-aliased decimation to ~6 kHz, are folded to pitch
classes per band. With a target key, the harmonics that saturated or bright in-key notes put outside the key are
removed first; a played note stays, because it is not on an exact multiple of another note's frequency. Key estimation
uses Krumhansl-Schmuckler pitch-class profiles.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from functools import cache
from typing import Any

import numpy as np
from numpy.typing import NDArray
from scipy.ndimage import median_filter
from scipy.signal import firwin, get_window, kaiserord, resample_poly

from bitwig_agent.analysis import pitch
from bitwig_agent.analysis.metrics import Metric
from bitwig_agent.audio.source import Signal, WavError
from bitwig_agent.audio.spans import Clip

BASS_LOW_HZ = 31.0
BASS_HIGH_HZ = 260.0
BODY_LOW_HZ = 260.0
BODY_HIGH_HZ = 2200.0
SUBHARMONIC_LOW_HZ = 30.0
TOTAL_LOW_HZ = 20.0
TOTAL_HIGH_HZ = 6000.0

TARGET_RATE = 6000
PASS_HZ = 2400.0
STOP_HZ = 2900.0
STOP_DB = 80.0

MIN_SAMPLES = 1024
FRAME_SECONDS = 0.75
MIN_FRAME_SAMPLES = 128
MIN_FFT_SIZE = 8192
SILENT_POWER = 1e-10
IN_BAND_FLOOR = 1e-6
EPS = 1e-12

CENT_SIGMA_SEMITONES = 0.28
JACOBIAN_REF_HZ = 220.0
ROLLOFF_KNEE_HZ = 360.0
ROLLOFF_EXPONENT = 1.25
MAG_EXPONENT = 0.90

MAJOR_THIRD_SEMITONES = 4
HARMONIC_MAX_CENTS = 7.0
HARMONIC_REACH = 2.0 ** (50.0 / 1200.0)
HARMONIC_MAX_LEVEL = {3: 0.5, 5: 1.0, 7: 1.0, 9: 0.25, 11: 1.0, 13: 1.0, 15: 1.0}
HANN_LOBE_BINS = 2
PEAK_FLOOR = 0.01

BASS_DOMINANT_SHARE = 0.28
BAND_MIN_SHARE = 0.01
PEAK_BACKGROUND_HZ = 60.0
PEAK_BACKGROUND_RATIO = 30.0
TONAL_SHARE_MIN = 0.05
DEFAULT_CLASH_THRESHOLD = 0.28
TOP_PITCH_CLASSES = 5

SILENCE_NOTE = "digital silence: no key fit to measure"
OUT_OF_BAND_NOTE = f"no energy in {BASS_LOW_HZ:g}-{BODY_HIGH_HZ:g} Hz: no key fit to measure"

_KS_MAJOR = np.array([6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88], dtype=np.float64)
_KS_MINOR = np.array([6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17], dtype=np.float64)
_NON_DIATONIC_WEIGHT = 2.25

UNITS = {
    "bassRangeHz": "Hz",
    "bodyRangeHz": "Hz",
    "detectedCorrelation": "Pearson r",
    "keyCorrelation": "Pearson r",
    "inKeyShare": "ratio",
    "outOfKeyShare": "ratio",
    "bassInKeyShare": "ratio",
    "bodyInKeyShare": "ratio",
    "bassEnergyShare": "ratio",
    "bodyEnergyShare": "ratio",
    "tonalCrest": "ratio",
    "tonalShare": "ratio",
    "clashThreshold": "ratio",
}
RESOLUTION = {
    "detectedCorrelation": 0.0001,
    "keyCorrelation": 0.0001,
    "inKeyShare": 0.0001,
    "outOfKeyShare": 0.0001,
    "bassInKeyShare": 0.0001,
    "bodyInKeyShare": 0.0001,
    "bassEnergyShare": 0.0001,
    "bodyEnergyShare": 0.0001,
    "tonalCrest": 0.001,
    "tonalShare": 0.0001,
}
METHOD = (
    "Chroma of the spectral peaks (30x their local median power) in Hann-windowed FFT frames after anti-aliased "
    f"decimation to ~6 kHz, for bass ({BASS_LOW_HZ:g}-{BASS_HIGH_HZ:g} Hz) and body "
    f"({BODY_LOW_HZ:g}-{BODY_HIGH_HZ:g} Hz), with Gaussian cent weighting and 1/f compensation; with a key, "
    "out-of-key peaks within 7 cents of an odd harmonic (3-15) of an in-key note are removed; keyClash when either "
    "band's out-of-key share exceeds clashThreshold; key estimation uses Krumhansl-Schmuckler pitch-class profiles"
)


@dataclass(frozen=True)
class _BandChroma:
    bass: Signal
    body: Signal
    bass_power: float
    body_power: float
    total_power: float
    tonal_share: float
    harmonics_removed: bool


@dataclass(frozen=True)
class _ChromaGrid:
    n_fft: int
    bin_hz: float
    lobe_bins: int
    valid_idx: NDArray[np.intp]
    bass_mask: NDArray[np.bool_]
    body_mask: NDArray[np.bool_]
    weights: Signal
    pcs: NDArray[np.intp]
    bass_band: NDArray[np.bool_]
    body_band: NDArray[np.bool_]
    total_band: NDArray[np.bool_]


@dataclass(frozen=True)
class _KeyTarget:
    tonic: int
    mode: str
    expected_key: str
    scale: set[int]


@cache
def _decimation_lowpass(rate: int) -> Signal:
    numtaps, beta = kaiserord(STOP_DB, (STOP_HZ - PASS_HZ) / (rate / 2))
    taps: Signal = firwin(numtaps | 1, (PASS_HZ + STOP_HZ) / 2, window=("kaiser", beta), fs=rate)
    return taps


def _decimate_for_chroma(x: Signal, rate: int) -> tuple[Signal, float]:
    centered = np.asarray(x, dtype=np.float64) - float(np.mean(x))
    factor = max(1, rate // TARGET_RATE)
    if factor == 1:
        return centered, float(rate)
    return (
        np.asarray(resample_poly(centered, 1, factor, window=_decimation_lowpass(rate)), dtype=np.float64),
        rate / factor,
    )


def _mode_profile(tonic: int, mode: str) -> Signal:
    intervals = pitch.MODES[mode]
    if mode == "ionian":
        return np.roll(_KS_MAJOR, tonic)
    if mode == "aeolian":
        return np.roll(_KS_MINOR, tonic)
    base = _KS_MAJOR if MAJOR_THIRD_SEMITONES in intervals else _KS_MINOR
    profile = np.full(12, _NON_DIATONIC_WEIGHT, dtype=np.float64)
    for iv in intervals:
        profile[iv] = max(float(base[iv]), 3.25)
    return np.roll(profile, tonic)


def _pearson(a: Signal, b: Signal) -> float:
    a0 = a - float(np.mean(a))
    b0 = b - float(np.mean(b))
    denom = float(np.linalg.norm(a0) * np.linalg.norm(b0))
    if denom <= EPS:
        return 0.0
    return float(np.dot(a0, b0) / denom)


def _detect_key(chroma: Signal) -> tuple[str, float]:
    best_key = "C:ionian"
    best_corr = -2.0
    for tonic, name in enumerate(pitch.SHARP_NAMES):
        for mode, profile in (("ionian", _KS_MAJOR), ("aeolian", _KS_MINOR)):
            corr = _pearson(chroma, np.roll(profile, tonic))
            if corr > best_corr:
                best_corr = corr
                best_key = f"{name}:{mode}"
    return best_key, best_corr


def _peak(spec: Signal, k: int) -> float:
    a, b, c = np.log(spec[k - 1 : k + 2] + EPS)
    curve = a - 2.0 * b + c
    return k if curve >= 0.0 else k + 0.5 * float(a - c) / float(curve)


def _remove_harmonics(spec: Signal, grid: _ChromaGrid, scale: set[int]) -> tuple[Signal, bool]:
    low = max(1, int(SUBHARMONIC_LOW_HZ / grid.bin_hz))
    limit = min(int(BODY_HIGH_HZ / grid.bin_hz), int((len(spec) - 2) / HARMONIC_REACH))
    high = limit // min(HARMONIC_MAX_LEVEL)
    region = spec[low : high + 1]
    is_peak = (region > spec[low - 1 : high]) & (region >= spec[low + 1 : high + 2])
    out = spec
    for k in np.flatnonzero(is_peak & (region > PEAK_FLOOR * float(np.max(spec)))) + low:
        note = _peak(spec, int(k))
        midi = 69.0 + 12.0 * math.log2(note * grid.bin_hz / 440.0)
        if round(midi) % 12 not in scale:
            continue
        for n, max_level in HARMONIC_MAX_LEVEL.items():
            harmonic = n * note
            if harmonic > limit:
                break
            if round(midi + 12.0 * math.log2(n)) % 12 in scale:
                continue
            start = int(harmonic / HARMONIC_REACH)
            top = start + int(np.argmax(spec[start : math.ceil(harmonic * HARMONIC_REACH) + 1]))
            if spec[top] > max_level * spec[k] or spec[top] < max(spec[top - 1], spec[top + 1]):
                continue
            if 1200.0 * abs(math.log2(_peak(spec, top) / harmonic)) <= HARMONIC_MAX_CENTS:
                if out is spec:
                    out = spec.copy()
                out[max(0, top - grid.lobe_bins) : top + grid.lobe_bins + 1] = 0.0
    return out, out is not spec


def _build_chroma_grid(win_len: int, rate: float) -> _ChromaGrid | None:
    n_fft = max(MIN_FFT_SIZE, 1 << (win_len - 1).bit_length())
    freqs = np.fft.rfftfreq(n_fft, d=1.0 / rate)
    hi_hz = min(BODY_HIGH_HZ, 0.49 * rate)
    valid_idx = np.flatnonzero((freqs >= BASS_LOW_HZ) & (freqs <= hi_hz))
    if valid_idx.size == 0:
        return None
    v_freqs = freqs[valid_idx]
    midi = 69.0 + 12.0 * np.log2(v_freqs / 440.0)
    nearest = np.rint(midi)
    cent_weight = np.exp(-0.5 * ((midi - nearest) / CENT_SIGMA_SEMITONES) ** 2)
    jacobian = JACOBIAN_REF_HZ / np.maximum(v_freqs, BASS_LOW_HZ)
    rolloff = 1.0 / (1.0 + (v_freqs / ROLLOFF_KNEE_HZ) ** ROLLOFF_EXPONENT)
    return _ChromaGrid(
        n_fft=n_fft,
        bin_hz=rate / n_fft,
        lobe_bins=math.ceil(HANN_LOBE_BINS * n_fft / win_len),
        valid_idx=valid_idx,
        bass_mask=v_freqs <= BASS_HIGH_HZ,
        body_mask=v_freqs > BASS_HIGH_HZ,
        weights=cent_weight * jacobian * rolloff,
        pcs=nearest.astype(np.intp) % 12,
        bass_band=(freqs >= TOTAL_LOW_HZ) & (freqs <= BASS_HIGH_HZ),
        body_band=(freqs > BASS_HIGH_HZ) & (freqs <= hi_hz),
        total_band=(freqs >= TOTAL_LOW_HZ) & (freqs <= min(TOTAL_HIGH_HZ, 0.49 * rate)),
    )


def _extract_dual_band_chroma(y: Signal, rate: float, scale: set[int] | None) -> _BandChroma:
    win_len = min(len(y), max(MIN_FRAME_SAMPLES, round(FRAME_SECONDS * rate)))
    hop = max(MIN_FRAME_SAMPLES // 2, win_len // 2)
    chroma_bass = np.zeros(12, dtype=np.float64)
    chroma_body = np.zeros(12, dtype=np.float64)
    grid = _build_chroma_grid(win_len, rate)
    if grid is None:
        return _BandChroma(chroma_bass, chroma_body, 0.0, 0.0, 0.0, 0.0, False)

    window = get_window("hann", win_len)
    win_norm = 0.5 * float(np.sum(window)) + EPS
    background = round(PEAK_BACKGROUND_HZ / grid.bin_hz) | 1
    bass_power = body_power = total_power = peak_power = 0.0
    harmonics_removed = False

    for start in range(0, max(1, len(y) - win_len + 1), hop):
        spec: Signal = np.abs(np.fft.rfft(y[start : start + win_len] * window, n=grid.n_fft))
        power = spec * spec
        bass_power += float(np.sum(power[grid.bass_band]))
        body_power += float(np.sum(power[grid.body_band]))
        total_power += float(np.sum(power[grid.total_band]))
        in_band = power[grid.valid_idx]
        # Filter on the full spectrum so notes near BASS_LOW_HZ do not pad their own median baseline.
        above = in_band > PEAK_BACKGROUND_RATIO * median_filter(power, size=background, mode="nearest")[grid.valid_idx]
        peak_power += float(np.sum(in_band[above]))

        if scale is not None:
            spec, removed = _remove_harmonics(spec, grid, scale)
            harmonics_removed = harmonics_removed or removed
        # Keep local maxima only in the bass band where a 0.75 s Hann main lobe spans adjacent semitones.
        is_peak = np.zeros_like(power, dtype=bool)
        is_peak[1:-1] = (power[1:-1] > power[:-2]) & (power[1:-1] >= power[2:])
        selected = np.where(grid.bass_mask, above & is_peak[grid.valid_idx], above)
        weighted = np.where(selected, (spec[grid.valid_idx] / win_norm) ** MAG_EXPONENT, 0.0) * grid.weights
        np.add.at(chroma_bass, grid.pcs[grid.bass_mask], weighted[grid.bass_mask])
        np.add.at(chroma_body, grid.pcs[grid.body_mask], weighted[grid.body_mask])

    tonal_share = peak_power / max(bass_power + body_power, EPS)
    return _BandChroma(chroma_bass, chroma_body, bass_power, body_power, total_power, tonal_share, harmonics_removed)


def _normalize_power(chroma: Signal) -> tuple[Signal, float]:
    squared = chroma * chroma
    total = float(np.sum(squared))
    if total <= EPS:
        return np.zeros(12, dtype=np.float64), 0.0
    return squared / total, total


def _band_in_key(chroma: Signal, band_share: float, scale: set[int]) -> float | None:
    total = float(np.sum(chroma))
    return float(sum(chroma[pc] for pc in scale)) / total if band_share >= BAND_MIN_SHARE and total > EPS else None


def _blend(bands: _BandChroma) -> Signal:
    p_bass, bass_sum = _normalize_power(bands.bass)
    p_body, body_sum = _normalize_power(bands.body)
    bass_share = bands.bass_power / max(bands.total_power, EPS)
    if bass_share >= BASS_DOMINANT_SHARE and bass_sum > EPS and body_sum > EPS:
        w_bass = min(0.60, 0.30 + 0.55 * bass_share)
        return w_bass * p_bass + (1.0 - w_bass) * p_body
    power, _ = _normalize_power(bands.bass + bands.body)
    return power


def _unmeasured(target: _KeyTarget | None, clash_threshold: float) -> dict[str, Any]:
    out: dict[str, Any] = {
        "bassRangeHz": [BASS_LOW_HZ, BASS_HIGH_HZ],
        "bodyRangeHz": [BODY_LOW_HZ, BODY_HIGH_HZ],
        "clashThreshold": clash_threshold,
        "detectedKey": None,
        "detectedCorrelation": None,
        "tonalCrest": None,
        "tonalShare": None,
        "isTonal": False,
        "bassEnergyShare": None,
        "bodyEnergyShare": None,
        "bassDominantPitchClass": None,
        "harmonicsRemoved": False,
        "topPitchClasses": [],
    }
    if target is not None:
        out |= {
            "expectedKey": target.expected_key,
            "inKeyShare": None,
            "outOfKeyShare": None,
            "bassInKeyShare": None,
            "bodyInKeyShare": None,
            "keyCorrelation": None,
            "keyClash": None,
        }
    return out


def _parse_target(key: str | None) -> _KeyTarget | None:
    if key is None:
        return None
    try:
        tonic, mode = pitch.parse_key(key)
    except ValueError as exc:
        raise WavError(str(exc)) from exc
    expected_key = pitch.key_spec(key.partition(":")[0], mode)
    return _KeyTarget(tonic, mode, expected_key, {(tonic + iv) % 12 for iv in pitch.MODES[mode]})


def _score_key(
    bands: _BandChroma, chroma: Signal, target: _KeyTarget, shares: tuple[float, float], clash_threshold: float
) -> dict[str, Any]:
    bass = _band_in_key(bands.bass, shares[0], target.scale)
    body = _band_in_key(bands.body, shares[1], target.scale)
    measured = [band for band in (bass, body) if band is not None]
    if not measured:
        return {}
    in_key = sum(measured) / len(measured)
    return {
        "inKeyShare": round(in_key, 4),
        "outOfKeyShare": round(1.0 - in_key, 4),
        "bassInKeyShare": None if bass is None else round(bass, 4),
        "bodyInKeyShare": None if body is None else round(body, 4),
        "keyCorrelation": round(_pearson(chroma, _mode_profile(target.tonic, target.mode)), 4),
        "keyClash": 1.0 - min(measured) > clash_threshold,
    }


def analyze_key_fit(
    x: Signal, rate: int, key: str | None = None, clash_threshold: float = DEFAULT_CLASH_THRESHOLD
) -> dict[str, Any]:
    """Evaluate dual-band harmonic key fit, detected key and clash flag on one mono signal."""
    if len(x) < MIN_SAMPLES:
        raise WavError(f"{len(x)} samples are too few for key_fit (at least {MIN_SAMPLES})")

    target = _parse_target(key)
    out = _unmeasured(target, clash_threshold)
    if float(np.mean(np.asarray(x, dtype=np.float64) ** 2)) < SILENT_POWER:
        return out | {"silenceNote": SILENCE_NOTE}

    decimated, eff_rate = _decimate_for_chroma(x, rate)
    bands = _extract_dual_band_chroma(decimated, eff_rate, target.scale if target is not None else None)
    if bands.bass_power + bands.body_power <= max(EPS, IN_BAND_FLOOR * bands.total_power):
        return out | {"silenceNote": OUT_OF_BAND_NOTE}

    shares = (bands.bass_power / bands.total_power, bands.body_power / bands.total_power)
    out |= {
        "tonalShare": round(bands.tonal_share, 4),
        "bassEnergyShare": round(shares[0], 4),
        "bodyEnergyShare": round(shares[1], 4),
    }
    if bands.tonal_share < TONAL_SHARE_MIN or float(np.sum(bands.bass + bands.body)) <= EPS:
        return out

    power = _blend(bands)
    chroma = np.sqrt(power)
    detected_key, detected_corr = _detect_key(chroma)
    top_order = sorted(range(12), key=lambda pc: -power[pc])[:TOP_PITCH_CLASSES]
    out |= {
        "detectedKey": detected_key,
        "detectedCorrelation": round(detected_corr, 4),
        "tonalCrest": round(float(np.max(power)) * 12.0, 3),
        "isTonal": True,
        "bassDominantPitchClass": (
            pitch.SHARP_NAMES[int(np.argmax(bands.bass))] if float(np.sum(bands.bass)) > EPS else None
        ),
        "harmonicsRemoved": bands.harmonics_removed,
        "topPitchClasses": [
            {"name": pitch.SHARP_NAMES[pc], "share": round(float(power[pc]), 3)} for pc in top_order if power[pc] > 0.0
        ],
    }
    if target is not None:
        out |= _score_key(bands, chroma, target, shares, clash_threshold)
    return out


def key_fit_metric(clip: Clip, args: Mapping[str, Any]) -> dict[str, Any]:
    """Dual-band harmonic key-fit analysis of the analyzed channel."""
    return analyze_key_fit(
        clip.body,
        clip.rate,
        args.get("key"),
        float(args.get("clashThreshold", DEFAULT_CLASH_THRESHOLD)),
    )


METRIC = Metric(
    "audio.key_fit",
    ("audio",),
    METHOD,
    key_fit_metric,
    UNITS,
    shared=("bassRangeHz", "bodyRangeHz", "clashThreshold", "expectedKey"),
    requires="audio",
    resolution=RESOLUTION,
)

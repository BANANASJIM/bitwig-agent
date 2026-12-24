"""audio.key_fit: polyphonic dual-band harmonic key-fit analysis with 5th-harmonic saturation handling.

Splits pitched energy into a bass fundamental band (41-260 Hz) and a harmonic body band (260-2200 Hz) using
high-resolution Hann-windowed FFT frames after anti-aliased decimation to ~6 kHz. When an in-key bass fundamental
dominates, 5th-harmonic overtones ((root + 4) % 12) produced by bass saturation are attenuated in the upper band
without masking genuinely out-of-key mid-band harmony. Key estimation and fit use Krumhansl-Schmuckler pitch-class
profiles across all modes in bitwig_agent.analysis.pitch.MODES.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from functools import cache
from typing import Any

import numpy as np
from numpy.typing import NDArray
from scipy.signal import firwin, get_window, kaiserord, resample_poly

from bitwig_agent.analysis import pitch
from bitwig_agent.analysis.metrics import Metric
from bitwig_agent.audio.source import Signal, WavError
from bitwig_agent.audio.spans import Clip

BASS_LOW_HZ = 41.0
BASS_HIGH_HZ = 260.0
BODY_LOW_HZ = 260.0
BODY_HIGH_HZ = 2200.0
SUBHARMONIC_LOW_HZ = 32.0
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
TONAL_EPS = 1e-9
ADJUST_EPS = 1e-6

CENT_SIGMA_SEMITONES = 0.28
JACOBIAN_REF_HZ = 220.0
ROLLOFF_KNEE_HZ = 360.0
ROLLOFF_EXPONENT = 1.25
MAG_EXPONENT = 0.90

MAJOR_THIRD_SEMITONES = 4
FIFTH_HARMONIC_DIV = 5
NINTH_HARMONIC_DIV = 9
FIFTH_HARMONIC_SEMITONES = 4
THIRD_SUPPORT_RATIO = 0.12
FIFTH_SIEVE_SCALE = 0.72
NINTH_SIEVE_SCALE = 0.35
FIFTH_SHADOW_SCALE = 0.30
BASS_ROOT_MIN_SHARE = 0.08

BASS_DOMINANT_SHARE = 0.28
BASS_IN_KEY_MIN = 0.80
BASS_FLOOR_MULT = 1.25
BODY_FLOOR_MULT = 1.05
MID_BLEED_SHARE = 0.20
MID_BLEED_OOK = 0.45
BLEED_BASS_WEIGHT = 0.24
TONAL_CREST_MIN = 1.48
HARMONIC_SUM_MIN = 0.08
DEFAULT_CLASH_THRESHOLD = 0.28
TOP_PITCH_CLASSES = 5

SILENCE_NOTE = "digital silence: no pitched energy in 41-2200 Hz to evaluate key fit"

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
    "bassEnergyShare": "ratio",
    "bodyEnergyShare": "ratio",
    "tonalCrest": "ratio",
    "clashThreshold": "ratio",
}
RESOLUTION = {
    "detectedCorrelation": 0.0001,
    "keyCorrelation": 0.0001,
    "inKeyShare": 0.0001,
    "outOfKeyShare": 0.0001,
    "bassInKeyShare": 0.0001,
    "bassEnergyShare": 0.0001,
    "bodyEnergyShare": 0.0001,
    "tonalCrest": 0.001,
}
METHOD = (
    "Dual-band Hann-windowed FFT chroma after anti-aliased decimation to ~6 kHz: bass fundamental "
    f"({BASS_LOW_HZ:g}-{BASS_HIGH_HZ:g} Hz) and harmonic body ({BODY_LOW_HZ:g}-{BODY_HIGH_HZ:g} Hz) with "
    "Gaussian cent weighting and 1/f compensation; when in-key bass dominates, 5th-harmonic overtones "
    "((root + 4) % 12) are attenuated via subharmonic gating and shadow subtraction while preserving "
    "un-shadowed mid-band clash detection; key estimation uses Krumhansl-Schmuckler pitch-class profiles"
)


@dataclass(frozen=True)
class _BandChroma:
    bass_sieved: Signal
    body_sieved: Signal
    raw_combined: Signal
    bass_power: float
    body_power: float
    total_power: float
    sieved_energy: float


@dataclass(frozen=True)
class _ChromaGrid:
    n_fft: int
    valid_idx: NDArray[np.intp]
    bass_mask: NDArray[np.bool_]
    body_mask: NDArray[np.bool_]
    weights: Signal
    pcs: NDArray[np.intp]
    idx5: NDArray[np.intp]
    gate5: NDArray[np.bool_]
    idx9: NDArray[np.intp]
    gate9: NDArray[np.bool_]
    idx3_5: NDArray[np.intp]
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


def _subharmonic_gate(
    valid_idx: NDArray[np.intp], freqs: Signal, bin_is_ook: NDArray[np.bool_], scale_mask: NDArray[np.bool_], div: int
) -> tuple[NDArray[np.intp], NDArray[np.bool_]]:
    base = np.rint(valid_idx / float(div)).astype(np.intp)
    sub_f = np.maximum(freqs[base], 1.0)
    sub_pc = np.rint(69.0 + 12.0 * np.log2(sub_f / 440.0)).astype(np.intp) % 12
    gate = bin_is_ook & scale_mask[sub_pc] & (freqs[base] >= SUBHARMONIC_LOW_HZ) & (freqs[base] <= BASS_HIGH_HZ)
    return base, gate


def _build_chroma_grid(win_len: int, rate: float, scale: set[int] | None) -> _ChromaGrid | None:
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
    pcs = nearest.astype(np.intp) % 12
    scale_mask = np.zeros(12, dtype=np.bool_)
    if scale is not None:
        for pc in scale:
            scale_mask[pc] = True
    bin_is_ook = ~scale_mask[pcs] if scale is not None else np.zeros(valid_idx.size, dtype=np.bool_)
    idx5, gate5 = _subharmonic_gate(valid_idx, freqs, bin_is_ook, scale_mask, FIFTH_HARMONIC_DIV)
    idx9, gate9 = _subharmonic_gate(valid_idx, freqs, bin_is_ook, scale_mask, NINTH_HARMONIC_DIV)
    return _ChromaGrid(
        n_fft=n_fft,
        valid_idx=valid_idx,
        bass_mask=v_freqs <= BASS_HIGH_HZ,
        body_mask=v_freqs > BASS_HIGH_HZ,
        weights=cent_weight * jacobian * rolloff,
        pcs=pcs,
        idx5=idx5,
        gate5=gate5,
        idx9=idx9,
        gate9=gate9,
        idx3_5=np.clip(idx5 * 3, 0, freqs.size - 1),
        bass_band=(freqs >= TOTAL_LOW_HZ) & (freqs <= BASS_HIGH_HZ),
        body_band=(freqs > BASS_HIGH_HZ) & (freqs <= hi_hz),
        total_band=(freqs >= TOTAL_LOW_HZ) & (freqs <= min(TOTAL_HIGH_HZ, 0.49 * rate)),
    )


def _extract_dual_band_chroma(y: Signal, rate: float, scale: set[int] | None) -> _BandChroma:
    win_len = min(len(y), max(MIN_FRAME_SAMPLES, round(FRAME_SECONDS * rate)))
    hop = max(MIN_FRAME_SAMPLES // 2, win_len // 2)
    grid = _build_chroma_grid(win_len, rate, scale)
    if grid is None:
        zero = np.zeros(12, dtype=np.float64)
        return _BandChroma(zero, zero.copy(), zero.copy(), 0.0, 0.0, 0.0, 0.0)

    window = get_window("hann", win_len)
    win_norm = 0.5 * float(np.sum(window)) + EPS
    chroma_bass = np.zeros(12, dtype=np.float64)
    chroma_body = np.zeros(12, dtype=np.float64)
    chroma_raw = np.zeros(12, dtype=np.float64)
    bass_power = body_power = total_power = sieved_energy = 0.0

    n_frames = max(1, 1 + max(0, len(y) - win_len) // hop)
    for i in range(n_frames):
        chunk = y[i * hop : i * hop + win_len]
        if len(chunk) < win_len:
            padded = np.zeros(win_len, dtype=np.float64)
            padded[: len(chunk)] = chunk
            chunk = padded
        spec = np.abs(np.fft.rfft(chunk * window, n=grid.n_fft))
        power = spec * spec
        bass_power += float(np.sum(power[grid.bass_band]))
        body_power += float(np.sum(power[grid.body_band]))
        total_power += float(np.sum(power[grid.total_band]))

        raw_mag = spec[grid.valid_idx] / win_norm
        np.add.at(chroma_raw, grid.pcs, (raw_mag**MAG_EXPONENT) * grid.weights)

        if scale is not None:
            padded_spec = np.pad(spec, (1, 1))
            local_max = np.maximum(padded_spec[:-2], np.maximum(padded_spec[1:-1], padded_spec[2:]))
            fund5 = np.where(
                grid.gate5 & (local_max[grid.idx3_5] > THIRD_SUPPORT_RATIO * local_max[grid.idx5]),
                local_max[grid.idx5],
                0.0,
            )
            fund9 = np.where(grid.gate9, local_max[grid.idx9], 0.0)
            sieved_spec = np.maximum(
                0.0, spec[grid.valid_idx] - (FIFTH_SIEVE_SCALE * fund5 + NINTH_SIEVE_SCALE * fund9)
            )
            sieved_energy += float(np.sum(spec[grid.valid_idx] - sieved_spec))
            mag = sieved_spec / win_norm
        else:
            mag = raw_mag

        weighted = (mag**MAG_EXPONENT) * grid.weights
        np.add.at(chroma_bass, grid.pcs[grid.bass_mask], weighted[grid.bass_mask])
        np.add.at(chroma_body, grid.pcs[grid.body_mask], weighted[grid.body_mask])

    return _BandChroma(chroma_bass, chroma_body, chroma_raw, bass_power, body_power, total_power, sieved_energy)


def _normalize_power(chroma: Signal) -> tuple[Signal, float]:
    squared = chroma * chroma
    total = float(np.sum(squared))
    if total <= EPS:
        return np.zeros(12, dtype=np.float64), 0.0
    return squared / total, total


def _blend_with_key(bands: _BandChroma, scale: set[int]) -> tuple[Signal, float, bool]:
    p_bass, bass_sum = _normalize_power(bands.bass_sieved)
    p_body, body_sum = _normalize_power(bands.body_sieved)
    bass_share = bands.bass_power / max(bands.total_power, EPS)

    bass_floor = float(np.percentile(p_bass, 50)) * BASS_FLOOR_MULT
    bass_tonal = np.maximum(0.0, p_bass - bass_floor)
    bass_tonal_sum = float(np.sum(bass_tonal))
    bass_in_key = float(sum(bass_tonal[pc] for pc in scale)) / bass_tonal_sum if bass_tonal_sum > TONAL_EPS else 1.0

    if bass_share >= BASS_DOMINANT_SHARE and bass_in_key >= BASS_IN_KEY_MIN:
        shadow = np.zeros(12, dtype=np.float64)
        for root in scale:
            if p_bass[root] >= BASS_ROOT_MIN_SHARE:
                fifth_pc = (root + FIFTH_HARMONIC_SEMITONES) % 12
                if fifth_pc not in scale:
                    shadow[fifth_pc] += FIFTH_SHADOW_SCALE * p_bass[root]
        body_clean = np.maximum(0.0, p_body - shadow)
        shadow_removed = float(np.sum(p_body - body_clean))
        body_clean_sum = float(np.sum(body_clean))
        body_norm = body_clean / body_clean_sum if body_clean_sum > TONAL_EPS else p_body

        w_bass = min(0.68, 0.35 + 0.75 * bass_share)
        body_share = max(0.0, 1.0 - bass_share)
        body_floor = float(np.percentile(body_norm, 25)) * BODY_FLOOR_MULT
        body_harm = np.maximum(0.0, body_norm - body_floor)
        body_harm_sum = float(np.sum(body_harm))
        body_ook = 1.0 - float(sum(body_harm[pc] for pc in scale)) / body_harm_sum if body_harm_sum > TONAL_EPS else 0.0
        if body_share >= MID_BLEED_SHARE and body_ook >= MID_BLEED_OOK:
            w_bass = BLEED_BASS_WEIGHT

        if body_sum <= EPS:
            blended = p_bass
        elif bass_sum <= EPS:
            blended = body_norm
        else:
            blended = w_bass * p_bass + (1.0 - w_bass) * body_norm
        adjusted = bands.sieved_energy > ADJUST_EPS or shadow_removed > ADJUST_EPS
        return blended, bass_in_key, adjusted

    raw_power, _ = _normalize_power(bands.raw_combined)
    return raw_power, bass_in_key, False


def _blend_unkeyed(bands: _BandChroma) -> Signal:
    p_bass, bass_sum = _normalize_power(bands.bass_sieved)
    p_body, body_sum = _normalize_power(bands.body_sieved)
    bass_share = bands.bass_power / max(bands.total_power, EPS)
    if bass_share >= BASS_DOMINANT_SHARE and bass_sum > EPS and body_sum > EPS:
        w_bass = min(0.60, 0.30 + 0.55 * bass_share)
        return w_bass * p_bass + (1.0 - w_bass) * p_body
    raw_power, _ = _normalize_power(bands.raw_combined)
    return raw_power


def _silent_result(expected_key: str | None, clash_threshold: float) -> dict[str, Any]:
    out: dict[str, Any] = {
        "bassRangeHz": [BASS_LOW_HZ, BASS_HIGH_HZ],
        "bodyRangeHz": [BODY_LOW_HZ, BODY_HIGH_HZ],
        "clashThreshold": clash_threshold,
        "detectedKey": None,
        "detectedCorrelation": None,
        "tonalCrest": None,
        "isTonal": False,
        "bassEnergyShare": None,
        "bodyEnergyShare": None,
        "bassDominantPitchClass": None,
        "fifthHarmonicAdjusted": False,
        "topPitchClasses": [],
        "silenceNote": SILENCE_NOTE,
    }
    if expected_key is not None:
        out |= {
            "expectedKey": expected_key,
            "inKeyShare": None,
            "outOfKeyShare": None,
            "bassInKeyShare": None,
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


def _score_key_fields(
    chroma: Signal, harm_power: Signal, target: _KeyTarget, bass_in_key: float, clash_threshold: float
) -> dict[str, Any]:
    harm_sum = float(np.sum(harm_power))
    tonal_crest = float(np.max(chroma * chroma) * 12.0)
    is_tonal = bool(tonal_crest >= TONAL_CREST_MIN and harm_sum >= HARMONIC_SUM_MIN)
    if is_tonal and harm_sum > TONAL_EPS:
        norm_harm = harm_power / harm_sum
        in_key_share = float(sum(norm_harm[pc] for pc in target.scale))
        out_of_key_share = max(0.0, 1.0 - in_key_share)
    else:
        in_key_share = 1.0
        out_of_key_share = 0.0
    key_corr = _pearson(chroma, _mode_profile(target.tonic, target.mode))
    return {
        "expectedKey": target.expected_key,
        "inKeyShare": round(in_key_share, 4),
        "outOfKeyShare": round(out_of_key_share, 4),
        "bassInKeyShare": round(bass_in_key, 4),
        "keyCorrelation": round(key_corr, 4),
        "keyClash": bool(is_tonal and out_of_key_share > clash_threshold),
    }


def analyze_key_fit(
    x: Signal, rate: int, key: str | None = None, clash_threshold: float = DEFAULT_CLASH_THRESHOLD
) -> dict[str, Any]:
    """Evaluate dual-band harmonic key fit, detected key and clash flag on one mono signal."""
    if len(x) < MIN_SAMPLES:
        raise WavError(f"{len(x)} samples are too few for key_fit (at least {MIN_SAMPLES})")

    target = _parse_target(key)
    expected_key = target.expected_key if target is not None else None
    mean_square = float(np.mean(np.asarray(x, dtype=np.float64) ** 2))
    if mean_square < SILENT_POWER:
        return _silent_result(expected_key, clash_threshold)

    decimated, eff_rate = _decimate_for_chroma(x, rate)
    bands = _extract_dual_band_chroma(decimated, eff_rate, target.scale if target is not None else None)
    in_band_power = bands.bass_power + bands.body_power
    if bands.total_power <= EPS or in_band_power < IN_BAND_FLOOR * bands.total_power:
        return _silent_result(expected_key, clash_threshold)

    p_bass, bass_sum = _normalize_power(bands.bass_sieved)
    bass_dominant = pitch.SHARP_NAMES[int(np.argmax(p_bass))] if bass_sum > EPS else None
    if target is not None:
        blended, bass_in_key, adjusted = _blend_with_key(bands, target.scale)
    else:
        blended, bass_in_key, adjusted = _blend_unkeyed(bands), None, False

    power_sum = float(np.sum(blended))
    if power_sum <= EPS:
        return _silent_result(expected_key, clash_threshold)
    power = blended / power_sum
    chroma = np.sqrt(power)
    chroma_norm = float(np.linalg.norm(chroma))
    if chroma_norm > EPS:
        chroma = chroma / chroma_norm

    tonal_crest = float(np.max(power) * 12.0)
    harm_power = np.maximum(0.0, power - float(np.percentile(power, 25)) * BODY_FLOOR_MULT)
    is_tonal = bool(tonal_crest >= TONAL_CREST_MIN and float(np.sum(harm_power)) >= HARMONIC_SUM_MIN)
    detected_key, detected_corr = _detect_key(chroma)
    top_order = sorted(range(12), key=lambda pc: -power[pc])[:TOP_PITCH_CLASSES]

    out: dict[str, Any] = {
        "bassRangeHz": [BASS_LOW_HZ, BASS_HIGH_HZ],
        "bodyRangeHz": [BODY_LOW_HZ, BODY_HIGH_HZ],
        "clashThreshold": clash_threshold,
        "detectedKey": detected_key,
        "detectedCorrelation": round(detected_corr, 4),
        "tonalCrest": round(tonal_crest, 3),
        "isTonal": is_tonal,
        "bassEnergyShare": round(bands.bass_power / max(bands.total_power, EPS), 4),
        "bodyEnergyShare": round(bands.body_power / max(bands.total_power, EPS), 4),
        "bassDominantPitchClass": bass_dominant,
        "fifthHarmonicAdjusted": adjusted,
        "topPitchClasses": [
            {"name": pitch.SHARP_NAMES[pc], "share": round(float(power[pc]), 3)} for pc in top_order if power[pc] > 0.0
        ],
    }
    if target is not None and bass_in_key is not None:
        out |= _score_key_fields(chroma, harm_power, target, bass_in_key, clash_threshold)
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

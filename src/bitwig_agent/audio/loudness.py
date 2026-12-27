"""ITU-R BS.1770-4 / EBU R128 loudness of decoded audio channels (numpy/scipy: the optional [audio] extra).

Integrated loudness is the standard's: K-weighting (shelf + RLB high-pass), 400 ms blocks with 75 % overlap, per-channel
energy sum with channel weights, -70 LUFS absolute gate, then a -10 LU relative gate. Short-term (3 s) and momentary (400 ms)
maxima and the EBU 3342 loudness range use the same blocks. True peak is an estimate (see true_peak). The filtering and
oversampling are scipy's; the gating arithmetic below follows the standard step by step.
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np
from numpy.typing import NDArray
from scipy.signal import resample_poly, sosfilt

from bitwig_agent.audio import subnormal

Energies = NDArray[np.float64]

OFFSET = -0.691  # BS.1770 constant: K-weighted energy -> LKFS
ABS_GATE = -70.0
REL_GATE_LU = -10.0
LRA_REL_GATE_LU = -20.0  # EBU TECH 3342
SUB_BLOCK_SECONDS = 0.1  # 400 ms block = 4 sub-blocks (75 % overlap), 3 s window = 30
MOMENTARY_SUB, SHORT_TERM_SUB = 4, 30
TP_OVERSAMPLE = 4
TP_EDGE = 10
TP_CHUNK = 1 << 20
TP_OVER_THRESHOLD_DB = -1.0
TP_OVER_THRESHOLD = 10 ** (TP_OVER_THRESHOLD_DB / 20)
TP_OVER_WINDOW_SECONDS = 0.05
TP_OVER_BIN_SECONDS = 0.001
TP_OVER_MAX = 10
MAX_SECONDS = 1800


STEREO_CHANNELS = 2
SURROUND_5_1_CHANNELS = 6
MIN_PERCENTILE_POINTS = 2


def _shelf(rate: int) -> tuple[tuple[float, float, float], tuple[float, float]]:
    """BS.1770 stage 1 (head-related high shelf), bilinear transform of the analog prototype; exact at 48 kHz."""
    gain, q, fc = 3.999843853973347, 0.7071752369554196, 1681.9744509555319
    k = math.tan(math.pi * fc / rate)
    vh = 10 ** (gain / 20)
    vb = vh**0.4996667741545416
    a0 = 1 + k / q + k * k
    return ((vh + vb * k / q + k * k) / a0, 2 * (k * k - vh) / a0, (vh - vb * k / q + k * k) / a0), (
        2 * (k * k - 1) / a0,
        (1 - k / q + k * k) / a0,
    )


def _rlb(rate: int) -> tuple[tuple[float, float, float], tuple[float, float]]:
    """BS.1770 stage 2 (revised low-frequency B-curve high-pass)."""
    q, fc = 0.5003270373238773, 38.13547087602444
    k = math.tan(math.pi * fc / rate)
    a0 = 1 + k / q + k * k
    return (1.0, -2.0, 1.0), (2 * (k * k - 1) / a0, (1 - k / q + k * k) / a0)


def _sos(rate: int) -> NDArray[np.float64]:
    """Both K-weighting stages as second-order sections."""
    return np.array([[*b, 1.0, *a] for b, a in (_shelf(rate), _rlb(rate))])


def sub_block_energies(x: Energies, rate: int) -> Energies:
    """Mean square of the K-weighted signal per 100 ms sub-block (full sub-blocks only)."""
    size = max(1, round(SUB_BLOCK_SECONDS * rate))
    count = len(x) // size
    if count == 0:
        return np.empty(0, dtype=np.float64)
    sos = _sos(rate)
    weighted = subnormal.filtered(lambda signal: sosfilt(sos, signal), x[: count * size])
    energies: Energies = np.mean((weighted * weighted).reshape(count, size), axis=1)
    return energies


def channel_weights(channels: int) -> tuple[list[float], str]:
    if channels == 1:
        return [1.0], "mono"
    if channels == STEREO_CHANNELS:
        return [1.0, 1.0], "stereo"
    if channels == SURROUND_5_1_CHANNELS:
        return [1.0, 1.0, 1.0, 0.0, 1.41, 1.41], "5.1_wav_order_L_R_C_LFE_Ls_Rs"
    return [1.0] * channels, "assumed_all_front_weight_1"


SILENCE_NOTE = "digital silence: every loudness figure is null (-inf LUFS is not reported)"


def _lufs(energy: Any) -> Any:
    """LKFS of a mean-square energy (scalar or array); -inf for zero."""
    with np.errstate(divide="ignore"):
        return OFFSET + 10 * np.log10(energy)


def max_lufs(window_energies: Energies) -> float | None:
    """Loudness of the loudest window; None when there is no window or every one is digital silence (-inf LUFS,
    which JSON cannot carry)."""
    top = float(np.max(window_energies)) if len(window_energies) else 0.0
    return round(float(_lufs(top)), 2) if top > 0 else None


def _windows(per_sub: Energies, span: int) -> Energies:
    """Mean energy of every span-sub-block window, hop one sub-block."""
    if len(per_sub) < span:
        return np.zeros(0)
    means: Energies = np.convolve(per_sub, np.full(span, 1 / span), mode="valid")
    return means


def integrated(block_energies: Energies) -> tuple[float | None, dict[str, Any]]:
    kept = block_energies[_lufs(block_energies) > ABS_GATE]
    info: dict[str, Any] = {
        "blocks": len(block_energies),
        "absoluteGated": len(kept),
        "relativeGated": 0,
        "relativeThresholdLufs": None,
    }
    if not len(kept):
        return None, info
    threshold = float(_lufs(kept.mean())) + REL_GATE_LU
    final = kept[_lufs(kept) > threshold]
    info.update(relativeGated=len(final), relativeThresholdLufs=round(threshold, 2))
    return float(_lufs(final.mean())), info


def loudness_range(short_term_energies: Energies) -> float | None:
    kept = short_term_energies[_lufs(short_term_energies) > ABS_GATE]
    if not len(kept):
        return None
    levels = _lufs(kept)
    final = levels[levels > float(_lufs(kept.mean())) + LRA_REL_GATE_LU]
    if len(final) < MIN_PERCENTILE_POINTS:
        return None
    low, high = np.percentile(final, [10, 95])
    return float(high - low)


def _record_bin(bins: dict[int, tuple[float, float]], bin_id: int, amp: float, offset_s: float) -> None:
    prev = bins.get(bin_id)
    if prev is None or amp > prev[0]:
        bins[bin_id] = (amp, offset_s)


def _record_over_bins(
    bins: dict[int, tuple[float, float]],
    abs_pos: NDArray[np.int64],
    vals: NDArray[np.float64],
    hop: int,
    up_rate: int,
) -> None:
    bin_ids = abs_pos // hop
    splits = np.flatnonzero(np.diff(bin_ids)) + 1
    starts = np.concatenate(([0], splits))
    ends = np.concatenate((splits, [len(bin_ids)]))
    for s, e in zip(starts, ends, strict=True):
        local = int(np.argmax(vals[s:e]))
        _record_bin(bins, int(bin_ids[s]), float(vals[s + local]), int(abs_pos[s + local]) / up_rate)


def _seed_sample_peaks(
    x: NDArray[np.float64],
    bins: dict[int, tuple[float, float]],
    hop: int,
    up_rate: int,
) -> tuple[float, int]:
    peak = 0.0
    sample_idx = 0
    for start in range(0, len(x), TP_CHUNK):
        chunk = np.abs(x[start : start + TP_CHUNK])
        local_idx = int(np.argmax(chunk))
        local_peak = float(chunk[local_idx])
        if local_peak > peak:
            peak = local_peak
            sample_idx = start + local_idx
        if local_peak > TP_OVER_THRESHOLD:
            over = np.flatnonzero(chunk > TP_OVER_THRESHOLD).astype(np.int64, copy=False)
            _record_over_bins(bins, (start + over) * TP_OVERSAMPLE, chunk[over], hop, up_rate)
    return peak, sample_idx


def _true_peak_profile(
    x: NDArray[np.float64], rate: int
) -> tuple[float, float, float | None, dict[int, tuple[float, float]]]:
    n = len(x)
    if not n:
        return 0.0, 0.0, None, {}
    bins: dict[int, tuple[float, float]] = {}
    up_rate = rate * TP_OVERSAMPLE
    hop = max(1, round(TP_OVER_BIN_SECONDS * up_rate))
    peak, sample_idx = _seed_sample_peaks(x, bins, hop, up_rate)
    if peak == 0.0:
        return 0.0, 0.0, None, {}
    best = peak
    best_seconds = sample_idx / rate
    if n <= 2 * TP_EDGE:
        return peak, best, best_seconds, bins
    edge = TP_EDGE * TP_OVERSAMPLE
    for start in range(0, n - 2 * TP_EDGE, TP_CHUNK):
        seg = x[start : start + TP_CHUNK + 2 * TP_EDGE]
        up = np.abs(resample_poly(seg, TP_OVERSAMPLE, 1)[edge:-edge])
        idx = int(np.argmax(up))
        val = float(up[idx])
        if val > best:
            best = val
            best_seconds = (start + TP_EDGE + idx / TP_OVERSAMPLE) / rate
        if val <= TP_OVER_THRESHOLD:
            continue
        over = np.flatnonzero(up > TP_OVER_THRESHOLD)
        abs_pos = (start + TP_EDGE) * TP_OVERSAMPLE + over.astype(np.int64, copy=False)
        _record_over_bins(bins, abs_pos, up[over], hop, up_rate)
    return peak, best, best_seconds, bins


def _select_overs(channel_bins: list[dict[int, tuple[float, float]]]) -> list[tuple[float, float]]:
    merged: dict[int, tuple[float, float]] = {}
    for bins in channel_bins:
        for bin_id, (amp, offset_s) in bins.items():
            _record_bin(merged, bin_id, amp, offset_s)
    chosen: list[tuple[float, float]] = []
    for amp, offset_s in sorted(merged.values(), key=lambda item: (-item[0], item[1])):
        if any(abs(offset_s - kept_s) < TP_OVER_WINDOW_SECONDS for _, kept_s in chosen):
            continue
        chosen.append((amp, offset_s))
        if len(chosen) >= TP_OVER_MAX:
            break
    chosen.sort(key=lambda item: item[1])
    return chosen


def true_peak(x: NDArray[np.float64]) -> tuple[float, float]:
    peak, best, _, _ = _true_peak_profile(x, 48000)
    return peak, best


def db(value: float) -> float | None:
    """Linear amplitude in dB, rounded to 0.01; None for zero."""
    return round(20 * math.log10(value), 2) if value > 0 else None


def _weighted_sub_blocks(channels: list[NDArray[np.float64]], rate: int) -> Energies:
    """Channel-weighted sum of the K-weighted 100 ms sub-block energies."""
    weights, _ = channel_weights(len(channels))
    summed: Energies = np.sum(
        [w * sub_block_energies(ch, rate) for ch, w in zip(channels, weights, strict=False) if w], axis=0
    )
    return summed


def integrated_lufs(channels: list[NDArray[np.float64]], rate: int) -> float | None:
    """Gated integrated loudness only, rounded to 0.01 (per-window loudness)."""
    value, _ = integrated(_windows(_weighted_sub_blocks(channels, rate), MOMENTARY_SUB))
    return None if value is None else round(value, 2)


def analyze(channels: list[NDArray[np.float64]], rate: int, *, round_peaks: bool = True) -> dict[str, Any]:
    if not channels or not len(channels[0]):
        raise ValueError("no samples to measure")
    seconds = len(channels[0]) / rate
    if seconds > MAX_SECONDS:
        raise ValueError(
            f"loudness is limited to {MAX_SECONDS} s of audio per call (this file has {seconds:.0f} s); use skipSeconds or a shorter capture"
        )
    weights, layout = channel_weights(len(channels))
    weighted = _weighted_sub_blocks(channels, rate)
    momentary = _windows(weighted, MOMENTARY_SUB)
    short = _windows(weighted, SHORT_TERM_SUB)
    value, gating = integrated(momentary)
    lra = loudness_range(short)
    profiles = [_true_peak_profile(ch, rate) for ch in channels]
    sample_peak = max(p for p, _, _, _ in profiles)
    tp = max(t for _, t, _, _ in profiles)
    peak_offset = next((offset for _, t, offset, _ in profiles if t == tp and offset is not None), None)
    overs = _select_overs([bins for _, _, _, bins in profiles])
    out: dict[str, Any] = {
        "integratedLufs": None if value is None else round(value, 2),
        "momentaryMaxLufs": max_lufs(momentary),
        "shortTermMaxLufs": max_lufs(short),
        "loudnessRangeLu": None if lra is None else round(lra, 2),
        "truePeakDbtp": db(tp),
        "truePeakAtSeconds": None if peak_offset is None else (round(peak_offset, 3) if round_peaks else peak_offset),
        "samplePeakDbfs": db(sample_peak),
        "perChannelTruePeakDbtp": [db(t) for _, t, _, _ in profiles],
        "gating": gating,
        **({"silenceNote": SILENCE_NOTE} if sample_peak == 0 else {}),
        "channelWeights": weights,
        "channelLayout": layout,
        "limits": [
            "BS.1770-4 K-weighting and gating; 48 kHz coefficients are the standard's, other rates are bilinear-transform derived.",
            "Mono counts as one front channel (about 3 LU below the same signal played on two speakers). Channel order is assumed to be WAV order; 6 channels use 5.1 weights, other counts weight every channel 1.",
            "integratedLufs is null when no 400 ms block passes the -70 LUFS gate; shortTermMaxLufs and loudnessRangeLu need at least 3 s.",
            "truePeakDbtp is the peak after 4x polyphase-FIR oversampling (scipy resample_poly), not a certified BS.1770 true-peak meter: tones read within about +0.02 dB; wideband content near Nyquist can read up to about 1 dB low, as with any 4x meter.",
            f"At most {MAX_SECONDS} s per call.",
            "The whole file counts (use skipSeconds to drop a warm-up); this is a file measurement, not Bitwig's own meter.",
        ],
    }
    if overs:
        out["truePeakOvers"] = [
            {"t": round(offset_s, 3) if round_peaks else offset_s, "truePeakDbtp": db(amp)} for amp, offset_s in overs
        ]
    return out

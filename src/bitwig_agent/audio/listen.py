"""audio.excerpt and audio.ab: files an agent with audio input can listen to (the optional audio extra)."""

from __future__ import annotations

import json
import random
import struct
from collections.abc import Mapping, Sequence
from itertools import pairwise
from pathlib import Path
from typing import Any

import numpy as np
import soundfile as sf
from numpy.typing import NDArray

from bitwig_agent.analysis.sections import (
    Bound,
    ConstantMeter,
    Section,
    TempoMap,
    tempo_from_args,
)
from bitwig_agent.audio import loudness
from bitwig_agent.audio.source import Signal, Source, WavError, load
from bitwig_agent.errors import bridge_error
from bitwig_agent.protocol.base import Verification

MIN_SEGMENTS = 2
NAMES = ("a", "b")
__all__ = ["WavError", "ab", "excerpt"]
SUBTYPE = "FLOAT"
SAMPLE_BYTES = 4
DEFAULT_BEATS_PER_BAR = 4.0
DEFAULT_SEGMENT_BARS = 4.0
DEFAULT_AB_FADE_MS = 20.0
RIFF_HEADER = struct.Struct("<4sI4s")
CHUNK_HEADER = struct.Struct("<4sI")
Block = NDArray[np.float64]


def invalid(message: str) -> Exception:
    return bridge_error("invalid_params", message)


def rounded(value: float) -> float:
    return round(value, 6)


def _tempo_and_meter(args: Mapping[str, Any]) -> tuple[TempoMap | None, ConstantMeter]:
    return tempo_from_args(args), ConstantMeter(args.get("beatsPerBar", DEFAULT_BEATS_PER_BAR))


def _bound(args: Mapping[str, Any], side: str, meter: ConstantMeter) -> Bound:
    if f"{side}Bar" in args:
        return Bound(meter.beat_of(args[f"{side}Bar"]), "Beat")
    return Bound(args[f"{side}Seconds"], "Seconds")


def _bar_fields(tempo: TempoMap | None, meter: ConstantMeter, start: float, end: float) -> dict[str, float]:
    """startBar and endBar of a span in seconds (fractional inside a bar); empty without a tempo."""
    if tempo is None:
        return {}
    return {"startBar": rounded(meter.bar_of(tempo.beat(start))), "endBar": rounded(meter.bar_of(tempo.beat(end)))}


def _target(out_path: str, name: str, overwrite: bool) -> Path:
    """The file to write: out_path itself (a .wav) or name inside it (a directory); refused when it exists."""
    path = Path(out_path)
    if path.is_dir():
        path /= name
    elif path.suffix.lower() != ".wav":
        raise invalid("outPath must end in .wav or be an existing directory")
    if not path.parent.is_dir():
        raise invalid(f"{path.parent} is not a directory")
    if path.exists() and not overwrite:
        raise bridge_error("target_exists", f"{path} exists; pass overwrite: true to replace it")
    return path


def _ramp(length: int) -> Block:
    """Equal-power rise of length samples; its reverse is the complementary fall (sin² + cos² = 1)."""
    return np.sin((np.arange(length) + 0.5) / length * np.pi / 2) if length else np.zeros(0)


def check_wav(path: Path, frames: int, channels: int, rate: int) -> str | None:
    """Why the file at path is not the WAV that was written (None when RIFF size, chunks, data size and the decoder's
    frame count all agree), reading the header itself and not only through libsndfile."""
    size = path.stat().st_size
    with path.open("rb") as handle:
        riff, total, kind = RIFF_HEADER.unpack(handle.read(RIFF_HEADER.size))
        if riff != b"RIFF" or kind != b"WAVE" or total != size - CHUNK_HEADER.size:
            return f"RIFF size {total} does not match the file size {size}"
        position, data = RIFF_HEADER.size, None
        while position + CHUNK_HEADER.size <= size:
            handle.seek(position)
            chunk, chunk_size = CHUNK_HEADER.unpack(handle.read(CHUNK_HEADER.size))
            data = chunk_size if chunk == b"data" else data
            position += CHUNK_HEADER.size + chunk_size + (chunk_size & 1)
    if position != size:
        return "the chunks do not end at the end of the file"
    if data != frames * channels * SAMPLE_BYTES:
        return f"data chunk holds {data} bytes, expected {frames * channels * SAMPLE_BYTES}"
    info = sf.info(path)
    if (info.frames, info.channels, info.samplerate) != (frames, channels, rate):
        return f"decoder reads {info.frames} frames, {info.channels} channels at {info.samplerate} Hz"
    return None


def write_verified(path: Path, block: Block, rate: int, overwrite: bool) -> None:
    """Write block (frames x channels) beside path, verify it, then move it into place; a file that fails the check
    is deleted and the call fails."""
    if path.exists() and not overwrite:
        raise bridge_error("target_exists", f"{path} exists; pass overwrite: true to replace it")
    part = path.with_name(f".{path.name}.part")
    try:
        sf.write(part, block, rate, format="WAV", subtype=SUBTYPE)
        problem = check_wav(part, len(block), block.shape[1], rate)
        if problem is not None:
            raise bridge_error("job_failed", f"The written WAV failed its readback and was deleted: {problem}")
        part.replace(path)
    finally:
        part.unlink(missing_ok=True)


def _resolve(source: Source, args: Mapping[str, Any], tempo: TempoMap | None, meter: ConstantMeter) -> Section:
    try:
        return Section(None, _bound(args, "start", meter), _bound(args, "end", meter)).resolve(
            0.0, source.frames / source.rate, "Seconds", tempo
        )
    except ValueError as exc:
        raise invalid(str(exc)) from exc


def _fade(block: Block, frames: int) -> None:
    """Rise and fall of up to frames at the two edges of block (frames x channels), in place."""
    length = min(frames, len(block) // 2)
    up = _ramp(length)[:, None]
    block[:length] *= up
    block[len(block) - length :] *= up[::-1]


def excerpt(args: Mapping[str, Any]) -> dict[str, Any]:
    source = load(args["path"])
    tempo, meter = _tempo_and_meter(args)
    section = _resolve(source, args, tempo, meter)
    rate = source.rate
    first, last = (round(v * rate) for v in section.values("Seconds"))
    last = min(last, source.frames)
    if last <= first:
        raise invalid("the span is shorter than one frame")
    mode = args.get("channel", "stereo")
    signals: list[Signal] = (
        [source.signal("left"), source.signal("right")] if mode == "stereo" else [source.signal(mode)]
    )
    block = np.stack([s[first:last] for s in signals], axis=1)
    _fade(block, round(args.get("fadeMs", 0.0) / 1000 * rate))
    start, end = first / rate, last / rate
    name = f"{Path(args['path']).stem}-excerpt-{start:.3f}-{end:.3f}-{mode}.wav"
    path = _target(args["outPath"], name, args.get("overwrite", False))
    write_verified(path, block, rate, args.get("overwrite", False))
    return {
        "outcome": "applied",
        "verification": Verification.FILE_READBACK,
        "path": str(path),
        "source": args["path"],
        "startSeconds": rounded(start),
        "endSeconds": rounded(end),
        "startFrame": first,
        "endFrame": last,
        **_bar_fields(tempo, meter, start, end),
        **section.flags(),
        "channelMode": mode,
        "channels": block.shape[1],
        "sampleRate": rate,
        "frames": len(block),
        "durationSeconds": rounded(len(block) / rate),
    }


def _measure(channels: Sequence[Signal], lo: int, hi: int, rate: int, what: str) -> float:
    value = loudness.integrated_lufs([c[lo:hi] for c in channels], rate)
    if value is None:
        raise invalid(f"{what} is too short or too quiet to measure its loudness (BS.1770 needs 0.4 s above -70 LUFS)")
    return value


def _segment_bounds(
    args: Mapping[str, Any], tempo: TempoMap | None, meter: ConstantMeter, span: tuple[int, int], rate: int
) -> list[int]:
    """Segment edges in source frames from the span start to its end, on bar lines counted from the span start."""
    first, last = span
    if "segmentSeconds" in args:

        def at(k: int) -> float:
            return k * float(args["segmentSeconds"])
    else:
        assert tempo is not None  # the schema requires bpm or tempoChanges with segmentBars or its default
        beat = tempo.beat(first / rate)
        step = args.get("segmentBars", DEFAULT_SEGMENT_BARS) * meter.beats_per_bar

        def at(k: int) -> float:
            return tempo.seconds(beat + k * step) - first / rate

    edges, k = [], 0
    while (edge := first + round(at(k) * rate)) < last:
        edges.append(edge)
        k += 1
    return [*edges, last]


def _gains(args: Mapping[str, Any], a: Source, b: Source, bounds: list[int]) -> tuple[float, float, list[float]]:
    """(a's loudness, b's loudness, gain of b in dB) over the span, and b's gain in each segment."""
    rate = a.rate
    span = (bounds[0], bounds[-1])
    a_lufs = _measure(a.channels, *span, rate, "the span of a")
    b_lufs = _measure(b.channels, *span, rate, "the span of b")
    if args.get("gain", "fixed") == "fixed":
        return a_lufs, b_lufs, [a_lufs - b_lufs] * (len(bounds) - 1)
    pairs = pairwise(bounds)
    return (
        a_lufs,
        b_lufs,
        [
            _measure(a.channels, lo, hi, rate, f"segment {k + 1} of a")
            - _measure(b.channels, lo, hi, rate, f"segment {k + 1} of b")
            for k, (lo, hi) in enumerate(pairs)
        ],
    )


def _mix(
    files: Sequence[Source], order: Sequence[int], gains: Sequence[float], bounds: list[int], fade_ms: float
) -> Block:
    """The output: segment k plays files[order[k % 2]] at its source time with its gain, equal-power crossfaded
    over fade_ms centered on each switch, with the same fade at the two ends."""
    rate = files[0].rate
    first, last = bounds[0], bounds[-1]
    total = last - first
    edge = round(fade_ms / 1000 * rate)
    half = edge // 2
    out = np.zeros((total, len(files[0].channels)))
    for k, (lo, hi) in enumerate(pairwise(bounds)):
        begin = 0 if k == 0 else lo - first - half
        end = total if hi == last else hi - first + half
        envelope = np.ones(end - begin)
        up = _ramp(edge if k == 0 else 2 * half)
        down = _ramp(edge if hi == last else 2 * half)[::-1]
        envelope[: len(up)] *= up
        envelope[len(envelope) - len(down) :] *= down
        side = files[order[k % 2]]
        gain = 10 ** (gains[k] / 20) if order[k % 2] else 1.0
        for c, channel in enumerate(side.channels):
            out[begin:end, c] += channel[first + begin : first + end] * envelope * gain
    return out


def ab(args: Mapping[str, Any]) -> dict[str, Any]:
    a, b = load(args["a"]), load(args["b"])
    if (a.rate, len(a.channels)) != (b.rate, len(b.channels)):
        raise invalid(
            f"a and b differ: {a.rate} Hz x {len(a.channels)} channels against {b.rate} Hz x {len(b.channels)}"
        )
    rate = a.rate
    tempo, meter = _tempo_and_meter(args)
    bounds_s = [_bound(args, side, meter).seconds(tempo) for side in ("start", "end")]
    if bounds_s[0] < 0 or bounds_s[1] > min(a.frames, b.frames) / rate:
        raise invalid(
            f"the span {bounds_s[0]:g}-{bounds_s[1]:g} s must lie inside both files ({min(a.frames, b.frames) / rate:g} s)"
        )
    span = (round(bounds_s[0] * rate), round(bounds_s[1] * rate))
    bounds = _segment_bounds(args, tempo, meter, span, rate)
    fade_ms = args.get("fadeMs", DEFAULT_AB_FADE_MS)
    if len(bounds) <= MIN_SEGMENTS or min(np.diff(bounds)) < fade_ms / 1000 * rate:
        raise invalid("the span must hold at least two segments, each at least fadeMs long")
    a_lufs, b_lufs, gains = _gains(args, a, b, bounds)
    blind = args.get("blind", False)
    order = random.Random(args.get("seed")).choice(([0, 1], [1, 0])) if blind else [0, 1]
    files = (a, b)
    out = _mix(files, order, gains, bounds, fade_ms)
    overwrite = args.get("overwrite", False)
    path = _target(args["outPath"], f"{Path(args['a']).stem}-vs-{Path(args['b']).stem}-ab.wav", overwrite)
    manifest_path = path.with_suffix(".json")
    if manifest_path.exists() and not overwrite:
        raise bridge_error("target_exists", f"{manifest_path} exists; pass overwrite: true to replace it")
    labels = ("X", "Y") if blind else ("A", "B")
    rows = [
        {
            "index": k + 1,
            "label": labels[k % 2],
            "file": args[NAMES[order[k % 2]]],
            "outStartSeconds": rounded((lo - bounds[0]) / rate),
            "outEndSeconds": rounded((hi - bounds[0]) / rate),
            "sourceStartSeconds": rounded(lo / rate),
            "sourceEndSeconds": rounded(hi / rate),
            "gainDb": round(gains[k], 3) if order[k % 2] else 0.0,
            "lufs": round(_measure(files[order[k % 2]].channels, lo, hi, rate, f"segment {k + 1}"), 2),
        }
        for k, (lo, hi) in enumerate(pairwise(bounds))
    ]
    manifest = {
        "path": str(path),
        "labels": {label: args[NAMES[order[i]]] for i, label in enumerate(labels)},
        "gain": args.get("gain", "fixed"),
        "loudness": {
            "aLufs": round(a_lufs, 2),
            "bLufs": round(b_lufs, 2),
            "unit": "LUFS (BS.1770-4 integrated, whole span)",
        },
        "fadeMs": fade_ms,
        "segments": rows,
        "startSeconds": rounded(bounds[0] / rate),
        "endSeconds": rounded(bounds[-1] / rate),
        **_bar_fields(tempo, meter, bounds[0] / rate, bounds[-1] / rate),
        "channels": len(a.channels),
        "sampleRate": rate,
        "frames": len(out),
        "peakDbfs": loudness.db(float(np.max(np.abs(out)))),
    }
    write_verified(path, out, rate, overwrite)
    manifest_path.write_text(json.dumps(manifest, indent=1), encoding="utf-8")
    shown = (
        {k: v for k, v in manifest.items() if k not in ("labels", "loudness", "gain")}
        | {
            "segments": [{k: v for k, v in r.items() if k not in ("file", "gainDb", "lufs")} for r in rows],
            "blind": True,
        }
        if blind
        else manifest
    )
    return {
        "outcome": "applied",
        "verification": Verification.FILE_READBACK,
        **shown,
        "manifest": str(manifest_path),
        **({"note": "Blind: the mapping of X and Y to a and b is only in the manifest file."} if blind else {}),
    }

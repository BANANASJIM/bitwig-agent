"""audio.excerpt and audio.ab: files an agent with audio input can listen to (the optional audio extra)."""

from __future__ import annotations

import errno
import json
import math
import os
import random
import shutil
import struct
import tempfile
from collections.abc import Callable, Mapping, Sequence
from itertools import pairwise
from pathlib import Path
from typing import Any, NamedTuple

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
from bitwig_agent.audio import loudness, monitor
from bitwig_agent.audio.source import Signal, Source, WavError, load
from bitwig_agent.errors import bridge_error
from bitwig_agent.protocol.base import Verification

MIN_SEGMENTS = 2
MAX_SEGMENTS = 10000
LOUDNESS_GATE_SECONDS = loudness.SUB_BLOCK_SECONDS * loudness.MOMENTARY_SUB
FULL_SCALE = 1.0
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


def _target(out_path: str, name: str) -> Path:
    """The WAV to write: out_path itself (a .wav) or name inside it (a directory)."""
    path = Path(out_path)
    if path.is_dir():
        path /= name
    elif path.suffix.lower() != ".wav":
        raise invalid("outPath must end in .wav or be an existing directory")
    if not path.parent.is_dir():
        raise invalid(f"{path.parent} is not a directory")
    return path


def _check_free(paths: Sequence[Path], overwrite: bool) -> None:
    """Every target is refused before anything is written: a directory always, an existing file without overwrite."""
    for path in paths:
        if path.is_dir():
            raise invalid(f"{path} is a directory")
        if path.exists() and not overwrite:
            raise bridge_error("target_exists", f"{path} exists; pass overwrite: true to replace it")


def _ramp(length: int, crossfade: str = "linear") -> Block:
    """Rise of length samples at the sample centers; its reverse is the complementary fall (linear: sums to 1,
    equal_power: sin² + cos² = 1)."""
    x = (np.arange(length) + 0.5) / length if length else np.zeros(0)
    return np.sin(x * np.pi / 2) if crossfade == "equal_power" else x


def check_wav(path: Path, frames: int, channels: int, rate: int) -> str | None:
    """Why the file at path is not the WAV that was written (None when RIFF size, chunks, data size and the decoder's
    frame count and 32-bit float subtype all agree), reading the header itself and not only through libsndfile."""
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
    if (info.frames, info.channels, info.samplerate, info.subtype) != (frames, channels, rate, SUBTYPE):
        return f"decoder reads {info.frames} frames, {info.channels} channels at {info.samplerate} Hz as {info.subtype}"
    return None


def _stage(path: Path, write: Callable[[Path], object]) -> Path:
    """Run write on a new unique file beside path and return it; only this call's file is ever removed."""
    handle, name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".part")
    os.close(handle)
    staged = Path(name)
    try:
        write(staged)
    except BaseException:
        staged.unlink(missing_ok=True)
        raise
    return staged


def _stage_wav(path: Path, block: Block, rate: int) -> Path:
    def write(staged: Path) -> None:
        sf.write(staged, block, rate, format="WAV", subtype=SUBTYPE)
        problem = check_wav(staged, len(block), block.shape[1], rate)
        if problem is not None:
            raise bridge_error("job_failed", f"The written WAV failed its readback and was deleted: {problem}")

    return _stage(path, write)


_LINK_UNSUPPORTED = frozenset(
    code
    for name in ("EPERM", "ENOTSUP", "EOPNOTSUPP", "EXDEV", "EMLINK", "EINVAL")
    if (code := getattr(errno, name, None)) is not None
)


def _copy_exclusive(staged: Path, path: Path) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o666)
    try:
        with os.fdopen(fd, "wb") as dst, staged.open("rb") as src:
            shutil.copyfileobj(src, dst)
    except BaseException:
        path.unlink(missing_ok=True)
        raise


def _place(staged: Path, path: Path, overwrite: bool) -> None:
    """Move a staged file to path: replacing it with overwrite, else only if nothing appeared there meanwhile."""
    if overwrite:
        staged.replace(path)
        return
    try:
        try:
            os.link(staged, path)
        except OSError as exc:
            if exc.errno not in _LINK_UNSUPPORTED:
                raise
            _copy_exclusive(staged, path)
    except FileExistsError as exc:
        raise bridge_error("target_exists", f"{path} exists; pass overwrite: true to replace it") from exc
    finally:
        staged.unlink(missing_ok=True)


def publish(files: Sequence[tuple[Path, Path]], overwrite: bool) -> None:
    """Place each (staged, target) pair; a failure removes this call's temporaries and any target it newly created,
    so a WAV never stays without its manifest."""
    created: list[Path] = []
    try:
        for staged, path in files:
            existed = path.exists()
            _place(staged, path, overwrite)
            if not existed:
                created.append(path)
    except BaseException:
        for path in created:
            path.unlink(missing_ok=True)
        raise
    finally:
        for staged, _ in files:
            staged.unlink(missing_ok=True)


def _resolve(source: Source, args: Mapping[str, Any], tempo: TempoMap | None, meter: ConstantMeter) -> Section:
    try:
        return Section(None, _bound(args, "start", meter), _bound(args, "end", meter)).resolve(
            0.0, source.frames / source.rate, "Seconds", tempo
        )
    except ValueError as exc:
        raise invalid(str(exc)) from exc


def _fade(block: Block, frames: int) -> None:
    """Linear rise and fall of up to frames at the two edges of block (frames x channels), in place."""
    length = min(frames, len(block) // 2)
    up = _ramp(length)[:, None]
    block[:length] *= up
    block[len(block) - length :] *= up[::-1]


def excerpt(args: Mapping[str, Any]) -> dict[str, Any]:
    source = load(args["path"])
    setting = monitor.resolve(args)
    heard = source.channels
    if setting is not None:
        source = monitor.monitored(source, setting)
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
    if setting is not None:
        block *= 10 ** (setting.gainDb / 20)
    written = block.astype(np.float32)
    peak = float(np.max(np.abs(written)))
    start, end = first / rate, last / rate
    name = f"{Path(args['path']).stem}-excerpt-{start:.3f}-{end:.3f}-{mode}.wav"
    path = _target(args["outPath"], name)
    overwrite = args.get("overwrite", False)
    _check_free([path], overwrite)
    publish([(_stage_wav(path, block, rate), path)], overwrite)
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
        **(
            {}
            if setting is None
            else {
                "monitor": monitor.describe(
                    setting,
                    len(heard),
                    monitor.layout(setting, block.shape[1], mode == "stereo"),
                )
                | {"silent": not written.any()},
                "peakDbfs": loudness.db(peak),
                "warnings": _peak_warnings(peak),
            }
        ),
    }


def _lufs(channels: Sequence[Signal], lo: int, hi: int, rate: int) -> float | None:
    """Integrated loudness of frames lo..hi; None under the 400 ms gate block or when nothing passes the gates."""
    if hi - lo < math.ceil(LOUDNESS_GATE_SECONDS * rate):
        return None
    return loudness.integrated_lufs([c[lo:hi] for c in channels], rate)


def _measure(channels: Sequence[Signal], lo: int, hi: int, rate: int, what: str) -> float:
    value = _lufs(channels, lo, hi, rate)
    if value is None:
        raise invalid(
            f"{what} cannot be loudness-matched (loudness cannot be measured): it is under {LOUDNESS_GATE_SECONDS:g} s or silent (BS.1770 needs 0.4 s above -70 LUFS)"
        )
    return value


def _segment_edges(
    args: Mapping[str, Any], tempo: TempoMap | None, meter: ConstantMeter, rate: int, fade_ms: float
) -> list[int]:
    """Segment edges as frames in span time, each rounded once from its exact position: the span start and every
    segment length counted from the unrounded start, bar lines in beats when a tempo places them."""
    start, end = _bound(args, "start", meter), _bound(args, "end", meter)
    first, last = round(start.seconds(tempo) * rate), round(end.seconds(tempo) * rate)
    if "segmentSeconds" in args:
        start_s = start.seconds(tempo)

        def at(k: int) -> float:
            return start_s + k * float(args["segmentSeconds"])
    else:
        assert tempo is not None  # the schema requires bpm or tempoChanges with segmentBars or its default
        beat = start.beat(tempo)
        step = args.get("segmentBars", DEFAULT_SEGMENT_BARS) * meter.beats_per_bar

        def at(k: int) -> float:
            return tempo.seconds(beat + k * step)

    shortest = max(1, round(fade_ms / 1000 * rate))
    edges = [first]
    while (edge := round(at(len(edges)) * rate)) < last:
        if edge - edges[-1] < shortest or len(edges) >= MAX_SEGMENTS:
            raise invalid(f"segments must be at least fadeMs (and one frame) long and at most {MAX_SEGMENTS}")
        edges.append(edge)
    if last - edges[-1] < shortest or len(edges) < MIN_SEGMENTS:
        raise invalid("the span must hold at least two segments, each at least fadeMs long")
    return [*edges, last]


def _pieces(mode: str, edges: Sequence[int]) -> list[tuple[int, int, int, int]]:
    """(segment index, position in the pair, lo, hi) in playing order: alternate switches at each edge, replay plays
    the same segment from the first and then the second."""
    segments = list(pairwise(edges))
    if mode == "replay":
        return [(k, pos, lo, hi) for k, (lo, hi) in enumerate(segments) for pos in (0, 1)]
    return [(k, k % 2, lo, hi) for k, (lo, hi) in enumerate(segments)]


def _gains(
    args: Mapping[str, Any], files: Sequence[Source], offsets: Sequence[int], edges: Sequence[int]
) -> tuple[float, float, list[float]]:
    """(a's loudness, b's loudness) over the span and b's gain in dB per segment, from the integrated loudness."""
    rate = files[0].rate
    heard = " after the monitor simulation" if "monitor" in args else ""
    whole = [
        _measure(f.channels, edges[0] + o, edges[-1] + o, rate, f"the span of {name}{heard}")
        for f, o, name in zip(files, offsets, NAMES, strict=True)
    ]
    if args.get("gain", "fixed") == "fixed":
        return whole[0], whole[1], [whole[0] - whole[1]] * (len(edges) - 1)
    return (
        whole[0],
        whole[1],
        [
            _measure(files[0].channels, lo + offsets[0], hi + offsets[0], rate, f"segment {k + 1} of a{heard}")
            - _measure(files[1].channels, lo + offsets[1], hi + offsets[1], rate, f"segment {k + 1} of b{heard}")
            for k, (lo, hi) in enumerate(pairwise(edges))
        ],
    )


def _read(channel: Signal, lo: int, hi: int) -> Block:
    """Frames lo..hi of channel, zeros where the file does not reach."""
    out = np.zeros(hi - lo)
    begin, end = max(lo, 0), min(hi, len(channel))
    if end > begin:
        out[begin - lo : end - lo] = channel[begin:end]
    return out


class Setup(NamedTuple):
    """How the pieces are played: the file at each pair position, each file's offset, b's gain per segment, the
    crossfade length in ms and its kind."""

    order: Sequence[int]
    offsets: Sequence[int]
    gains: Sequence[float]
    fade_ms: float
    kind: str


def _mix(files: Sequence[Source], plan: Sequence[tuple[int, int, int, int]], setup: Setup) -> Block:
    """The output: each piece of the plan plays files[order[pos]] at its span time (plus that file's offset) with
    its gain, crossfaded over fade_ms centered on each switch, with an edge fade of the same length at the two ends."""
    order, offsets, gains, fade_ms, kind = setup
    rate = files[0].rate
    edge = round(fade_ms / 1000 * rate)
    half = edge // 2
    total = sum(hi - lo for _, _, lo, hi in plan)
    out = np.zeros((total, len(files[0].channels)))
    position = 0
    for n, (k, pos, lo, hi) in enumerate(plan):
        file = order[pos]
        begin = 0 if n == 0 else position - half
        end = total if n == len(plan) - 1 else position + hi - lo + half
        envelope = np.ones(end - begin)
        up = _ramp(edge if n == 0 else 2 * half, kind)
        down = _ramp(edge if n == len(plan) - 1 else 2 * half, kind)[::-1]
        envelope[: len(up)] *= up
        envelope[len(envelope) - len(down) :] *= down
        gain = 10 ** (gains[k] / 20) if file else 1.0
        source = lo - position + offsets[file]
        for c, channel in enumerate(files[file].channels):
            out[begin:end, c] += _read(channel, source + begin, source + end) * envelope * gain
        position += hi - lo
    return out


def _frames_of(source: Source, offset: int, edges: Sequence[int]) -> bool:
    return edges[0] + offset >= 0 and edges[-1] + offset <= source.frames


def _peak_warnings(peak: float) -> list[str]:
    if peak <= FULL_SCALE:
        return []
    return [f"The output peaks at {loudness.db(peak)} dBFS, above full scale: a fixed-point player will clip it."]


def ab(args: Mapping[str, Any]) -> dict[str, Any]:
    a, b = load(args["a"]), load(args["b"])
    if (a.rate, len(a.channels)) != (b.rate, len(b.channels)):
        raise invalid(
            f"a and b differ: {a.rate} Hz x {len(a.channels)} channels against {b.rate} Hz x {len(b.channels)}"
        )
    setting = monitor.resolve(args)
    files = (a, b) if setting is None else (monitor.monitored(a, setting), monitor.monitored(b, setting))
    rate = a.rate
    tempo, meter = _tempo_and_meter(args)
    fade_ms = args.get("fadeMs", DEFAULT_AB_FADE_MS)
    edges = _segment_edges(args, tempo, meter, rate, fade_ms)
    offsets = [round(args.get(f"{n}OffsetSeconds", 0.0) * rate) for n in NAMES]
    for name, source, offset in zip(NAMES, files, offsets, strict=True):
        if not _frames_of(source, offset, edges):
            raise invalid(
                f"the span (frames {edges[0]}-{edges[-1]}, offset {offset}) must lie inside {name} ({source.frames} frames)"
            )
    mode = args.get("mode", "alternate")
    gain_mode = args.get("gain", "fixed")
    a_lufs, b_lufs, gains = _gains(args, files, offsets, edges)
    plan = _pieces(mode, edges)
    blind = args.get("blind", False)
    order = random.Random(args.get("seed")).choice(([0, 1], [1, 0])) if blind else [0, 1]
    out = _mix(files, plan, Setup(order, offsets, gains, fade_ms, args.get("crossfade", "linear")))
    if setting is not None:
        out *= 10 ** (setting.gainDb / 20)
    overwrite = args.get("overwrite", False)
    path = _target(args["outPath"], f"{Path(args['a']).stem}-vs-{Path(args['b']).stem}-ab.wav")
    manifest_path = path.with_suffix(".json")
    labels = ("X", "Y") if blind else ("A", "B")
    rows = []
    position = 0
    for n, (k, pos, lo, hi) in enumerate(plan):
        file = order[pos]
        shifted = (lo + offsets[file], hi + offsets[file])
        lufs = _lufs(files[file].channels, *shifted, rate)
        rows.append(
            {
                "index": n + 1,
                "label": labels[pos],
                "file": args[NAMES[file]],
                "outStartSeconds": rounded(position / rate),
                "outEndSeconds": rounded((position + hi - lo) / rate),
                "outStartFrame": position,
                "outEndFrame": position + hi - lo,
                "sourceStartFrame": shifted[0],
                "sourceEndFrame": shifted[1],
                "sourceStartSeconds": rounded(shifted[0] / rate),
                "sourceEndSeconds": rounded(shifted[1] / rate),
                "gainDb": round(gains[k], 3) if file else 0.0,
                "lufs": None if lufs is None else round(lufs, 2),
            }
        )
        position += hi - lo
    peak = float(np.max(np.abs(out)))
    warnings = _peak_warnings(peak)
    manifest = {
        "path": str(path),
        "mode": mode,
        "crossfade": args.get("crossfade", "linear"),
        "labels": {label: args[NAMES[order[i]]] for i, label in enumerate(labels)},
        "gain": gain_mode,
        "offsetsSeconds": {n: rounded(o / rate) for n, o in zip(NAMES, offsets, strict=True)},
        "loudness": {
            "aLufs": round(a_lufs, 2),
            "bLufs": round(b_lufs, 2),
            "unit": "LUFS (BS.1770-4 integrated, whole span)",
        },
        "fadeMs": fade_ms,
        "segments": rows,
        "startSeconds": rounded(edges[0] / rate),
        "endSeconds": rounded(edges[-1] / rate),
        **_bar_fields(tempo, meter, edges[0] / rate, edges[-1] / rate),
        "channels": out.shape[1],
        "sampleRate": rate,
        "frames": len(out),
        **(
            {}
            if setting is None
            else {"monitor": monitor.describe(setting, len(a.channels), monitor.layout(setting, out.shape[1]))}
        ),
        "peakDbfs": loudness.db(peak),
        "warnings": warnings,
    }
    _check_free([path, manifest_path], overwrite)
    staged_wav = _stage_wav(path, out, rate)
    try:
        staged_manifest = _stage(
            manifest_path, lambda p: p.write_text(json.dumps(manifest, indent=1), encoding="utf-8")
        )
    except BaseException:
        staged_wav.unlink(missing_ok=True)
        raise
    publish([(staged_wav, path), (staged_manifest, manifest_path)], overwrite)
    hidden = ("file", "gainDb", "lufs", "sourceStartFrame", "sourceEndFrame", "sourceStartSeconds", "sourceEndSeconds")
    shown = (
        {k: v for k, v in manifest.items() if k not in ("labels", "loudness", "gain", "offsetsSeconds")}
        | {"segments": [{k: v for k, v in r.items() if k not in hidden} for r in rows], "blind": True}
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

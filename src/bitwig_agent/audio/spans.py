"""Cutting a decoded file to a section: the audio side of the shared sections layer (bitwig_agent.analysis)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from bitwig_agent.analysis.sections import Section, TempoMap
from bitwig_agent.audio.source import Signal, Source, WavError


@dataclass(frozen=True)
class Clip:
    """One section of a decoded file, the input of every audio metric. signal is the analyzed channel over the whole
    file: head (file start to section end) serves detectors that look back past the section start, body the rest."""

    source: Source
    signal: Signal
    start_seconds: float
    start: int
    end: int
    tempo: TempoMap | None = None
    reference: tuple[int, Signal] | None = None  # (rate, samples) of the reference file over the same seconds

    @property
    def rate(self) -> int:
        return self.source.rate

    @property
    def head(self) -> Signal:
        return self.signal[: self.end]

    @property
    def body(self) -> Signal:
        return self.signal[self.start : self.end]

    @property
    def channels(self) -> list[Signal]:
        return [ch[self.start : self.end] for ch in self.source.channels]

    def beat(self, seconds: float) -> float:
        assert self.tempo is not None  # the schema requires bpm wherever a beat is reported
        return self.tempo.beat(seconds)


def cut(
    source: Source, signal: Signal, section: Section, tempo: TempoMap | None, reference: tuple[int, Signal] | None
) -> Clip:
    """The clip of section; an end past the file is clamped (span_fields reports endClamped). reference is another
    file's (rate, analyzed channel), cut to the same seconds."""
    rate = source.rate
    start_seconds = 0.0 if section.start is None else section.start.seconds(tempo)
    start = int(start_seconds * rate)
    end = source.frames if section.end is None else min(source.frames, int(section.end.seconds(tempo) * rate))
    if start < 0:
        raise WavError(f"{section.label} starts before the file (offsetBeats is the beat at the first sample)")
    if start >= source.frames:
        raise WavError(f"{section.label} starts beyond the end of the file")
    if end <= start:
        raise WavError(f"{section.label} ends before it starts")
    ref = None
    if reference is not None:
        ref_rate, ref_signal = reference
        begin = int(start_seconds * ref_rate)
        ref = (ref_rate, ref_signal[begin : begin + int((end - start) / rate * ref_rate)])
    return Clip(source, signal, start_seconds, start, end, tempo, ref)


def span_fields(section: Section, clip: Clip) -> dict[str, Any]:
    """The section as requested plus the seconds actually analyzed."""
    out = {
        **section.fields(),
        "startSeconds": round(clip.start / clip.rate, 3),
        "endSeconds": round(clip.end / clip.rate, 3),
    }
    if section.end is not None and clip.end < int(section.end.seconds(clip.tempo) * clip.rate):
        out["endClamped"] = True
    return out

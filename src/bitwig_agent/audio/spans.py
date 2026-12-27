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
    clamped: tuple[str, ...] = ()  # the sides of the section the file's extent clamped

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
    """The clip of section, resolved onto the file by the core's one clamping rule (Section.resolve: a section past
    either end is clamped and says so, one outside the file or empty is refused). reference is another file's (rate,
    analyzed channel), cut to the same seconds."""
    rate = source.rate
    duration = source.frames / rate
    try:
        resolved = section.resolve(0.0, duration, "Seconds", tempo)
    except ValueError as exc:
        raise WavError(str(exc)) from exc
    start_seconds, end_seconds = resolved.values("Seconds")
    start = int(start_seconds * rate)
    if section.end is None or "end" in resolved.clamped or end_seconds >= duration:
        end = source.frames
    else:
        end = min(source.frames, int(end_seconds * rate))
    if end <= start:
        raise WavError(f"{section.label} is shorter than one sample")
    ref = None
    if reference is not None:
        ref_rate, ref_signal = reference
        begin = int(start_seconds * ref_rate)
        ref = (ref_rate, ref_signal[begin : begin + (end - start) * ref_rate // rate])
    return Clip(source, signal, start_seconds, start, end, tempo, ref, resolved.clamped)


def span_fields(section: Section, clip: Clip) -> dict[str, Any]:
    """The section as requested, the seconds actually analyzed and the sides the file clamped."""
    return {
        **section.fields(),
        "startSeconds": round(clip.start / clip.rate, 3),
        "endSeconds": round(clip.end / clip.rate, 3),
        **{f"{side}Clamped": True for side in clip.clamped},
    }

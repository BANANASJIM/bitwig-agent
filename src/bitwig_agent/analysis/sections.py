"""Sections in beats or seconds, independent of what is measured."""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal, Protocol

from bitwig_agent.protocol.base import InputError

Unit = Literal["Beat", "Seconds"]
SPAN_KEYS = ("startBeat", "endBeat", "startSeconds", "endSeconds")


class TempoMap(Protocol):
    def seconds(self, beat: float) -> float: ...

    def beat(self, seconds: float) -> float: ...


@dataclass(frozen=True)
class ConstantTempo:
    """One tempo; offset_beats is the beat at second 0 (negative for a lead-in before beat 0)."""

    bpm: float
    offset_beats: float = 0.0

    def seconds(self, beat: float) -> float:
        return (beat - self.offset_beats) * 60 / self.bpm

    def beat(self, seconds: float) -> float:
        return seconds * self.bpm / 60 + self.offset_beats


@dataclass(frozen=True)
class PiecewiseTempo:
    """Tempo changes [(beat, bpm)] in beat order, each holding until the next (the first also before it);
    offset_beats is the beat at second 0, as for ConstantTempo."""

    changes: tuple[tuple[float, float], ...]
    offset_beats: float = 0.0

    def _elapsed(self, beat: float) -> float:
        """Seconds from beat 0 to beat (negative before it)."""
        first_beat, first_bpm = self.changes[0]
        if beat <= first_beat:
            return beat * 60 / first_bpm
        total = first_beat * 60 / first_bpm
        bounds = [b for b, _ in self.changes[1:]] + [math.inf]
        for (start, bpm), stop in zip(self.changes, bounds, strict=True):
            total += (min(beat, stop) - start) * 60 / bpm
            if beat <= stop:
                break
        return total

    def seconds(self, beat: float) -> float:
        return self._elapsed(beat) - self._elapsed(self.offset_beats)

    def beat(self, seconds: float) -> float:
        target = seconds + self._elapsed(self.offset_beats)
        first_beat, first_bpm = self.changes[0]
        if target <= self._elapsed(first_beat):
            return target * first_bpm / 60
        bounds = [b for b, _ in self.changes[1:]] + [math.inf]
        for (start, bpm), stop in zip(self.changes, bounds, strict=True):
            if target <= self._elapsed(stop):
                return start + (target - self._elapsed(start)) * bpm / 60
        raise AssertionError("unreachable: the last segment is open-ended")  # pragma: no cover


class Meter(Protocol):
    """Where bars fall: the bar grid every per-bar row uses (one meter today; a meter map can implement it later)."""

    def bars(self, start: float, end: float) -> list[Bar]: ...

    def bar_of(self, beat: float) -> float: ...

    def beat_of(self, bar: float) -> float: ...


@dataclass(frozen=True)
class ConstantMeter:
    """One time signature throughout; bar 1 starts at origin_beat (4 for a one-bar 4/4 lead-in, which is bar 0)."""

    beats_per_bar: float = 4.0
    origin_beat: float = 0.0

    def bars(self, start: float, end: float) -> list[Bar]:
        return bars(start, end, self.beats_per_bar, self.origin_beat)

    def bar_of(self, beat: float) -> float:
        """The bar position of a beat, 1 at origin_beat; fractional inside a bar."""
        return 1 + (beat - self.origin_beat) / self.beats_per_bar

    def beat_of(self, bar: float) -> float:
        return self.origin_beat + (bar - 1) * self.beats_per_bar


@dataclass(frozen=True)
class Bound:
    value: float
    unit: Unit

    def seconds(self, tempo: TempoMap | None) -> float:
        if self.unit == "Seconds":
            return self.value
        if tempo is None:
            raise InputError("a bound in beats needs a tempo")
        return tempo.seconds(self.value)

    def beat(self, tempo: TempoMap | None) -> float:
        if self.unit == "Beat":
            return self.value
        if tempo is None:
            raise InputError("a bound in seconds needs a tempo")
        return tempo.beat(self.value)


@dataclass(frozen=True)
class Section:
    """A named stretch; a missing start is the beginning, a missing end the end of the input."""

    name: str | None = None
    start: Bound | None = None
    end: Bound | None = None
    clamped: tuple[str, ...] = ()  # the sides ("start", "end") resolve moved onto the input's extent

    @property
    def label(self) -> str:
        """Names the section in an error."""
        return "the span" if self.name is None else f"section {self.name!r}"

    def fields(self) -> dict[str, Any]:
        """The section as requested, echoed in a result: name and bounds under their argument names."""
        out: dict[str, Any] = {} if self.name is None else {"name": self.name}
        for side, bound in (("start", self.start), ("end", self.end)):
            if bound is not None:
                out[f"{side}{bound.unit}"] = bound.value
        return {**out, **self.flags()}

    def values(self, unit: Unit) -> tuple[float, float]:
        """The two bound values of a section resolve put in unit."""
        if self.start is None or self.end is None or {self.start.unit, self.end.unit} != {unit}:
            raise ValueError(f"{self.label} is not resolved to {unit.lower()}s")
        return self.start.value, self.end.value

    def flags(self) -> dict[str, bool]:
        """startClamped/endClamped for each side resolve clamped."""
        return {f"{side}Clamped": True for side in self.clamped}

    def resolve(self, start: float, end: float, unit: Unit, tempo: TempoMap | None) -> Section:
        """The section with both bounds in unit on an input that spans [start, end): a missing bound is the
        input's, a bound past either end is clamped onto it (recorded in clamped, echoed as startClamped or
        endClamped). ValueError when the section is empty or lies outside the input, or a bound needs a tempo
        there is none of. The one clamping rule every analysis tool uses."""
        convert = Bound.seconds if unit == "Seconds" else Bound.beat
        units = "seconds" if unit == "Seconds" else "beats"
        low = start if self.start is None else convert(self.start, tempo)
        high = end if self.end is None else convert(self.end, tempo)
        if low >= end or high <= start:
            raise ValueError(f"{self.label} ({low:g}-{high:g}) lies outside the input ({start:g}-{end:g} {units})")
        if high <= low:
            raise ValueError(f"{self.label} is empty: it ends at {high:g}, not after its start {low:g} ({units})")
        clamped = tuple(side for side, out in (("start", low < start), ("end", high > end)) if out)
        return Section(self.name, Bound(max(low, start), unit), Bound(min(high, end), unit), clamped)


@dataclass(frozen=True)
class Bar:
    """Bar number (bar 1 starts at the meter's origin, beat 0 by default) and its beats."""

    number: int
    start: float
    end: float

    def fields(self) -> dict[str, Any]:
        """The key of a bars[] row; rows of different metrics join on bar."""
        return {"bar": self.number, "startBeat": self.start, "endBeat": self.end}


BAR_EPSILON = 1e-3  # beats: a bound one sample off a bar line still counts as on it


def bars(start_beat: float, end_beat: float, beats_per_bar: float = 4.0, origin_beat: float = 0.0) -> list[Bar]:
    """The full bars between two beats, on the grid of bar 1 at origin_beat (one meter throughout; bars before the
    origin are numbered 0, -1, ...)."""
    first = math.ceil((start_beat - origin_beat) / beats_per_bar - BAR_EPSILON / beats_per_bar)
    out = []
    k = first
    while origin_beat + (k + 1) * beats_per_bar <= end_beat + BAR_EPSILON:
        out.append(Bar(k + 1, origin_beat + k * beats_per_bar, origin_beat + (k + 1) * beats_per_bar))
        k += 1
    return out


def _bound(item: Mapping[str, Any], side: str) -> Bound | None:
    given = [
        Bound(float(item[f"{side}{unit}"]), unit)
        for unit in ("Beat", "Seconds")
        if item.get(f"{side}{unit}") is not None
    ]
    if len(given) > 1:
        raise InputError(f"give {side}Beat or {side}Seconds, not both")
    return given[0] if given else None


def sections_from_args(args: Mapping[str, Any]) -> list[Section]:
    """The sections the arguments name (``sections[]``, else one top-level ``start*``/``end*`` span); empty when none."""
    if "sections" in args:
        return [Section(s["name"], _bound(s, "start"), _bound(s, "end")) for s in args["sections"]]
    if any(k in args for k in SPAN_KEYS):
        return [Section(None, _bound(args, "start"), _bound(args, "end"))]
    return []


def tempo_from_args(args: Mapping[str, Any]) -> TempoMap | None:
    """The tempo map bpm or tempoChanges (with offsetBeats) name; None when the arguments give neither."""
    offset = args.get("offsetBeats", 0.0)
    if "tempoChanges" in args:
        return PiecewiseTempo(tuple((float(b), float(bpm)) for b, bpm in args["tempoChanges"]), offset)
    return ConstantTempo(args["bpm"], offset) if "bpm" in args else None


def tempo_to_args(tempo: TempoMap, *, include_offset: bool = False) -> dict[str, Any]:
    if isinstance(tempo, ConstantTempo):
        out: dict[str, Any] = {"bpm": tempo.bpm}
        offset = tempo.offset_beats
    elif isinstance(tempo, PiecewiseTempo):
        out = {"tempoChanges": [[beat, bpm] for beat, bpm in tempo.changes]}
        offset = tempo.offset_beats
    else:
        raise TypeError(f"Unsupported tempo map: {type(tempo).__name__}")
    if include_offset:
        out["offsetBeats"] = offset
    return out

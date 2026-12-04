"""Sections in beats or seconds, independent of what is measured."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal, Protocol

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
class Bound:
    value: float
    unit: Unit

    def seconds(self, tempo: TempoMap | None) -> float:
        if self.unit == "Seconds":
            return self.value
        if tempo is None:
            raise ValueError("a bound in beats needs a tempo")
        return tempo.seconds(self.value)

    def beat(self, tempo: TempoMap | None) -> float:
        if self.unit == "Beat":
            return self.value
        if tempo is None:
            raise ValueError("a bound in seconds needs a tempo")
        return tempo.beat(self.value)


@dataclass(frozen=True)
class Section:
    """A named stretch; a missing start is the beginning, a missing end the end of the input."""

    name: str | None = None
    start: Bound | None = None
    end: Bound | None = None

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
        return out


def _bound(item: Mapping[str, Any], side: str) -> Bound | None:
    for unit in ("Beat", "Seconds"):
        if item.get(f"{side}{unit}") is not None:
            return Bound(float(item[f"{side}{unit}"]), unit)
    return None


def sections_from_args(args: Mapping[str, Any]) -> list[Section]:
    """The sections the arguments name (``sections[]``, else one top-level ``start*``/``end*`` span); empty when none."""
    if "sections" in args:
        return [Section(s["name"], _bound(s, "start"), _bound(s, "end")) for s in args["sections"]]
    if any(k in args for k in SPAN_KEYS):
        return [Section(None, _bound(args, "start"), _bound(args, "end"))]
    return []

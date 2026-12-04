"""The neutral song model every metric reads: tracks with notes on the timeline, clip regions and sections in beats.

Beats are quarter notes from the arrangement start (beat 0). Bars follow one constant meter from beat 0: bar n (1-based)
spans [(n - 1) * beats_per_bar, n * beats_per_bar). Tempo is one constant bpm, or None when unknown.
"""

from __future__ import annotations

import math
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any, Literal

TrackKind = Literal["instrument", "audio", "other"]


@dataclass(frozen=True)
class Note:
    start: float
    duration: float
    pitch: int
    velocity: int
    channel: int = 0
    chance: float | None = None  # probability the note plays (Bitwig rolls it per pass); None = always
    velocity_spread: float | None = None  # random velocity range 0..1 around velocity; None = none

    @property
    def end(self) -> float:
        return self.start + self.duration


@dataclass(frozen=True)
class Region:
    """A clip's span on the timeline (audio or MIDI)."""

    start: float
    end: float


@dataclass(frozen=True)
class Track:
    id: str
    name: str
    kind: TrackKind
    notes: tuple[Note, ...] = ()
    regions: tuple[Region, ...] = ()
    drums: bool = False  # notes are drum hits, not pitches (a Drum Machine on the track, or MIDI channel 10)

    @property
    def pitched(self) -> bool:
        return bool(self.notes) and not self.drums

    def sounding(self, start: float, end: float) -> bool:
        """Whether anything of the track plays in [start, end): a note for an instrument track, a region otherwise."""
        if self.kind == "instrument":
            return any(n.start < end and n.end > start for n in self.notes)
        return any(r.start < end and r.end > start for r in self.regions)


@dataclass(frozen=True)
class Section:
    name: str
    start: float
    end: float

    @property
    def length(self) -> float:
        return self.end - self.start


@dataclass(frozen=True)
class Bar:
    number: int  # 1-based
    start: float
    end: float


@dataclass(frozen=True)
class Song:
    tracks: tuple[Track, ...]
    sections: tuple[Section, ...]
    beats_per_bar: float
    bpm: float | None
    end: float  # the end of the last note or region, rounded up to a whole bar
    source: dict[str, Any] = field(default_factory=dict)  # provenance: where the data came from and what was left out

    def bars(self, start: float = 0.0, end: float | None = None) -> Iterator[Bar]:
        """The bars that start in [start, end) (default the whole song)."""
        stop = self.end if end is None else end
        first = math.ceil(start / self.beats_per_bar - 1e-9)
        number = first
        while number * self.beats_per_bar < stop - 1e-9:
            yield Bar(number + 1, number * self.beats_per_bar, (number + 1) * self.beats_per_bar)
            number += 1

    def bar_of(self, beat: float) -> float:
        """The 1-based bar position of a beat; fractional inside a bar."""
        return 1 + beat / self.beats_per_bar

    def seconds(self, beat: float) -> float | None:
        return None if self.bpm is None else beat * 60 / self.bpm

    def section_at(self, beat: float) -> Section | None:
        return next((s for s in self.sections if s.start <= beat < s.end), None)


def song_end(tracks: tuple[Track, ...] | list[Track], beats_per_bar: float) -> float:
    """The end of the last note or region, rounded up to a whole bar (one bar for an empty song)."""
    last = max(
        [n.end for t in tracks for n in t.notes] + [r.end for t in tracks for r in t.regions] + [0.0],
    )
    return max(1, math.ceil(last / beats_per_bar - 1e-9)) * beats_per_bar


def sections_from_markers(markers: list[tuple[str, float]], end: float) -> tuple[Section, ...]:
    """Each cue marker starts a section that runs to the next marker (the last to the song end). Material before the
    first marker is a section named "(start)"; without markers the whole song is one section named "(song)"."""
    points = sorted((beat, name) for name, beat in markers if beat < end)
    if not points:
        return (Section("(song)", 0.0, end),)
    if points[0][0] > 0:
        points.insert(0, (0.0, "(start)"))
    bounds = [beat for beat, _ in points[1:]] + [end]
    return tuple(Section(name, beat, stop) for (beat, name), stop in zip(points, bounds, strict=True) if stop > beat)

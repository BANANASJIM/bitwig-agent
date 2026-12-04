"""The neutral song model every metric reads: tracks with notes on the timeline, clip regions and sections in beats.

Beats are quarter notes from the arrangement start (beat 0). Bars follow one constant meter from beat 0: bar n (1-based)
spans [(n - 1) * beats_per_bar, n * beats_per_bar). Seconds come from the shared analysis core's tempo map (one constant
tempo here), or are None when the tempo is unknown. Sections are resolved to beats here; the shared core's
`analysis.sections.Section` is how a caller names them.
"""

from __future__ import annotations

import math
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from typing import Any, Literal

from bitwig_agent.analysis.sections import TempoMap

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
class SongSection:
    """A section resolved to beats on the song's timeline."""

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
    sections: tuple[SongSection, ...]
    beats_per_bar: float
    tempo: TempoMap | None
    end: float  # the end of the last note or region, rounded up to a whole bar
    source: dict[str, Any] = field(default_factory=dict)  # provenance: where the data came from and what was left out
    start: float = 0.0  # where the analyzed stretch begins (a span crops the song)

    def bars(self) -> Iterator[Bar]:
        """The whole bars that start in [start, end), each cut at end."""
        first = math.ceil(self.start / self.beats_per_bar - 1e-9)
        number = first
        while number * self.beats_per_bar < self.end - 1e-9:
            yield Bar(number + 1, number * self.beats_per_bar, min(self.end, (number + 1) * self.beats_per_bar))
            number += 1

    def bar_of(self, beat: float) -> float:
        """The 1-based bar position of a beat; fractional inside a bar."""
        return 1 + beat / self.beats_per_bar

    def seconds(self, beat: float) -> float | None:
        return None if self.tempo is None else self.tempo.seconds(beat)


def song_end(tracks: tuple[Track, ...] | list[Track], beats_per_bar: float) -> float:
    """The end of the last note or region, rounded up to a whole bar (one bar for an empty song)."""
    last = max(
        [n.end for t in tracks for n in t.notes] + [r.end for t in tracks for r in t.regions] + [0.0],
    )
    return max(1, math.ceil(last / beats_per_bar - 1e-9)) * beats_per_bar


def sections_from_markers(markers: list[tuple[str, float]], end: float) -> tuple[SongSection, ...]:
    """Each cue marker starts a section that runs to the next marker (the last to the song end). Material before the
    first marker is a section named "(start)"; without markers the whole song is one section named "(song)"."""
    points = sorted((beat, name) for name, beat in markers if beat < end)
    if not points:
        return (SongSection("(song)", 0.0, end),)
    if points[0][0] > 0:
        points.insert(0, (0.0, "(start)"))
    bounds = [beat for beat, _ in points[1:]] + [end]
    return tuple(
        SongSection(name, beat, stop) for (beat, name), stop in zip(points, bounds, strict=True) if stop > beat
    )


def crop(song: Song, start: float, end: float) -> Song:
    """The song inside [start, end): notes that start there (cut at end), regions and sections clipped to it."""
    tracks = tuple(
        replace(
            t,
            notes=tuple(replace(n, duration=min(n.end, end) - n.start) for n in t.notes if start <= n.start < end),
            regions=tuple(
                Region(max(r.start, start), min(r.end, end)) for r in t.regions if r.start < end and r.end > start
            ),
        )
        for t in song.tracks
    )
    sections = tuple(
        SongSection(s.name, max(s.start, start), min(s.end, end))
        for s in song.sections
        if s.start < end and s.end > start
    )
    return replace(song, tracks=tracks, sections=sections, start=start, end=end)

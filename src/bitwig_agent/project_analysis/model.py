"""The neutral song model every metric reads: tracks with notes on the timeline, clip regions and sections in beats.

Beats are quarter notes from the arrangement start (beat 0). Bars come from the shared core's `Meter` (one time
signature today, bar 1 at beat 0) and seconds from its `TempoMap` (constant, or piecewise from a MIDI file's tempo
events), or are None when the tempo is unknown. Sections are the shared core's `analysis.sections.Section`; the
metrics read them with both bounds in beats (`beat_section`), as project.analyze resolves them once per call.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field, replace
from typing import Any, Literal

from bitwig_agent.analysis.sections import Bar, Bound, Meter, Section, TempoMap

TrackKind = Literal["instrument", "audio", "other"]


@dataclass(frozen=True)
class Origin:
    """Where a placed note comes from: the arranger clip's ref as arranger.list read it, the note's beat inside the
    clip content (what notes.set addresses), the loop pass it plays in (0 = the first pass from the play start), and
    whether the clip is an alias. Bitwig lists no pattern identity, so alias is None (unknown), never False."""

    clip: dict[str, Any]
    content_beat: float
    loop_pass: int = 0
    alias: bool | None = None


@dataclass(frozen=True)
class Note:
    start: float
    duration: float
    pitch: int
    velocity: int
    channel: int = 0
    chance: float | None = None  # probability the note plays (Bitwig rolls it per pass); None = always
    velocity_spread: float | None = None  # random velocity range 0..1 around velocity; None = none
    origin: Origin | None = field(default=None, compare=False)  # None for a note read from a MIDI file

    @property
    def end(self) -> float:
        return self.start + self.duration


@dataclass(frozen=True)
class Region:
    """A clip's span on the timeline (audio or MIDI)."""

    start: float
    end: float
    ref: dict[str, Any] | None = field(default=None, compare=False)  # the arranger clip ref; None for a MIDI file
    segments: tuple[tuple[float, float, float], ...] = field(default=(), compare=False)
    """An instrument clip's passes (timeline offset from the clip start, content start, content end); index = pass."""
    slots: tuple[tuple[float, int], ...] = field(default=(), compare=False)
    """The (beat, pitch) of every note the clip holds, muted ones included (acquisition drops muted notes)."""
    content: str | None = field(default=None, compare=False)
    """A hash of every note the clip holds as notes.get read them; None where the clip was not read. Clips with equal
    content may be aliases (Bitwig lists no pattern identity): unequal content is never an alias."""
    kind: str | None = field(default=None, compare=False)  # fall back to the track kind for untyped regions
    muted: bool = field(default=False, compare=False)


@dataclass(frozen=True)
class Track:
    id: str
    name: str
    kind: TrackKind
    notes: tuple[Note, ...] = ()
    regions: tuple[Region, ...] = ()
    drums: bool = False  # notes are drum hits, not pitches (a Drum Machine on the track, or MIDI channel 10)
    ref: dict[str, Any] | None = field(default=None, compare=False)  # the track ref tracks.list read
    mute: bool = False  # kept only when the acquisition was asked to include muted tracks

    @property
    def pitched(self) -> bool:
        return bool(self.notes) and not self.drums

    def sounding(self, start: float, end: float) -> bool:
        """A note or non-instrument region overlaps [start, end), or crosses the boundary if start == end."""
        return any(n.start < end and n.end > start for n in self.notes) or any(
            not r.muted and (r.kind or self.kind) != "instrument" and r.start < end and r.end > start
            for r in self.regions
        )


@dataclass(frozen=True)
class Control:
    """One mixer control as tracks.get reads it: its parameter or send ref, normalized value and the host's text."""

    ref: dict[str, Any] | None
    value: float | None
    display: str | None


@dataclass(frozen=True)
class Send:
    control: Control
    name: str
    enabled: bool | None
    pre_fader: bool | None
    effect_track: dict[str, Any] | None


@dataclass(frozen=True)
class Channel:
    """One track's mixer strip (every track in the window, groups, effect tracks and the master included)."""

    ref: dict[str, Any]
    type: str
    parent: dict[str, Any] | None
    volume: Control
    pan: Control
    mute: bool | None
    solo: bool | None
    sends: tuple[Send, ...] = ()


@dataclass(frozen=True)
class Device:
    ref: dict[str, Any]
    name: str
    type: str
    modulators: tuple[dict[str, Any], ...] | None
    sidechains: tuple[dict[str, Any], ...] | None
    unread: tuple[dict[str, Any], ...] = ()
    enabled: bool | None = None


@dataclass(frozen=True)
class TrackChain:
    """A track's place in the routing (group parent, output) and its root devices."""

    ref: dict[str, Any]
    type: str
    parent: dict[str, Any] | None
    output: dict[str, Any] | None  # tracks.routing.get output {entry, name}; None when unread
    devices: tuple[Device, ...]
    unread: tuple[dict[str, Any], ...] = ()


@dataclass(frozen=True)
class Point:
    beat: float
    value: float  # normalized 0..1
    hold: bool  # the segment to the next point holds this value (stepped) instead of ramping linearly


@dataclass(frozen=True)
class Lane:
    """One arranger automation lane as automation.lanes.list lists it, with its points from automation.points.get
    (None when the lane maps to no ref or the read failed; reason says why)."""

    track: dict[str, Any]
    target: dict[str, Any] | None
    name: str | None
    count: int | None
    points_hash: str | None
    automation_clips: int | None
    points: tuple[Point, ...] | None
    reason: str | None = None

    def value(self, beat: float, left: bool = False) -> float:
        """The lane's value at beat: the first point's before it, the last's after it, held or linear between
        (a segment's curve is not applied). At a point it is the value from there on; with left, the value arriving
        at beat (the limit from the left), so a step exactly at beat is not yet taken. Only for a lane with points."""
        points = self.points
        assert points  # only lanes with points are measured
        taken = sum(1 for p in points if (p.beat < beat if left else p.beat <= beat))
        if taken == 0:
            return points[0].value
        a = points[taken - 1]
        if taken == len(points) or a.hold:
            return a.value
        b = points[taken]
        return a.value + (b.value - a.value) * (beat - a.beat) / (b.beat - a.beat)


@dataclass(frozen=True)
class Song:
    tracks: tuple[Track, ...]
    markers: tuple[tuple[str, float], ...]  # cue markers as (name, beat)
    meter: Meter
    tempo: TempoMap | None
    end: float  # the end of the last note or region, rounded up to a whole bar
    source: dict[str, Any] = field(default_factory=dict)  # provenance: where the data came from and what was left out
    start: float = 0.0  # where the analyzed stretch begins (a span crops the song)
    channels: tuple[Channel, ...] | None = None  # the mixer, when a metric needs it and the input has one
    chains: tuple[TrackChain, ...] | None = None  # devices and routing, when a metric needs them and the input has them
    lanes: tuple[Lane, ...] | None = None  # arranger automation, when a metric needs it and the input has it
    lane_tracks: tuple[dict[str, Any], ...] = ()  # per track: its lane count, or null with why its list was not read
    marker_refs: tuple[dict[str, Any], ...] = field(default=(), compare=False)  # refs of markers, in the same order
    track_rows: tuple[dict[str, Any], ...] = field(default=(), compare=False)  # the tracks.list rows of every track

    def bars(self) -> list[Bar]:
        """The whole bars inside [start, end) on the meter's grid."""
        return self.meter.bars(self.start, self.end)

    def bar_of(self, beat: float) -> float:
        """The 1-based bar position of a beat; fractional inside a bar."""
        return self.meter.bar_of(beat)

    def seconds(self, beat: float) -> float | None:
        return None if self.tempo is None else self.tempo.seconds(beat)


def song_end(tracks: tuple[Track, ...] | list[Track], meter: Meter) -> float:
    """The end of the last note or region, rounded up to a whole bar (one bar for an empty song)."""
    last = max(
        [n.end for t in tracks for n in t.notes] + [r.end for t in tracks for r in t.regions] + [0.0],
    )
    return meter.beat_of(max(2, math.ceil(meter.bar_of(last) - 1e-9)))


def beat_section(name: str | None, start: float, end: float) -> Section:
    """A shared-core section with both bounds in beats: the form every project metric reads."""
    return Section(name, Bound(start, "Beat"), Bound(end, "Beat"))


def beats(section: Section) -> tuple[float, float]:
    """The bounds of a section resolved to beats."""
    return section.values("Beat")


def marker_sections(song: Song) -> list[Section]:
    """Each cue marker starts a section that runs to the next marker (the last to the end of the song), clipped to the
    analyzed stretch. Material before the first marker is "(start)"; without markers the stretch is one "(song)"."""
    points = sorted((beat, name) for name, beat in song.markers if song.start < beat < song.end)
    before = [name for beat, name in sorted((b, n) for n, b in song.markers) if beat <= song.start]
    if before:
        points.insert(0, (song.start, before[-1]))
    elif not points:
        return [beat_section("(song)", song.start, song.end)]
    elif points[0][0] > song.start:
        points.insert(0, (song.start, "(start)"))
    ends = [beat for beat, _ in points[1:]] + [song.end]
    return [beat_section(name, beat, stop) for (beat, name), stop in zip(points, ends, strict=True) if stop > beat]


def crop(song: Song, start: float, end: float) -> Song:
    """The song inside [start, end): notes that start there (cut at end) and regions clipped to it."""
    tracks = tuple(
        replace(
            t,
            notes=tuple(replace(n, duration=min(n.end, end) - n.start) for n in t.notes if start <= n.start < end),
            regions=tuple(
                Region(max(r.start, start), min(r.end, end), kind=r.kind, muted=r.muted)
                for r in t.regions
                if r.start < end and r.end > start
            ),
        )
        for t in song.tracks
    )
    return replace(song, tracks=tracks, start=start, end=end)

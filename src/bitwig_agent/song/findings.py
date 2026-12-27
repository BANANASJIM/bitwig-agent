"""The shared parts of song.diff: the finding record, what a diff is given, and how intent bar keys expand.

A finding has the shape analysis_tree's compare findings have (`id`, `kind`, `refs`, `suggestion`, ...) with the
comparison stated as `path`, `expected`, `actual` and `tolerance`. Kinds: `missing` (expected, not there), `extra`
(there, not expected, only where the intent is exhaustive), `different` (both there, outside tolerance), `unknown`
(the actual could not be read: never a pass, never a failure, never a suggestion) and `ambiguous` (a name that two
tracks share).
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from bitwig_agent.project_analysis.model import Lane, Region
from bitwig_agent.song.constants import LEVELS

EPS = 1e-9  # float noise on beats, which Bitwig stores in multiples of 1/1048576
BAR_SPAN = re.compile(r"(-?\d+)(?:-(-?\d+))?")
NON_LAYER_TRACK_TYPES = frozenset({"group", "effect", "master"})
NON_NOTE_TRACK_TYPES = frozenset({"group", "effect", "master", "audio"})


@dataclass(frozen=True)
class Scope:
    """What the call asked for: the levels, a window of song bars and the tracks."""

    levels: frozenset[int] = frozenset(LEVELS)
    bars: tuple[int, int] | None = None
    tracks: frozenset[str] | None = None

    def bar(self, bar: int) -> bool:
        return self.bars is None or self.bars[0] <= bar <= self.bars[1]

    def track(self, name: str) -> bool:
        return self.tracks is None or name in self.tracks


@dataclass(frozen=True)
class EnergyReadings:
    sections: dict[tuple[str, float], float | None] = field(default_factory=dict)
    resolution: float = 0.01
    floor: float | None = None
    error_reason: str | None = None


@dataclass(frozen=True)
class Reads:
    clips: dict[str, list[Region]] | None = None
    lanes: dict[str, Lane] = field(default_factory=dict)
    lookups: dict[str, Any] = field(default_factory=dict)
    energy: EnergyReadings | None = None


@dataclass
class Context:
    """The intent, the view it is compared with, and the findings so far."""

    intent: dict[str, Any]
    view: dict[str, Any]
    scope: Scope
    reads: Reads = field(default_factory=Reads)
    wanted: set[str] = field(default_factory=set)
    """The lookups a suggestion asked for that `reads.lookups` does not hold yet."""
    found: dict[str, dict[str, Any]] = field(default_factory=dict)
    skip: set[str] = field(default_factory=set)
    """Track names that cannot be compared (absent or shared by two tracks): already reported once."""

    def __post_init__(self) -> None:
        self.clips_known: bool = self.reads.clips is not None
        self.clips: dict[str, list[Region]] = self.reads.clips or {}
        self.lanes: dict[str, Lane] = self.reads.lanes
        self.lookups: dict[str, Any] = self.reads.lookups
        song = self.view["song"]
        self.origin: float = song["originBeat"]
        self.beats_per_bar: float = song["beatsPerBar"]
        self.tolerance: dict[str, float] = {
            k: v for k, v in (self.intent.get("tolerance") or {}).items() if v is not None
        }
        raw_filter = self.view.get("trackFilter")
        self.included_tracks: frozenset[str] | None = frozenset(raw_filter) if raw_filter is not None else None
        source = self.view["source"]
        self.gaps: list[tuple[str, float, float]] = [
            (g["track"], g["startBeat"], g["endBeat"]) for g in source["unknown"] if g.get("element") == "clipNotes"
        ]
        for part in source.get("partialClips", []):
            if self.clips_known:
                self.gaps += [
                    (part["track"], r.start, r.end)
                    for r in self.clips.get(part["track"], [])
                    if r.start == part["start"]
                ]
            else:
                self.gaps.append((part["track"], float(part["start"]), float(song["endBeat"])))

    def tol(self, name: str) -> float:
        """A tolerance of the document; without one the comparison is exact."""
        return float(self.tolerance.get(name, 0))

    def unreadable(self, track: str, bar: int) -> bool:
        """Whether a clip of the track that overlaps the bar could not be read whole."""
        start = self.bar_start(bar)
        end = start + self.beats_per_bar
        return any(t == track and a < end and b > start for t, a, b in self.gaps)

    def unreadable_tracks(self, bar: int) -> list[str]:
        """The sounding (not muted) tracks with a clip in the bar that could not be read whole."""
        names = dict.fromkeys(t for t, _, _ in self.gaps)
        return [n for n in names if self.unreadable(n, bar) and any(not r.get("mute") for r in self.track_rows(n))]

    def bar_start(self, bar: int) -> float:
        return self.origin + (bar - 1) * self.beats_per_bar

    def add(self, found: dict[str, Any] | None) -> None:
        if found is not None:
            self.found.setdefault(found["id"], found)

    def name_problem(self, name: str) -> bool:
        """Report a name no track has (missing) or two tracks share (ambiguous), once, and skip it; whether it did."""
        rows = self.track_rows(name)
        if len(rows) == 1:
            return False
        self.skip.add(name)
        id = f"L0.track.{name}"
        base = {"path": f"tracks.{name}", "expected": {"name": name}}
        if not rows:
            source = self.intent.get("tracks", {}).get(name, {}).get("source")
            self.add(finding(id, 0, "missing", **base, source=source))
        else:
            refs = [r["ref"] for r in rows]
            self.add(finding(id, 0, "ambiguous", **base, candidates=refs, refs={"tracks": refs}))
        return True

    def track_rows(self, name: str) -> list[dict[str, Any]]:
        return [t for t in self.view["tracks"] if t["name"] == name]

    def track_included(self, track: str) -> bool:
        """Whether the view's track filter includes this track (always True for an unfiltered view)."""
        return self.included_tracks is None or track in self.included_tracks

    def filtered_out_tracks(self, *, note_only: bool = False, include: Iterable[str] = ()) -> list[str]:
        """Track names present in the view's inventory that were excluded by its trackFilter."""
        if self.included_tracks is None:
            return []
        skip_types = NON_NOTE_TRACK_TYPES if note_only else NON_LAYER_TRACK_TYPES
        wanted = set(include)
        return list(
            dict.fromkeys(
                row["name"]
                for row in self.view["tracks"]
                if row["name"] not in self.included_tracks
                and (note_only or not row.get("mute") or row["name"] in wanted)
                and (row["name"] in wanted or str(row.get("type") or "").lower() not in skip_types)
            )
        )


def finding(id: str, level: int, kind: str, **fields: Any) -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": id,
        "level": level,
        "kind": kind,
        "path": None,
        "bar": None,
        "expected": None,
        "actual": None,
        "tolerance": None,
        "source": None,
        "refs": {},
        "suggestion": None,
    }
    return out | fields


def within(actual: float, expected: float, tolerance: float) -> bool:
    return math.fabs(actual - expected) <= tolerance + EPS


def span(key: str) -> tuple[int, int]:
    match = BAR_SPAN.fullmatch(key)
    if match is None:
        raise ValueError(f"invalid bar span: {key!r}")
    first_s, last_s = match.groups()
    first = int(first_s)
    last = int(last_s) if last_s is not None else first
    if last < first:
        raise ValueError(f"bar span end {last} is before start {first}: {key!r}")
    return first, last


def bars_of(key: str) -> range:
    first, last = span(key)
    return range(first, last + 1)


def narrowest(entries: list[tuple[str, Any]]) -> dict[int, tuple[str, Any]]:
    """Per bar the entry of the narrowest key that names it (a later key wins a tie): {bar: (key, value)}."""
    out: dict[int, tuple[str, Any]] = {}
    for key, value in sorted(entries, key=lambda e: -len(bars_of(e[0]))):
        for bar in bars_of(key):
            out[bar] = (key, value)
    return out

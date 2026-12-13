"""song.beatRelay: who sounds on each grid position of the beat tracks, and where a steady pattern goes uncovered.

A pure function of the song model, over the stretch from the bar of the first onset to the song end. Every onset of a
beat track is snapped to the nearest grid cell (half a cell goes to the later one). Each position in the bar learns its
usual coverage from the same position in the previous `lookback` bars; it is expected when that share reaches
`steady`. A run of expected positions without an onset is a run; while it is open the expectation comes from the bars
before it (a long stop stays one run), afterwards from the real history again, misses included. A cell whose notes
were not read is unknown: never a miss, it ends an open run and keeps its position from being expected later on.
Runs are found for the union of the tracks and for each track alone; runs whose windows overlap are one event.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from statistics import fmean
from typing import Any

from bitwig_agent.project_analysis.model import Region, Song, Track

EPS = 1e-9
DECIMALS = 3
BEAT_DECIMALS = 6

Covered = list[bool | None]


@dataclass(frozen=True)
class Params:
    spb: int  # grid cells per beat
    tolerance: float  # beats an onset may be from its cell
    min_velocity: int
    lookback: int
    steady: float
    min_run: int


def positions_per_bar(song: Song, spb: int) -> int | None:
    """The grid cells in a bar, None when the grid does not divide the bar evenly."""
    cells = (song.meter.beat_of(2) - song.meter.beat_of(1)) * spb
    return round(cells) if abs(cells - round(cells)) < EPS else None


@dataclass(frozen=True)
class Grid:
    song: Song
    base: float
    spb: int
    per_bar: int

    def beat(self, cell: int) -> float:
        return self.base + cell / self.spb

    def cell(self, beat: float) -> int:
        return math.floor((beat - self.base) * self.spb + 0.5)

    def label(self, cell: int) -> str:
        """bar:beat of a cell, beats counted from 1."""
        bar = math.floor(self.song.bar_of(self.beat(cell)) + EPS)
        return f"{bar}:{round(self.beat(cell) - self.song.meter.beat_of(bar) + 1, 4):g}"


@dataclass
class Run:
    first: int
    missed: list[int] = field(default_factory=list)
    steady: list[float] = field(default_factory=list)
    end: int = 0  # the window is [first, end): up to the covered expected cell, an unknown cell or the song end
    ended_by: str = "end"


def runs(covered: Covered, per_bar: int, p: Params) -> list[Run]:
    found: list[Run] = []
    current: Run | None = None
    for g, has in enumerate(covered):
        if has is None:
            if current:
                current.end, current.ended_by = g, "unknown"
                found.append(current)
                current = None
            continue
        anchor = g - per_bar * (1 if current is None else (g - current.first) // per_bar + 1)
        past = (
            [covered[anchor - k * per_bar] for k in range(p.lookback)] if anchor >= (p.lookback - 1) * per_bar else []
        )
        if not past or None in past:
            continue
        share = past.count(True) / p.lookback
        if share < p.steady - EPS:
            continue
        if not has:
            current = current or Run(g)
            current.missed.append(g)
            current.steady.append(share)
        elif current:
            current.end, current.ended_by = g, "resume"
            found.append(current)
            current = None
    if current:
        current.end = len(covered)
        found.append(current)
    return [r for r in found if len(r.missed) >= p.min_run]


@dataclass(frozen=True)
class Beat:
    """A beat track on the grid: whether each cell has an onset (None: its notes were not read), and its snap stats."""

    track: Track
    covered: Covered
    stats: dict[str, Any]


def unknown_spans(song: Song, track: Track) -> list[tuple[float, float]]:
    """Where the track's notes are not known: clips whose notes could not be read or were read only in part."""
    source = song.source
    spans = [
        (float(u["startBeat"]), float(u["endBeat"]))
        for u in source.get("unknown", ())
        if u.get("element") == "clipNotes" and u.get("track") == track.name
    ]
    partial = {float(c["start"]) for c in source.get("partialClips", ()) if c.get("track") == track.name}
    return spans + [(r.start, r.end) for r in track.regions if r.start in partial]


def place(song: Song, track: Track, grid: Grid, p: Params) -> Beat:
    starts = sorted({n.start for n in track.notes if n.velocity >= p.min_velocity})
    cells, off, error = set[int](), 0, 0.0
    for start in starts:
        cell = grid.cell(start)
        miss = abs(start - grid.beat(cell))
        if miss > p.tolerance + EPS:
            off += 1
        else:
            cells.add(cell)
            error = max(error, miss)
    spans = unknown_spans(song, track)
    covered: Covered = [
        True if g in cells else None if any(a <= grid.beat(g) < b for a, b in spans) else False
        for g in range(grid.cell(song.end))
    ]
    stats = {
        "track": track.name,
        "ref": track.ref,
        "onsets": len(starts),
        "offGrid": off,
        "merged": len(starts) - off - len(cells),
        "maxSnapErrorBeats": round(error, DECIMALS),
    }
    return Beat(track, covered, stats | ({"unknownSpans": [list(s) for s in spans]} if spans else {}))


Found = tuple[Beat | None, Run]


def find(song: Song, tracks: list[Track], p: Params, per_bar: int) -> dict[str, Any]:
    """Every event of the whole song (unranked), each track's snap stats and the analyzed stretch."""
    first = min((n.start for t in tracks for n in t.notes if n.velocity >= p.min_velocity), default=song.start)
    grid = Grid(song, song.meter.beat_of(math.floor(song.bar_of(first) + EPS)), p.spb, per_bar)
    beats = [place(song, t, grid, p) for t in tracks]
    union: Covered = [
        True if True in col else None if None in col else False for col in zip(*(b.covered for b in beats), strict=True)
    ]
    found: list[Found] = [(None, r) for r in runs(union, per_bar, p)] + [
        (b, r) for b in beats for r in runs(b.covered, per_bar, p)
    ]
    return {
        "findings": [event(grid, group, beats, union, p) for group in merge(found)],
        "tracks": [b.stats for b in beats],
        "startBeat": grid.base,
        "endBeat": song.end,
    }


def merge(found: list[Found]) -> list[list[Found]]:
    groups: list[list[Found]] = []
    reach = -1
    for unit, run in sorted(found, key=lambda f: (f[1].first, f[1].end)):
        if groups and run.first < reach:
            groups[-1].append((unit, run))
        else:
            groups.append([(unit, run)])
        reach = max(reach, run.end)
    return groups


def sounded(track: Track, start: float, end: float, p: Params) -> int:
    return sum(1 for n in track.notes if start <= n.start < end and n.velocity >= p.min_velocity)


def run_entry(grid: Grid, run: Run, covered: Covered) -> dict[str, Any]:
    return {
        "from": grid.label(run.first),
        "to": grid.label(run.missed[-1]),
        "startBeat": grid.beat(run.first),
        "endBeat": grid.beat(run.end),
        "missed": len(run.missed),
        "steadiness": round(fmean(run.steady), DECIMALS),
        "endedBy": run.ended_by,
        "resumesAt": grid.label(run.end) if run.ended_by == "resume" else None,
        "missedAt": [grid.label(g) for g in run.missed],
        "soundingAt": [grid.label(g) for g in range(run.first, run.end) if covered[g]],
    }


def placement(region: Region, start: float, end: float) -> dict[str, Any]:
    """The part of a clip inside [start, end), with the content beat and loop pass it starts at."""
    at = max(region.start, start)
    row = {"ref": region.ref, "startBeat": at, "endBeat": min(region.end, end)}
    for loop_pass, (offset, first, last) in enumerate(region.segments):
        if offset <= at - region.start < offset + last - first:
            return row | {
                "contentBeat": round(first + at - region.start - offset, BEAT_DECIMALS),
                "loopPass": loop_pass,
            }
    return row


def clips(track: Track, start: float, end: float) -> dict[str, Any]:
    inside = [r for r in track.regions if r.start < end and r.end > start]
    if inside:
        return {"clips": [placement(r, start, end) for r in inside]}
    before = max((r for r in track.regions if r.end <= start), key=lambda r: r.end, default=None)
    after = min((r for r in track.regions if r.start >= end), key=lambda r: r.start, default=None)
    return {"emptyStretch": {"clipBefore": before and before.ref, "clipAfter": after and after.ref}}


def stopped_entry(grid: Grid, beat: Beat, own: list[Run], p: Params) -> dict[str, Any]:
    start, end = grid.beat(own[0].first), grid.beat(max(r.end for r in own))
    prior = grid.beat(own[0].first - p.lookback * grid.per_bar)
    return {
        "track": beat.track.name,
        "ref": beat.track.ref,
        "missed": sum(len(r.missed) for r in own),
        "steadiness": round(fmean(s for r in own for s in r.steady), DECIMALS),
        "onsets": sounded(beat.track, start, end, p),
        "priorOnsetsPerBar": round(sounded(beat.track, prior, start, p) / p.lookback, DECIMALS),
        "runs": [run_entry(grid, r, beat.covered) for r in own],
        **clips(beat.track, start, end),
    }


def event(grid: Grid, group: list[Found], beats: list[Beat], union: Covered, p: Params) -> dict[str, Any]:
    first, last = min(r.first for _, r in group), max(r.end for _, r in group)
    start, end = grid.beat(first), grid.beat(last)
    own = [[r for u, r in group if u is b] for b in beats]
    together = [r for u, r in group if u is None]
    stopped = [stopped_entry(grid, b, mine, p) for b, mine in zip(beats, own, strict=True) if mine]
    heard = [sounded(b.track, start, end, p) for b in beats]
    before = grid.beat(max(0, first - p.lookback * grid.per_bar))
    evidence = [[s for r in mine for s in r.steady] for mine in own if mine] or [r.steady for r in together]
    steadiness = fmean(fmean(s) for s in evidence)
    reach = max(s["missed"] for s in stopped) if stopped else max(len(r.missed) for r in together)
    names = {b.track.id for b in beats}
    others = (t.name for t in grid.song.tracks if t.id not in names and any(start <= n.start < end for n in t.notes))
    return {
        "id": f"E{round(start, BEAT_DECIMALS)!r}",
        "from": grid.label(first),
        "to": grid.label(max(r.missed[-1] for _, r in group)),
        "startBeat": start,
        "endBeat": end,
        "stopped": stopped,
        "union": [run_entry(grid, r, union) for r in together],
        "continued": [
            {"track": b.track.name, "onsets": n} for b, mine, n in zip(beats, own, heard, strict=True) if n and not mine
        ],
        "sounding": {
            "before": sum(1 for b in beats if sounded(b.track, before, start, p)),
            "beforeFromBeat": before,
            "during": sum(1 for n in heard if n),
        },
        "steadiness": round(steadiness, DECIMALS),
        "score": round(steadiness * max(len(stopped), 1) / len(beats) * reach, DECIMALS),
        "context": {
            "everythingStopped": not any(heard),
            "resumesAt": grid.label(last) if all(r.ended_by == "resume" for _, r in group) else None,
            "markers": [
                {"name": name, "beat": beat, "relation": relation}
                for name, beat in grid.song.markers
                if (relation := marker_relation(beat, start, end, 1 / grid.spb)) is not None
            ],
            "otherTracksSounding": sorted(others),
        },
    }


def marker_relation(beat: float, start: float, end: float, step: float) -> str | None:
    if abs(beat - start) < step:
        return "starts at"
    if abs(beat - end) < step:
        return "ends at"
    return "inside" if start < beat < end else None


def ranked(findings: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_score = sorted(findings, key=lambda f: (-f["score"], f["startBeat"]))
    return [{**f, "rank": i} for i, f in enumerate(by_score, 1)]

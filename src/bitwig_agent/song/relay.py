"""song.beatRelay: who sounds on each grid position of the beat tracks, and where a steady pattern goes uncovered.

A pure function of the song model. Every onset of a named track is snapped to the grid; each position in the bar
learns its usual coverage from the same position in the previous `lookback` bars. A position whose share of covered
bars reaches `steady` is expected. A run of `min_run` expected positions, in time order, with no onset is a finding.
The history is frozen while a run is open, so a long stop is one finding and not a pattern that forgets itself.
It runs for the union of the tracks (nothing sounds) and for each track (one stopped while others went on).
"""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass, field
from typing import Any

from bitwig_agent.project_analysis.model import Song, Track

EPS = 1e-9
DECIMALS = 3


@dataclass(frozen=True)
class Params:
    spb: int  # grid positions per beat
    tolerance: float  # beats an onset may be from its position
    min_velocity: int
    lookback: int
    steady: float
    min_run: int


@dataclass(frozen=True)
class Grid:
    """Cell g of the grid is the beat base + g * step; a bar holds per_bar cells."""

    song: Song
    base: float
    step: float
    per_bar: int

    def beat(self, cell: int) -> float:
        return self.base + cell * self.step

    def label(self, cell: int) -> str:
        """bar:beat of a cell, beats counted from 1."""
        bar = math.floor(self.song.bar_of(self.beat(cell)) + EPS)
        return f"{bar}:{round(self.beat(cell) - self.song.meter.beat_of(bar) + 1, 4):g}"

    def cell(self, beat: float) -> int:
        return round((beat - self.base) / self.step)


@dataclass
class Run:
    first: int
    last: int
    missed: int = 0
    steady: list[float] = field(default_factory=list)
    resumes: int | None = None


def runs(covered: list[bool], per_bar: int, p: Params) -> list[Run]:
    """The runs of expected positions left uncovered; covered[g] is whether grid cell g has an onset."""
    history: list[deque[bool]] = [deque(maxlen=p.lookback) for _ in range(per_bar)]
    found: list[Run] = []
    current: Run | None = None
    for g, has in enumerate(covered):
        past = history[g % per_bar]
        share = sum(past) / p.lookback
        expected = len(past) == p.lookback and share >= p.steady - EPS
        if expected and not has:
            current = current or Run(g, g)
            current.last = g
            current.missed += 1
            current.steady.append(share)
            continue
        if expected and current:
            current.resumes = g
            found.append(current)
            current = None
        past.append(has)
    if current:
        found.append(current)
    return [r for r in found if r.missed >= p.min_run]


def snap(track: Track, grid: Grid, p: Params) -> tuple[set[int], int]:
    """The cells a track has an onset in, and how many onsets were farther than the tolerance from every cell."""
    cells, off = set[int](), 0
    for note in track.notes:
        if note.velocity >= p.min_velocity:
            cell = grid.cell(note.start)
            if abs(note.start - grid.beat(cell)) > p.tolerance + EPS:
                off += 1
            else:
                cells.add(cell)
    return cells, off


def find(song: Song, names: list[str], bars: tuple[int, int] | None, p: Params) -> dict[str, Any]:
    """{findings (unranked), offGrid, silent, positionsPerBar}; bars limits which runs are reported."""
    beat_tracks = [t for t in song.tracks if t.name in names]
    per_bar = round((song.meter.beat_of(2) - song.meter.beat_of(1)) * p.spb)
    first = min((n.start for t in beat_tracks for n in t.notes if n.velocity >= p.min_velocity), default=None)
    if first is None:
        return {"findings": [], "offGrid": 0, "silent": sorted(names), "positionsPerBar": per_bar}
    grid = Grid(song, song.meter.beat_of(math.floor(song.bar_of(first) + EPS)), 1 / p.spb, per_bar)
    snapped = {t.name: snap(t, grid, p) for t in beat_tracks}
    onsets = {name: cells for name, (cells, _) in snapped.items()}
    window = (
        None if bars is None else (grid.cell(song.meter.beat_of(bars[0])), grid.cell(song.meter.beat_of(bars[1] + 1)))
    )
    last = max(max(cells, default=0) for cells in onsets.values())
    cells = max(last + 1, window[1] if window else 0)
    cells += -cells % per_bar
    series = {None: [any(g in c for c in onsets.values()) for g in range(cells)]} | {
        name: [g in c for g in range(cells)] for name, c in onsets.items() if c
    }
    found = [
        (unit, r)
        for unit, covered in series.items()
        for r in runs(covered, per_bar, p)
        if window is None or window[0] <= r.first < window[1]
    ]
    return {
        "findings": [event(grid, group, onsets, names) for group in merge(found)],
        "offGrid": sum(off for _, off in snapped.values()),
        "silent": sorted(n for n in names if not onsets.get(n)),
        "positionsPerBar": per_bar,
    }


def merge(found: list[tuple[str | None, Run]]) -> list[list[tuple[str | None, Run]]]:
    """Runs whose windows overlap in time are one event."""
    groups: list[list[tuple[str | None, Run]]] = []
    reach = -1
    for unit, run in sorted(found, key=lambda f: (f[1].first, f[1].last)):
        if groups and run.first <= reach:
            groups[-1].append((unit, run))
        else:
            groups.append([(unit, run)])
        reach = max(reach, run.last)
    return groups


def event(
    grid: Grid, group: list[tuple[str | None, Run]], onsets: dict[str, set[int]], names: list[str]
) -> dict[str, Any]:
    first, last = min(r.first for _, r in group), max(r.last for _, r in group)
    inside = {n: sum(first <= g <= last for g in c) for n, c in onsets.items()}
    stats = dict(group)
    union = stats.pop(None, None)
    stopped: list[dict[str, Any]] = [
        {"track": n, "missed": r.missed, "steadiness": round(sum(r.steady) / len(r.steady), DECIMALS)}
        for n in onsets
        if (r := stats.get(n, union)) is not None and onsets[n]
    ]
    kept = [n for n in onsets if n not in {s["track"] for s in stopped} and inside[n]]
    resumed = [r.resumes for _, r in group if r.resumes is not None]
    resume = min(resumed) if len(resumed) == len(group) else None
    start, end = grid.beat(first), grid.beat(last + 1 if resume is None else resume)
    steadiness = sum(s["steadiness"] for s in stopped) / len(stopped)
    others = (t.name for t in grid.song.tracks if t.name not in names and any(start <= n.start < end for n in t.notes))
    return {
        "from": grid.label(first),
        "to": grid.label(last),
        "startBeat": start,
        "endBeat": end,
        "stopped": stopped,
        "continued": [{"track": n, "onsets": inside[n]} for n in kept],
        "sounding": {"before": len(stopped) + len(kept), "during": len(kept)},
        "steadiness": round(steadiness, DECIMALS),
        "context": {
            "everythingStopped": not any(inside.values()),
            "resumesAt": None if resume is None else grid.label(resume),
            "markers": [
                {"name": name, "beat": beat, "relation": relation}
                for name, beat in grid.song.markers
                if (relation := marker_relation(beat, start, end, grid.step)) is not None
            ],
            "otherTracksSounding": sorted(others),
        },
        "score": round(steadiness * len(stopped) / len(names) * max(s["missed"] for s in stopped), DECIMALS),
    }


def marker_relation(beat: float, start: float, end: float, step: float) -> str | None:
    if abs(beat - start) < step:
        return "starts at"
    if abs(beat - end) < step:
        return "ends at"
    return "inside" if start < beat < end else None


def ranked(findings: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_score = sorted(findings, key=lambda f: (-f["score"], f["startBeat"]))
    return [{"id": f"R{i}", **f} for i, f in enumerate(by_score, 1)]

"""Arranger automation: which parameters carry it (with their refs), and per section how each lane moves: its range,
how far it travels, its direction, and the ramp it makes into the section's end."""

from __future__ import annotations

import itertools
from collections.abc import Mapping
from typing import Any

from bitwig_agent.analysis.metrics import Metric, Whole
from bitwig_agent.project_analysis.metrics.base import unpack
from bitwig_agent.project_analysis.model import Lane, Song

NO_AUTOMATION = "the input has no automation (a MIDI file)"


def movement(lane: Lane, start: float, end: float) -> dict[str, Any]:
    """How the lane moves over [start, end), sampled at the edges and every point inside (exact for held and linear
    segments)."""
    assert lane.points  # only lanes with points are measured
    values = [lane.value(start)]
    for beat in sorted({p.beat for p in lane.points if start < p.beat < end}):
        values.append(lane.value(beat, left=True))
        values.append(lane.value(beat))
    values.append(lane.value(end, left=True))
    first, last = values[0], values[-1]
    return {
        "start": round(first, 4),
        "end": round(last, 4),
        "min": round(min(values), 4),
        "max": round(max(values), 4),
        "travel": round(sum(abs(b - a) for a, b in itertools.pairwise(values)), 4),
        "direction": "up" if last > first else "down" if last < first else "flat",
    }


def section_rows(song: Song, lanes: list[Lane], start: float, end: float) -> list[dict[str, Any]]:
    bar = song.meter.beat_of(song.bar_of(end) - 1)  # the start of the last bar before the section's end
    rows = []
    for lane in lanes:
        moved = movement(lane, start, end)
        bars = song.bar_of(end) - song.bar_of(start)
        ramp_from = max(start, bar)
        before, at = lane.value(ramp_from), moved["end"]
        rows.append(
            {
                "track": lane.track,
                "target": lane.target,
                **moved,
                "travelPerBar": round(moved["travel"] / bars, 4) if bars > 0 else None,
                "rampIntoEnd": round(at - before, 4),
            }
        )
    return rows


def _gap(lane: Lane) -> str | None:
    if lane.reason is None and lane.points is not None and lane.count is not None and len(lane.points) < lane.count:
        return "truncated"
    return lane.reason


def compute(whole: Whole, params: Mapping[str, Any]) -> dict[str, Any]:
    song, parts = unpack(whole)
    if song.lanes is None:
        return {"lanes": None, "reason": NO_AUTOMATION}
    measured = [lane for lane in song.lanes if lane.points and not _gap(lane)]
    return {
        "lanes": [
            {
                "track": lane.track,
                "target": lane.target,
                "name": lane.name,
                "count": lane.count,
                "pointsHash": lane.points_hash,
                "automationClips": lane.automation_clips,
                **({"reason": reason} if (reason := _gap(lane)) else {}),
            }
            for lane in song.lanes
        ],
        "tracks": list(song.lane_tracks),
        "sections": [
            {**section.fields(), "lanes": section_rows(song, measured, start, end)} for section, start, end in parts
        ],
    }


METRIC = Metric(
    "project.automation",
    ("project", "automation"),
    "automation.lanes.list of every track in the window, then automation.points.get of each lane that maps to a "
    "parameter ref. Values are normalized 0..1 as the lane stores them; a lane's value at a beat is held or linear "
    "between its points (segment curves are not applied); a section's end is the value arriving there, so a step "
    "exactly at the end belongs to the next section. A lane whose points.get pointsHash differs from the listed one "
    "changed between the reads and is not measured. Truncated lanes are also excluded. Per section and lane: "
    "start, end, min and max value, travel "
    "(summed absolute change), its direction, travelPerBar, and rampIntoEnd, the change over the last bar before the "
    "section's end. Lanes without a ref are listed with their reason and not measured.",
    compute,
    scope="whole",
    units={"start": "normalized", "travel": "normalized", "rampIntoEnd": "normalized"},
)

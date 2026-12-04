"""When the arrangement first reaches its fullest point: a time-to-peak proxy from layer density, not from audio."""

from __future__ import annotations

from collections.abc import Mapping
from statistics import fmean
from typing import Any

from bitwig_agent.analysis.metrics import Metric, Whole
from bitwig_agent.project_analysis.metrics.base import rounded
from bitwig_agent.project_analysis.metrics.density import bar_rows
from bitwig_agent.project_analysis.model import Song


def first(song: Song, bars: list[dict[str, Any]], field: str) -> dict[str, Any]:
    top = max(row[field] for row in bars)
    row = next(r for r in bars if r[field] == top)
    beat = row["startBeat"]
    seconds = song.seconds(beat)
    return {
        "value": top,
        "bar": row["bar"],
        "beat": beat,
        "seconds": None if seconds is None else rounded(seconds, 2),
        "section": next((s.name for s in song.sections if s.start <= beat < s.end), None),
    }


def compute(whole: Whole, params: Mapping[str, Any]) -> dict[str, Any]:
    song: Song = whole.data
    bars = bar_rows(song)
    sounding = [n.start for t in song.tracks for n in t.notes] + [r.start for t in song.tracks for r in t.regions]
    means = []
    for section in song.sections:
        inside = [r["activeTracks"] for r in bars if section.start <= r["startBeat"] < section.end]
        means.append((fmean(inside) if inside else 0.0, section))
    top = max(m for m, _ in means)
    densest = next(s for m, s in means if m == top)
    start = min(sounding, default=None)
    return {
        "firstSoundBeat": start,
        "firstMaxActiveTracks": first(song, bars, "activeTracks"),
        "firstMaxOnsetsPerBeat": first(song, bars, "onsetsPerBeat"),
        "firstDensestSection": {
            "name": densest.name,
            "startBeat": densest.start,
            "startSeconds": None if song.tempo is None else rounded(song.tempo.seconds(densest.start), 2),
            "activeTracksMean": rounded(top),
        },
    }


METRIC = Metric(
    "project.peak",
    ("project",),
    "The first bar where the count of active tracks (as project.density counts them) reaches its song maximum, the "
    "first bar where note onsets per beat do, and the first section with the highest mean active tracks; seconds "
    "follow the project tempo from offsetBeats.",
    compute,
    scope="whole",
    units={"beat": "beats", "seconds": "seconds"},
)

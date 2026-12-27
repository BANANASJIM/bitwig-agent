"""When the arrangement first reaches its fullest point: a time-to-peak proxy from layer density, not from audio."""

from __future__ import annotations

from collections.abc import Mapping
from statistics import fmean
from typing import Any

from bitwig_agent.analysis.metrics import Metric, Whole
from bitwig_agent.project_analysis.metrics.base import unpack
from bitwig_agent.project_analysis.metrics.density import bar_rows
from bitwig_agent.project_analysis.model import Song

NO_BARS = "no whole bar lies in the analyzed span"
NO_SECTIONS = "no section lies in the analyzed span"


def first(
    song: Song, bars: list[dict[str, Any]], field: str, sections: list[tuple[str | None, float, float]]
) -> dict[str, Any]:
    if not bars:
        return {"value": None, "reason": NO_BARS}
    top = max(row[field] for row in bars)
    row = next(r for r in bars if r[field] == top)
    beat = row["startBeat"]
    seconds = song.seconds(beat)
    return {
        "value": top,
        "bar": row["bar"],
        "beat": beat,
        "seconds": None if seconds is None else round(seconds, 2),
        "section": next((name for name, start, end in sections if start <= beat < end), None),
    }


def compute(whole: Whole, params: Mapping[str, Any]) -> dict[str, Any]:
    song, parts = unpack(whole)
    bars = bar_rows(song)
    named = [(section.name, start, end) for section, start, end in parts]
    sounding = [n.start for t in song.tracks for n in t.notes] + [
        r.start for t in song.tracks for r in t.regions if not r.muted and (r.kind or t.kind) != "instrument"
    ]
    means = []
    for section, start, end in parts:
        inside = [r["activeTracks"] for r in bars if start <= r["startBeat"] < end]
        if inside:
            means.append((fmean(inside), section.name, start))
    densest: dict[str, Any] = {"name": None, "reason": NO_SECTIONS if not parts else NO_BARS}
    if means:
        top = max(m for m, _, _ in means)
        _, name, start = next(m for m in means if m[0] == top)
        seconds = song.seconds(start)
        densest = {
            "name": name,
            "startBeat": start,
            "startSeconds": None if seconds is None else round(seconds, 2),
            "activeTracksMean": round(top, 3),
        }
    return {
        "firstSoundBeat": min(sounding, default=None),
        "firstMaxActiveTracks": first(song, bars, "activeTracks", named),
        "firstMaxOnsetsPerBeat": first(song, bars, "onsetsPerBeat", named),
        "firstDensestSection": densest,
    }


METRIC = Metric(
    "project.peak",
    ("project",),
    "The first whole bar where the count of active tracks (as project.density counts them) reaches its maximum over "
    "the analyzed span, the first bar where note onsets per beat do, and the first section (with a whole bar) with the "
    "highest mean active tracks; seconds follow the project tempo from offsetBeats. Without a whole bar the fields "
    "are null with a reason.",
    compute,
    scope="whole",
    units={"beat": "beats", "seconds": "seconds"},
)

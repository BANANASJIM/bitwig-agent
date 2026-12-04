"""Layer density: which tracks sound per bar and per section, note onsets per beat, and the layers each section adds
or removes against the section before it."""

from __future__ import annotations

from collections.abc import Mapping
from statistics import fmean
from typing import Any

from bitwig_agent.analysis.metrics import Metric, Whole
from bitwig_agent.project_analysis.metrics.base import rounded, span, unpack
from bitwig_agent.project_analysis.model import Song

NO_BARS = "no whole bar lies in the section"
NO_BARS_IN_SPAN = "no whole bar lies in the analyzed span"


def active(song: Song, start: float, end: float) -> list[str]:
    """The names of the tracks that sound in [start, end), in track order."""
    return [t.name for t in song.tracks if t.sounding(start, end)]


def onsets(song: Song, start: float, end: float) -> int:
    return sum(1 for t in song.tracks for n in t.notes if start <= n.start < end)


def bar_rows(song: Song) -> list[dict[str, Any]]:
    rows = []
    for bar in song.bars():
        names = active(song, bar.start, bar.end)
        count = onsets(song, bar.start, bar.end)
        rows.append(
            {
                **bar.fields(),
                "activeTracks": len(names),
                "onsets": count,
                "onsetsPerBeat": rounded(count / (bar.end - bar.start)),
            }
        )
    return rows


def compute(whole: Whole, params: Mapping[str, Any]) -> dict[str, Any]:
    song, parts = unpack(whole)
    bars = bar_rows(song)
    sections = []
    previous: list[str] | None = None
    for section, start, end in parts:
        inside = [row for row in bars if start <= row["startBeat"] < end]
        layers = active(song, start, end)
        row: dict[str, Any] = {
            **span(section),
            "layers": layers,
            "activeTracksMean": rounded(fmean(r["activeTracks"] for r in inside)) if inside else None,
            "activeTracksMax": max((r["activeTracks"] for r in inside), default=None),
            "onsetsPerBeat": rounded(onsets(song, start, end) / (end - start)),
        }
        if not inside:
            row["reason"] = NO_BARS
        if previous is not None:
            row["added"] = [name for name in layers if name not in previous]
            row["removed"] = [name for name in previous if name not in layers]
        sections.append(row)
        previous = layers
    counts = [r["activeTracks"] for r in bars]
    return {
        "tracks": len(song.tracks),
        "activeTracksMax": max(counts, default=None),
        "activeTracksMean": rounded(fmean(counts)) if counts else None,
        "onsetsPerBeatMax": max((r["onsetsPerBeat"] for r in bars), default=None),
        **({} if bars else {"reason": NO_BARS_IN_SPAN}),
        "sections": sections,
        "bars": bars,
    }


METRIC = Metric(
    "project.density",
    ("project",),
    "A track is active in a bar or section when a note of it (instrument track) or a clip of it (audio track) "
    "overlaps that span; onsets count note starts in the span; added/removed compare a section's active tracks with "
    "the previous section's. Without a whole bar the counts are null with a reason.",
    compute,
    scope="whole",
    units={"activeTracks": "tracks", "onsetsPerBeat": "note onsets per beat"},
)

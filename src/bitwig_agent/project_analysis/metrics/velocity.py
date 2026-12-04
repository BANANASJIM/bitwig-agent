"""Velocity variation per track and per section, and how many notes Bitwig randomizes at playback."""

from __future__ import annotations

from collections.abc import Mapping
from statistics import fmean, pstdev
from typing import Any

from bitwig_agent.analysis.metrics import Metric, Whole
from bitwig_agent.project_analysis.metrics.base import rounded, span
from bitwig_agent.project_analysis.model import Note, Song


def stats(notes: list[Note]) -> dict[str, Any]:
    values = [n.velocity for n in notes]
    return {
        "notes": len(values),
        "mean": rounded(fmean(values), 2),
        "stdev": rounded(pstdev(values), 2),
        "min": min(values),
        "max": max(values),
        "distinct": len(set(values)),
        "spreadShare": rounded(sum(1 for n in notes if n.velocity_spread) / len(notes)),
        "chanceShare": rounded(sum(1 for n in notes if n.chance is not None and n.chance < 1) / len(notes)),
    }


def compute(whole: Whole, params: Mapping[str, Any]) -> dict[str, Any]:
    song: Song = whole.data
    every = [n for t in song.tracks for n in t.notes]
    sections = []
    for section in song.sections:
        inside = [n for n in every if section.start <= n.start < section.end]
        if inside:
            sections.append({**span(section), **stats(inside)})
    return {
        **(stats(every) if every else {"notes": 0}),
        "tracks": [{"track": t.name, **stats(list(t.notes))} for t in song.tracks if t.notes],
        "sections": sections,
    }


METRIC = Metric(
    "project.velocity",
    ("project",),
    "Written note velocities (1-127): mean, population standard deviation, extremes and distinct values over the song, "
    "per track and per section; spreadShare is the share of notes with a velocitySpread operator and chanceShare the "
    "share with chance below 1 (Bitwig re-rolls both at playback).",
    compute,
    scope="whole",
    units={
        "mean": "velocity",
        "stdev": "velocity",
        "spreadShare": "fraction of notes",
        "chanceShare": "fraction of notes",
    },
)

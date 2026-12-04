"""Phrase lengths: each section's length in bars and the largest power of two (up to 32) that divides it."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from typing import Any

from bitwig_agent.analysis.metrics import Metric, Whole
from bitwig_agent.project_analysis.metrics.base import rounded, span
from bitwig_agent.project_analysis.model import Song

LARGEST_UNIT = 32
EPSILON = 1e-6


def multiple_of(bars: float) -> int | None:
    """The largest of 32, 16, 8, 4, 2, 1 that divides a whole number of bars; None for a fractional length."""
    if abs(bars - round(bars)) > EPSILON or round(bars) == 0:
        return None
    whole, unit = round(bars), LARGEST_UNIT
    while whole % unit:
        unit //= 2
    return unit


def compute(whole: Whole, params: Mapping[str, Any]) -> dict[str, Any]:
    song: Song = whole.data
    sections = []
    for section in song.sections:
        bars = section.length / song.beats_per_bar
        start = song.bar_of(section.start)
        sections.append(
            {
                **span(section),
                "startBar": rounded(start),
                "bars": rounded(bars),
                "startsOnBarLine": abs(start - round(start)) < EPSILON,
                "multipleOf": multiple_of(bars),
            }
        )
    lengths = Counter(row["bars"] for row in sections)
    units = Counter(row["multipleOf"] for row in sections)
    return {
        "lengthsInBars": {str(k): v for k, v in sorted(lengths.items())},
        "sectionsByMultipleOf": {str(k): v for k, v in sorted(units.items(), key=lambda kv: kv[0] or 0)},
        "sections": sections,
    }


METRIC = Metric(
    "project.phrases",
    ("project",),
    "Section length in bars of the song's meter; multipleOf is the largest power of two up to 32 that divides a whole "
    "number of bars (null when the length is fractional); startsOnBarLine says the section begins on a bar line.",
    compute,
    scope="whole",
    units={"bars": "bars", "startBar": "bar (1-based)"},
)

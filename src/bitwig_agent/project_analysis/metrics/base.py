"""Helpers every project metric shares. A project metric is a shared-core `analysis.metrics.Metric` named
`project.<name>` whose compute takes the whole song model and the call's parameters."""

from __future__ import annotations

from typing import Any

from bitwig_agent.project_analysis.model import SongSection

NAMES = ("C", "C#", "D", "Eb", "E", "F", "F#", "G", "Ab", "A", "Bb", "B")
"""Pitch-class names, one spelling each."""


def span(section: SongSection) -> dict[str, Any]:
    """How every per-section row starts."""
    return {"name": section.name, "startBeat": section.start, "endBeat": section.end}


def rounded(value: float, digits: int = 3) -> float:
    return round(value, digits)

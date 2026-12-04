"""What a metric is: a named pure function of the song model, with the one sentence that explains its method."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from bitwig_agent.project_analysis.model import Section, Song


@dataclass(frozen=True)
class Options:
    melody_tracks: tuple[str, ...] | None = None  # None: every pitched track


@dataclass(frozen=True)
class Metric:
    name: str
    method: str
    """How the values are computed, in one sentence: returned with every result so each number is explainable."""
    compute: Callable[[Song, Options], dict[str, Any]]
    """{value, sections?, bars?, tracks?, units?}: song-level values, then per section, per bar or per track."""
    extra: str | None = None
    """The optional package extra the metric needs, or None."""


def span(section: Section) -> dict[str, Any]:
    """How every per-section row starts."""
    return {"name": section.name, "startBeat": section.start, "endBeat": section.end}


def rounded(value: float, digits: int = 3) -> float:
    return round(value, digits)

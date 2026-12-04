"""Helpers every project metric shares. A project metric is a shared-core `analysis.metrics.Metric` named
`project.<name>`, scope "whole": compute takes `Whole(song, sections)` (sections resolved to beats) and the call's
parameters."""

from __future__ import annotations

from bitwig_agent.analysis.metrics import Whole
from bitwig_agent.analysis.sections import Section
from bitwig_agent.project_analysis.model import Song, beats


def unpack(whole: Whole) -> tuple[Song, list[tuple[Section, float, float]]]:
    """The song and each section with its start and end beat."""
    return whole.data, [(s, *beats(s)) for s in whole.sections]

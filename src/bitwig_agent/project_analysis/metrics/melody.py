"""Melodic shape of a line: range, step/leap motion, contour and where the climax falls.

A track's line is its skyline: the highest pitch at each onset, so a chord track reads as its top voice.
"""

from __future__ import annotations

import itertools
from collections.abc import Mapping
from statistics import fmean
from typing import Any

from bitwig_agent.analysis.metrics import Metric, Whole
from bitwig_agent.analysis.sections import Section
from bitwig_agent.project_analysis.metrics.base import NAMES, rounded, span, unpack
from bitwig_agent.project_analysis.model import Note, Song, Track

STEP = 2
"""An interval of 1 or 2 semitones is a step, a larger one a leap, 0 a repeat."""


def name(pitch: int) -> str:
    """Scientific pitch notation with middle C (MIDI 60) as C4."""
    return f"{NAMES[pitch % 12]}{pitch // 12 - 1}"


def skyline(notes: tuple[Note, ...]) -> list[Note]:
    top: dict[float, Note] = {}
    for note in notes:
        if note.start not in top or note.pitch > top[note.start].pitch:
            top[note.start] = note
    return [top[beat] for beat in sorted(top)]


def line(song: Song, parts: list[tuple[Section, float, float]], track: Track) -> dict[str, Any]:
    notes = skyline(track.notes)
    intervals = [b.pitch - a.pitch for a, b in itertools.pairwise(notes)]
    steps = sum(1 for i in intervals if 0 < abs(i) <= STEP)
    leaps = sum(1 for i in intervals if abs(i) > STEP)
    climax = max(notes, key=lambda n: (n.pitch, -n.start))
    first, last = notes[0].start, max(n.end for n in notes)
    sections = []
    for section, start, end in parts:
        inside = [n.pitch for n in notes if start <= n.start < end]
        if inside:
            sections.append(
                {
                    **span(section),
                    "notes": len(inside),
                    "low": name(min(inside)),
                    "high": name(max(inside)),
                    "meanPitch": rounded(fmean(inside), 2),
                }
            )
    return {
        "track": track.name,
        "notes": len(notes),
        "range": {
            "low": name(min(n.pitch for n in notes)),
            "high": name(climax.pitch),
            "semitones": climax.pitch - min(n.pitch for n in notes),
        },
        "intervals": {
            "steps": steps,
            "leaps": leaps,
            "repeats": len(intervals) - steps - leaps,
            "stepShare": rounded(steps / (steps + leaps)) if steps + leaps else None,
            "meanAbsSemitones": rounded(fmean(abs(i) for i in intervals)) if intervals else None,
            "largestLeap": max((abs(i) for i in intervals), default=0),
        },
        "contour": {
            "up": sum(1 for i in intervals if i > 0),
            "down": sum(1 for i in intervals if i < 0),
            "same": sum(1 for i in intervals if i == 0),
        },
        "climax": {
            "pitch": name(climax.pitch),
            "beat": climax.start,
            "bar": rounded(song.bar_of(climax.start)),
            "position": rounded((climax.start - first) / (last - first)) if last > first else 0.0,
        },
        "sections": sections,
    }


def compute(whole: Whole, params: Mapping[str, Any]) -> dict[str, Any]:
    song, parts = unpack(whole)
    wanted = params.get("melodyTracks")
    chosen = [t for t in song.tracks if t.pitched and (wanted is None or t.name in wanted)]
    return {"tracks": [line(song, parts, track) for track in chosen]}


METRIC = Metric(
    "project.melody",
    ("project",),
    "Each pitched track's skyline (highest pitch per onset; melodyTracks narrows the tracks): range, intervals between "
    "consecutive onsets (step 1-2 semitones, leap more, repeat 0; stepShare = steps / (steps + leaps)), contour "
    "direction counts, and the climax (first onset of the highest pitch) with its position from first onset (0) to "
    "last note end (1).",
    compute,
    scope="whole",
    units={"semitones": "semitones", "beat": "beats", "position": "fraction of the line's span"},
)

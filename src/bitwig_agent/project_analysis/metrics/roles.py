"""What each pitched or drum track does in note terms: register (lowest, median, highest pitch) and texture (how many
notes sound together), the objective inputs a role label would be judged from. No label is assigned."""

from __future__ import annotations

from collections.abc import Mapping
from statistics import fmean, median
from typing import Any

from bitwig_agent.analysis.metrics import Metric, Whole
from bitwig_agent.analysis.pitch import FLAT_NAMES, note_name
from bitwig_agent.project_analysis.model import Track


def polyphony(track: Track) -> float:
    """The mean number of the track's notes sounding at each of its onsets."""
    onsets = sorted({n.start for n in track.notes})
    return fmean(sum(1 for n in track.notes if n.start <= t < n.end) for t in onsets)


def row(track: Track) -> dict[str, Any]:
    pitches = [n.pitch for n in track.notes]
    middle = round(median(pitches))
    return {
        "track": track.name,
        "drums": track.drums,
        "notes": len(pitches),
        "low": note_name(min(pitches), FLAT_NAMES),
        "median": note_name(middle, FLAT_NAMES),
        "high": note_name(max(pitches), FLAT_NAMES),
        "medianPitch": middle,
        "polyphony": round(polyphony(track), 2),
    }


def compute(whole: Whole, params: Mapping[str, Any]) -> dict[str, Any]:
    return {"tracks": [row(t) for t in whole.data.tracks if t.notes]}


METRIC = Metric(
    "project.roles",
    ("project",),
    "Per track with notes: lowest, median and highest written pitch (a drum track's pitches are pad keys), and "
    "polyphony, the mean count of the track's notes sounding at each of its onsets. Descriptors only; a role label "
    "(bass, lead, pad) is left to whoever reads them.",
    compute,
    scope="whole",
    units={"medianPitch": "MIDI note", "polyphony": "notes"},
)

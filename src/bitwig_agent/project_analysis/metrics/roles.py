"""What each pitched or drum track does in note terms: register (lowest, median, highest pitch) and texture (how many
notes sound together), over the song and per section; the objective inputs a role label would be judged from. No
label is assigned."""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Mapping
from statistics import fmean, median
from typing import Any

from bitwig_agent.analysis.metrics import Metric, Whole
from bitwig_agent.analysis.pitch import FLAT_NAMES, note_name
from bitwig_agent.project_analysis.metrics.base import unpack
from bitwig_agent.project_analysis.model import Note, Track


def polyphony(notes: list[Note]) -> float:
    """The mean number of the notes sounding at each of their onsets: a sweep over sorted starts and ends."""
    starts = sorted(n.start for n in notes)
    ends = sorted(n.end for n in notes)
    onsets = sorted(set(starts))
    return fmean(bisect_right(starts, t) - bisect_right(ends, t) for t in onsets)


def ref(track: Track) -> dict[str, Any]:
    return {"kind": "track", "id": track.id, "name": track.name}


def register(notes: list[Note]) -> dict[str, Any]:
    pitches = [n.pitch for n in notes]
    middle = round(median(pitches))
    return {
        "notes": len(pitches),
        "low": note_name(min(pitches), FLAT_NAMES),
        "median": note_name(middle, FLAT_NAMES),
        "high": note_name(max(pitches), FLAT_NAMES),
        "medianPitch": middle,
        "polyphony": round(polyphony(notes), 2),
    }


def compute(whole: Whole, params: Mapping[str, Any]) -> dict[str, Any]:
    song, parts = unpack(whole)
    tracks = [t for t in song.tracks if t.notes]
    sections = []
    for section, start, end in parts:
        rows = []
        for track in tracks:
            inside = [n for n in track.notes if start <= n.start < end]
            if inside:
                rows.append({"track": ref(track), **register(inside)})
        sections.append({**section.fields(), "tracks": rows})
    return {
        "tracks": [{"track": ref(t), "drums": t.drums, **register(list(t.notes))} for t in tracks],
        "sections": sections,
    }


METRIC = Metric(
    "project.roles",
    ("project",),
    "Per track with notes, over the song and per section: lowest, median and highest written pitch (a drum track's "
    "pitches are pad keys), and polyphony, the mean count of the track's notes sounding at each of its onsets. "
    "Descriptors only; a role label (bass, lead, pad) is left to whoever reads them.",
    compute,
    scope="whole",
    units={"medianPitch": "MIDI note", "polyphony": "notes"},
)

"""Harmony from the written notes: the key of the song and of each section, and a chord and Roman numeral per bar.

music21 (BSD-3-Clause, the optional [analysis] extra) does the music theory: Krumhansl-Schmuckler key finding on the
duration-weighted pitch-class distribution, chord naming and Roman numerals against the key of the analyzed span. Drum tracks are left
out. A bar's chord is an estimate from its pitch classes, not a transcription of a performance.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Mapping
from typing import Any

from bitwig_agent.analysis.metrics import Metric, Whole
from bitwig_agent.analysis.pitch import FLAT_NAMES, key_spec, normalize
from bitwig_agent.project_analysis.metrics.base import unpack
from bitwig_agent.project_analysis.model import Song

CHORD_TONE_SHARE = 0.5
"""A pitch class is a chord tone of a bar when it sounds at least this share of the bar's most sounding pitch class."""
BASS_SHARE = 0.25
"""The bass is the lowest pitch that sounds at least this share of the bar (else the lowest pitch)."""
MAX_CHORD_TONES = 5
DEGREE = re.compile(r"[b#-]*[iIvV]+[o\u00b0\u00f8/+]?")
FLAT_SPELLING = re.compile(r"\b([A-G])-(?=$|\s)")


def weights(song: Song, start: float, end: float) -> tuple[list[float], dict[int, float]]:
    """Beats each pitch class sounds in [start, end), and beats per MIDI pitch, over the pitched tracks."""
    classes = [0.0] * 12
    pitches: dict[int, float] = {}
    for track in song.tracks:
        if not track.pitched:
            continue
        for note in track.notes:
            overlap = min(note.end, end) - max(note.start, start)
            if overlap > 0:
                classes[note.pitch % 12] += overlap
                pitches[note.pitch] = pitches.get(note.pitch, 0.0) + overlap
    return classes, pitches


def find_key(classes: list[float]) -> Any:
    """music21's Krumhansl-Schmuckler solution for a pitch-class distribution, or None for silence."""
    from music21 import analysis, note, stream  # noqa: PLC0415 - the optional [analysis] extra

    if not any(classes):
        return None
    notes: Any = stream.Stream()
    for pc, beats in enumerate(classes):
        if beats > 0:
            n = note.Note(60 + pc)
            n.quarterLength = beats
            notes.append(n)
    return analysis.discrete.KrumhanslSchmuckler().getSolution(notes)


def key_row(found: Any, start: float, end: float) -> dict[str, Any] | None:
    """The key found over [start, end): the whole song, a cropped span or one section."""
    if found is None:
        return None
    return {
        "name": f"{normalize(found.tonic.name)} {found.mode}",
        "spec": key_spec(found.tonic.name, found.mode),
        "tonic": normalize(found.tonic.name),
        "mode": found.mode,
        "correlation": round(found.correlationCoefficient, 3),
        "candidates": [f"{normalize(k.tonic.name)} {k.mode}" for k in found.alternateInterpretations[:2]],
        "startBeat": start,
        "endBeat": end,
    }


def chord_row(classes: list[float], pitches: dict[int, float], length: float, song_key: Any) -> dict[str, Any] | None:
    from music21 import chord, pitch, roman  # noqa: PLC0415 - the optional [analysis] extra

    top = max(classes)
    if top <= 0:
        return None
    tones = sorted((pc for pc in range(12) if classes[pc] >= CHORD_TONE_SHARE * top), key=lambda pc: -classes[pc])
    tones = tones[:MAX_CHORD_TONES]
    held = [p for p, beats in pitches.items() if beats >= BASS_SHARE * length]
    bass = min(held or pitches)
    voiced = [bass] + [bass + (pc - bass) % 12 for pc in tones if pc != bass % 12]
    found = chord.Chord(voiced)
    row: dict[str, Any] = {
        "pitchClasses": {FLAT_NAMES[pc]: round(classes[pc] / sum(classes), 3) for pc in tones},
        "bass": FLAT_NAMES[bass % 12],
        "chord": FLAT_SPELLING.sub(r"\1b", found.pitchedCommonName),
    }
    if song_key is not None:
        numeral = roman.romanNumeralFromChord(found, song_key)
        row["roman"] = numeral.figure
        row["degree"] = degree(numeral.figure)
        step, accidental = song_key.getScaleDegreeAndAccidentalFromPitch(pitch.Pitch(bass % 12))
        row["bassDegree"] = (accidental.modifier.replace("-", "b") if accidental else "") + str(step)
    return row


def degree(figure: str) -> str:
    """A Roman numeral figure without its inversion and added-tone figures: "bVI7" -> "bVI", "viio65" -> "viio"."""
    found = DEGREE.match(figure)
    return found.group(0) if found else figure


def runs(labels: list[str | None]) -> list[dict[str, Any]]:
    """Consecutive equal labels merged: [{label, bars}]."""
    out: list[dict[str, Any]] = []
    for label in labels:
        if out and out[-1]["label"] == label:
            out[-1]["bars"] += 1
        else:
            out.append({"label": label, "bars": 1})
    return out


def compute(whole: Whole, params: Mapping[str, Any]) -> dict[str, Any]:
    song, parts = unpack(whole)
    song_key = find_key(weights(song, 0.0, song.end)[0])
    bars = []
    for bar in song.bars():
        classes, pitches = weights(song, bar.start, bar.end)
        row = chord_row(classes, pitches, bar.end - bar.start, song_key)
        bars.append({**bar.fields(), **(row or {"chord": None})})
    sections = []
    for section, start, end in parts:
        inside = [row for row in bars if start <= row["startBeat"] < end]
        labels = [row.get("degree") or row["chord"] for row in inside]
        basses = [row.get("bassDegree") for row in inside]
        sections.append(
            {
                **section.fields(),
                "key": key_row(find_key(weights(song, start, end)[0]), start, end),
                "progression": runs(labels),
                "bassProgression": runs(basses),
            }
        )
    named = [row["degree"] for row in bars if row.get("degree")]
    return {
        "key": key_row(song_key, song.start, song.end),
        "pitchedTracks": [t.name for t in song.tracks if t.pitched],
        "degrees": dict(Counter(named).most_common()),
        "sections": sections,
        "bars": bars,
    }


METRIC = Metric(
    "project.harmony",
    ("project",),
    "Key: music21 Krumhansl-Schmuckler on the beats each pitch class sounds (drum tracks left out), over the analyzed "
    "span (the whole song unless a span crops it; the key row names its beats) and over each section. Per bar: pitch "
    "classes sounding at least half as long as the bar's top pitch class are the chord tones and the bass is the "
    "lowest pitch sounding at least a quarter of the bar; music21 names the chord, its Roman numeral (figure, and "
    "degree without figures) and the bass's scale degree in the span's key; each section's progression and bass "
    "progression merge equal neighbours.",
    compute,
    scope="whole",
    requires="analysis",
    units={"pitchClasses": "share of the bar's sounding pitch-class beats"},
)

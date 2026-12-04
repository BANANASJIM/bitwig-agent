"""song.view format=intent: the view's records as an intent skeleton (a pure function of the result).

The skeleton uses the same shape the intent schema defines (`protocol/song.py`, decision 0010): what the view shows
becomes what the intent expects, so "lock what is good" and regression checks start from the current state. It
carries only what the view read at its level (L0 map; L1 layers and chords; L2 exact notes) and never anything
unreadable: a layer, a track's notes or a chord that is `unknown`, or that has no chord symbol reading back to the same
tones, is left out, since absent means no expectation.
Tolerances are not emitted: the code holds no defaults.
"""

from __future__ import annotations

import json
import re
from typing import Any

from bitwig_agent.analysis.pitch import pitch_class
from bitwig_agent.song import chords

GRID_LEVEL, NOTES_LEVEL = 1, 2
DEFAULT_CHANNEL = 0
FLAT_ROOT = re.compile(r"(?<![^/])([A-G])-")  # music21 spells a flat root or bass with '-'


def bar_key(first: int, last: int) -> str:
    return str(first) if first == last else f"{first}-{last}"


def export(view: dict[str, Any]) -> dict[str, Any]:
    song = view["song"]
    names = [t["name"] for t in view["tracks"]]
    ambiguous = {n for n in names if names.count(n) > 1}  # matched by name, so a shared name is never locked
    declared = song["key"]["declared"]
    out: dict[str, Any] = {
        "intent": 1,
        "timeline": {"originBeat": song["originBeat"]},
        "song": {
            k: v
            for k, v in {
                "bpm": song["bpm"],
                "timeSignature": song["timeSignature"],
                "key": declared.get("spec"),
                "bars": round(song["bars"]),
            }.items()
            if v is not None
        },
        "sections": [
            {"name": s["name"], "bars": bar_key(round(s["startBar"]), round(s["startBar"] + s["bars"]) - 1)}
            for s in view["sections"]
            if s["marker"] is not None
        ],
        "tracks": {
            t["name"]: {"kind": t["type"].lower(), **({"drums": t["drums"]} if "drums" in t else {})}
            for t in view["tracks"]
            if t["name"] not in ambiguous
        },
    }
    if view["level"] >= GRID_LEVEL:
        out["bars"] = bar_intents(view["bars"])
    if view["level"] >= NOTES_LEVEL:
        out["notes"] = note_intents(view["notes"], ambiguous)
        if "truncated" in view:  # the view stops at a bar line, so every bar listed is whole; later ones are absent
            out["truncated"] = view["truncated"]
    return out


def bar_intents(ranges: list[dict[str, Any]]) -> dict[str, Any]:
    out: dict[str, dict[str, Any]] = {}
    for item in ranges:
        if not any("unknown" in layer for layer in item["layers"]):
            sounding = [layer["track"] for layer in item["layers"] if not layer.get("mute")]
            out.setdefault(bar_key(item["from"], item["to"]), {})["layers"] = sounding
        for row in item["perBar"]:
            symbol = chord_symbol(row["chord"]) if isinstance(row["chord"], dict) and "name" in row["chord"] else None
            if symbol is not None:
                out.setdefault(str(row["bar"]), {})["chord"] = symbol
    return out


def chord_symbol(chord: dict[str, Any]) -> str | None:
    """The chord symbol of a bar's tones and bass ("Dm", "Bb", "Dm/F"), in the flat spelling an agent writes, or None
    when music21's name for it does not read back to the same tones and bass (an extended or unnamed chord): such a
    bar is not locked, as absent means no expectation.

    A bar with a chord means the harmony metric ran, so music21 (its optional extra) is installed.
    """
    from music21 import chord as m21chord  # noqa: PLC0415 - the optional [analysis] extra
    from music21 import harmony, pitch  # noqa: PLC0415

    bass = chord["bass"]
    voiced = [pitch.Pitch(f"{bass}2"), *(pitch.Pitch(f"{tone}3") for tone in chord["tones"] if tone != bass)]
    figure = FLAT_ROOT.sub(r"\1b", harmony.chordSymbolFigureFromChord(m21chord.Chord(voiced)))
    try:
        tones, read_bass = chords.parse(figure)
    except chords.ChordError:
        return None
    sounding = {pitch_class(t) for t in chord["tones"]} | {pitch_class(bass)}
    return figure if tones == sounding and read_bass == pitch_class(bass) else None


def note_intents(tracks: list[dict[str, Any]], ambiguous: set[str]) -> dict[str, Any]:
    return {
        t["track"]: {"exact": {str(b["bar"]): [note_intent(n) for n in b["notes"]] for b in t["bars"]}}
        for t in tracks
        if "unknown" not in t and t["track"] not in ambiguous
    }


def note_intent(note: dict[str, Any]) -> dict[str, Any]:
    out = {k: note[k] for k in ("beat", "pitch", "duration", "velocity")}
    return out | ({"channel": note["channel"]} if note["channel"] != DEFAULT_CHANNEL else {})


def render(view: dict[str, Any]) -> str:
    return json.dumps(export(view), indent=2, ensure_ascii=False) + "\n"

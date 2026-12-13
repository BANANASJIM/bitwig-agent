"""song.view format=intent: the view's records as an intent skeleton (a pure function of the result).

The skeleton uses the same shape the intent schema defines (`protocol/song.py`, decision 0010): what the view shows
becomes what the intent expects, so "lock what is good" and regression checks start from the current state. It
carries only what the view read at its level (L0 map; L1 layers and chords; L2 exact notes; L3 device names, the sidechain source and the automation shape
per section of each device parameter) and never anything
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
from bitwig_agent.song.constants import GRID_LEVEL, MIX_LEVEL, NOTES_LEVEL

DEFAULT_CHANNEL = 0
FLAT_ROOT = re.compile(r"(?<![^/])([A-G])-")  # music21 spells a flat root or bass with '-'


def bar_key(first: int, last: int) -> str:
    return str(first) if first == last else f"{first}-{last}"


def shared_names(view: dict[str, Any]) -> dict[str, list[str]]:
    """The track ids behind each name that more than one track has: the intent matches by name, so none is locked."""
    ids: dict[str, list[str]] = {}
    for track in view["tracks"]:
        ids.setdefault(track["name"], []).append(track["ref"]["id"])
    return {name: found for name, found in ids.items() if len(found) > 1}


def omitted(view: dict[str, Any]) -> tuple[dict[str, str], ...]:
    """The shaping warning naming the tracks the intent leaves out for sharing a name, with their ids."""
    shared = shared_names(view)
    if not shared:
        return ()
    named = "; ".join(f"{name!r}: {', '.join(found)}" for name, found in shared.items())
    return (
        {
            "warning": "tracks_omitted",
            "message": "Left out of the intent, which names tracks, because several tracks share the name (track ids): "
            + named
            + ". Rename them to lock them.",
        },
    )


def export(view: dict[str, Any]) -> dict[str, Any]:
    song = view["song"]
    ambiguous = set(shared_names(view))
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
    if view["level"] >= MIX_LEVEL:
        out["mix"] = mix_intents(view, ambiguous)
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


def bar_range(section: dict[str, Any]) -> str | None:
    first = round(section["startBar"])
    last = round(section["startBar"] + section["bars"]) - 1
    return bar_key(first, last) if last >= first else None


def device_ref(device: dict[str, Any], chain: list[dict[str, Any]]) -> str | int:
    """A device by name, or by chain position where the chain has two of that name."""
    name: str | int = device["name"] if sum(d["name"] == device["name"] for d in chain) == 1 else device["index"]
    return name


def sidechain_intent(chain: list[dict[str, Any]], ambiguous: set[str]) -> dict[str, Any] | None:
    """The first device with a sidechain fed by a track, as the intent says it (one sidechain per track: the schema's)."""
    for device in chain:
        if isinstance(device["sidechains"], dict):
            continue
        for component in device["sidechains"]:
            feeder = ((component.get("source") or {}).get("track") or {}).get("name")
            if feeder is not None and feeder not in ambiguous:
                return {"device": device["name"], "from": feeder}
    return None


def automation_intents(
    lanes: list[dict[str, Any]], chain: list[dict[str, Any]], marked: dict[str, dict[str, Any]]
) -> list[dict[str, Any]]:
    """Each readable lane of a device parameter, per section a cue marker starts: its direction and range."""
    by_index = {d["index"]: d for d in chain}
    out = []
    for lane in lanes:
        owner = (lane["target"] or {}).get("owner") or {}
        device = by_index.get(owner.get("index")) if owner.get("kind") == "device" else None
        if device is None or "unknown" in lane:
            continue
        name = lane["name"] or lane["target"]["id"]
        for row in lane["sections"]:
            bars = bar_range(marked[row["section"]]) if row["section"] in marked else None
            if bars is not None:
                out.append(
                    {
                        "parameter": {"device": device_ref(device, chain), "name": name},
                        "bars": bars,
                        "direction": row["direction"],
                        "range": [row["min"], row["max"]],
                    }
                )
    return out


def mix_intents(view: dict[str, Any], ambiguous: set[str]) -> dict[str, Any]:
    """The mix of each track the view read whole: its device names in order, the sidechain source and the automation
    shape per section; a chain, lane or sidechain that is `unknown` is left out (absent means no expectation)."""
    marked = {s["name"]: s for s in view["sections"] if s["marker"] is not None}
    out: dict[str, Any] = {}
    for record in view["mix"]:
        chain, name = record["devices"], record["track"]
        if name in ambiguous:
            continue
        entry: dict[str, Any] = {}
        if not isinstance(chain, dict):
            if chain:
                entry["devices"] = [{"name": d["name"]} for d in chain]
            if sidechain := sidechain_intent(chain, ambiguous):
                entry["sidechain"] = sidechain
            if not isinstance(record["automation"], dict) and (
                lanes := automation_intents(record["automation"], chain, marked)
            ):
                entry["automation"] = lanes
        if entry:
            out[name] = entry
    return out


def render(view: dict[str, Any]) -> str:
    return json.dumps(export(view), indent=2, ensure_ascii=False) + "\n"

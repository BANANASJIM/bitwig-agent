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
            {"name": s["name"], "bars": bars}
            for s in view["sections"]
            if s["marker"] is not None and (bars := bar_range(s)) is not None
        ],
        "tracks": {
            t["name"]: {"kind": t["type"].lower(), **({"drums": t["drums"]} if "drums" in t else {})}
            for t in view["tracks"]
            if t["name"] not in ambiguous
        },
    }
    if view["level"] >= GRID_LEVEL:
        out["bars"] = bar_intents(view["bars"], ambiguous)
    if view["level"] >= NOTES_LEVEL:
        out["notes"] = note_intents(view["notes"], ambiguous)
        if "truncated" in view:  # the view stops at a bar line, so every bar listed is whole; later ones are absent
            out["truncated"] = view["truncated"]
    if view["level"] >= MIX_LEVEL:
        out["mix"] = mix_intents(view, ambiguous)
    return out


def bar_intents(ranges: list[dict[str, Any]], ambiguous: set[str] | frozenset[str] = frozenset()) -> dict[str, Any]:
    out: dict[str, dict[str, Any]] = {}
    for item in ranges:
        if not any(
            "unknown" in layer or (not layer.get("mute") and layer["track"] in ambiguous) for layer in item["layers"]
        ):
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


def level_intent(control: dict[str, Any]) -> dict[str, float] | float | None:
    if control.get("db") is not None:
        return {"db": float(control["db"])}
    if control.get("value") is not None:
        return float(control["value"])
    return None


def _send_match_count(sends: list[dict[str, Any]], key: str) -> int:
    return sum(s.get("name") == key or (s.get("effectTrack") or {}).get("name") == key for s in sends)


def sends_intent(sends: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for send in sends:
        name = send.get("name")
        if not isinstance(name, str) or not name or _send_match_count(sends, name) != 1:
            continue
        item: dict[str, Any] = {"name": name}
        if (level := level_intent(send)) is not None:
            item["level"] = level
        if send.get("enabled") is not None:
            item["enabled"] = bool(send["enabled"])
        if send.get("preFader") is not None:
            item["preFader"] = bool(send["preFader"])
        if len(item) > 1:
            out.append(item)
    return out


def sidechains_intent(chain: list[dict[str, Any]], ambiguous: set[str]) -> list[dict[str, Any]]:
    seen_pairs: set[tuple[str, str]] = set()
    out: list[dict[str, Any]] = []
    for device in chain:
        if isinstance(device["sidechains"], dict):
            continue
        dev_name = str(device["name"])
        for component in device["sidechains"]:
            feeder = ((component.get("source") or {}).get("track") or {}).get("name")
            if isinstance(feeder, str) and feeder not in ambiguous and (dev_name, feeder) not in seen_pairs:
                seen_pairs.add((dev_name, feeder))
                out.append({"device": dev_name, "from": feeder})
    return out


def send_ref(owner: dict[str, Any], sends: list[dict[str, Any]]) -> str | int:
    name = owner.get("name")
    if isinstance(name, str) and _send_match_count(sends, name) == 1:
        return name
    return int(owner["index"])


def _device_parameter_intent(
    lane: dict[str, Any],
    target: dict[str, Any],
    owner: dict[str, Any],
    by_index: dict[int, dict[str, Any]],
    chain: list[dict[str, Any]] | None,
) -> dict[str, Any] | None:
    owner_index = owner.get("index")
    if chain is None or not isinstance(owner_index, int):
        return None
    device = by_index.get(owner_index)
    if device is None:
        return None
    if lane.get("name"):
        return {"device": device_ref(device, chain), "name": lane["name"]}
    if target.get("id"):
        return {"device": device_ref(device, chain), "id": target["id"]}
    return None


def parameter_intent(
    lane: dict[str, Any],
    by_index: dict[int, dict[str, Any]],
    chain: list[dict[str, Any]] | None,
    sends: list[dict[str, Any]],
) -> dict[str, Any] | None:
    target = lane["target"] or {}
    owner = target.get("owner") or {}
    kind = owner.get("kind")
    if kind == "device" and "chain" not in owner:
        return _device_parameter_intent(lane, target, owner, by_index, chain)
    if kind == "track" and target.get("id"):
        return {"id": target["id"]}
    if kind == "send" and target.get("id") and "index" in owner:
        return {"send": send_ref(owner, sends), "id": target["id"]}
    return None


def automation_intents(
    lanes: list[dict[str, Any]],
    chain: list[dict[str, Any]] | None,
    sends: list[dict[str, Any]],
    marked: dict[tuple[str, float], dict[str, Any]],
) -> list[dict[str, Any]]:
    by_index = {d["index"]: d for d in chain} if chain is not None else {}
    out = []
    for lane in lanes:
        if "unknown" in lane:
            continue
        param = parameter_intent(lane, by_index, chain, sends)
        if param is None:
            continue
        for row in lane["sections"]:
            section = marked.get((row["section"], row["startBar"]))
            bars = bar_range(section) if section is not None else None
            if bars is not None:
                out.append(
                    {
                        "parameter": param,
                        "bars": bars,
                        "direction": row["direction"],
                        "range": [row["min"], row["max"]],
                    }
                )
    return out


def mix_intents(view: dict[str, Any], ambiguous: set[str]) -> dict[str, Any]:
    marked = {(s["name"], s["startBar"]): s for s in view["sections"] if s["marker"] is not None}
    out: dict[str, Any] = {}
    for record in view["mix"]:
        chain, name = record["devices"], record["track"]
        if name in ambiguous:
            continue
        entry: dict[str, Any] = {}
        if isinstance(record.get("volume"), dict) and (vol := level_intent(record["volume"])) is not None:
            entry["volume"] = vol
        if isinstance(record.get("pan"), dict) and record["pan"].get("position") is not None:
            entry["pan"] = record["pan"]["position"]
        sends_list = record.get("sends") if isinstance(record.get("sends"), list) else []
        if sends := sends_intent(sends_list):
            entry["sends"] = sends
        readable_chain = None if isinstance(chain, dict) else chain
        if readable_chain is not None:
            if readable_chain:
                entry["devices"] = [{"name": d["name"]} for d in readable_chain]
            sidechains = sidechains_intent(readable_chain, ambiguous)
            if len(sidechains) == 1:
                entry["sidechain"] = sidechains[0]
            elif len(sidechains) > 1:
                entry["sidechains"] = sidechains
        if not isinstance(record["automation"], dict) and (
            lanes := automation_intents(record["automation"], readable_chain, sends_list, marked)
        ):
            entry["automation"] = lanes
        if entry:
            out[name] = entry
    return out


def render(view: dict[str, Any]) -> str:
    return json.dumps(export(view), indent=2, ensure_ascii=False) + "\n"

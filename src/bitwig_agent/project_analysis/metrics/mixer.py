"""Mixer state: every track's fader, pan, mute, solo and sends with their refs, the gain path through its groups, and
the stereo placement of the tracks that sound in each section."""

from __future__ import annotations

import re
from collections.abc import Mapping
from statistics import fmean
from typing import Any

from bitwig_agent.analysis.metrics import Metric, Whole
from bitwig_agent.project_analysis.metrics.base import unpack
from bitwig_agent.project_analysis.model import Channel, Control, Song

DB = re.compile(r"^\s*([+-]?\d+(?:\.\d+)?)\s*dB\s*$")
SILENT = re.compile(r"^\s*-\s*(inf|∞)", re.IGNORECASE)
UNITY_DB = 0.05  # a fader that shows 0.0 dB
CENTRE = 0.005  # a pan position within this of 0 counts as centre (the host shows 0.00 %)
NO_MIXER = "the input has no mixer (a MIDI file)"


def db(display: str | None) -> float | None:
    """The dB a level shows ('-9.0 dB' -> -9.0); None for '-inf' (silent) or text that is not dB."""
    found = DB.match(display or "")
    return float(found.group(1)) if found else None


def silent(display: str | None) -> bool:
    return bool(SILENT.match(display or ""))


def position(pan: Control) -> float | None:
    """Pan as -1 (left) .. 0 (centre) .. 1 (right) from the normalized value (0.5 is centre)."""
    return None if pan.value is None else round((pan.value - 0.5) * 2, 3)


def level(control: Control) -> dict[str, Any]:
    return {"ref": control.ref, "value": control.value, "display": control.display, "db": db(control.display)}


def path_db(channel: Channel, by_id: dict[str, Channel]) -> float | None:
    """The track's fader plus every enclosing group's, in dB; None when any of them is silent or unreadable."""
    total, current = 0.0, channel
    seen: set[str] = set()
    while True:
        track_id = current.ref["id"]
        if track_id in seen:
            return None
        seen.add(track_id)
        value = db(current.volume.display)
        if value is None:
            return None
        total += value
        parent = current.parent and by_id.get(current.parent["id"])
        if not parent:
            return round(total, 2)
        current = parent


def strip(channel: Channel, by_id: dict[str, Channel]) -> dict[str, Any]:
    return {
        "track": channel.ref,
        "type": channel.type,
        "parent": channel.parent,
        "volume": level(channel.volume),
        "pathDb": path_db(channel, by_id),
        "pan": {
            "ref": channel.pan.ref,
            "value": channel.pan.value,
            "display": channel.pan.display,
            "position": position(channel.pan),
        },
        "mute": channel.mute,
        "solo": channel.solo,
        "sends": [
            {
                **level(send.control),
                "name": send.name,
                "enabled": send.enabled,
                "preFader": send.pre_fader,
                "effectTrack": send.effect_track,
            }
            for send in channel.sends
        ],
    }


def placement(song: Song, by_id: dict[str, Channel], start: float, end: float) -> dict[str, Any]:
    """Where the tracks that sound in [start, end) sit in the stereo field."""
    pans: list[dict[str, Any]] = [
        {"track": by_id[t.id].ref, "position": position(by_id[t.id].pan)}
        for t in song.tracks
        if t.sounding(start, end) and t.id in by_id
    ]
    known: list[float] = [row["position"] for row in pans if row["position"] is not None]
    return {
        "pan": pans,
        "left": sum(1 for p in known if p < -CENTRE),
        "centre": sum(1 for p in known if abs(p) <= CENTRE),
        "right": sum(1 for p in known if p > CENTRE),
        "meanAbsPan": round(fmean(abs(p) for p in known), 3) if known else None,
    }


def compute(whole: Whole, params: Mapping[str, Any]) -> dict[str, Any]:
    song, parts = unpack(whole)
    if song.channels is None:
        return {"channels": None, "reason": NO_MIXER}
    by_id = {c.ref["id"]: c for c in song.channels}
    faders = [(c.ref, db(c.volume.display)) for c in song.channels if c.type != "Master"]
    known = [value for _, value in faders if value is not None]
    sends: dict[str, dict[str, Any]] = {}
    for channel in song.channels:
        for send in channel.sends:
            if send.enabled and not silent(send.control.display):
                if send.effect_track is None:
                    continue
                row = sends.setdefault(send.effect_track["id"], {"effectTrack": send.effect_track, "from": []})
                row["from"].append(
                    {
                        "track": channel.ref,
                        "send": send.control.ref,
                        "db": db(send.control.display),
                        "preFader": send.pre_fader,
                    }
                )
    return {
        "channels": [strip(c, by_id) for c in song.channels],
        "faderDb": {"min": min(known), "max": max(known), "spread": round(max(known) - min(known), 2)}
        if known
        else None,
        "atUnity": [ref for ref, value in faders if value is not None and abs(value) < UNITY_DB],
        "silentFaders": [c.ref for c in song.channels if c.type != "Master" and silent(c.volume.display)],
        "muted": [c.ref for c in song.channels if c.mute],
        "soloed": [c.ref for c in song.channels if c.solo],
        "sends": list(sends.values()),
        "sections": [{**section.fields(), **placement(song, by_id, start, end)} for section, start, end in parts],
    }


METRIC = Metric(
    "project.mixer",
    ("project", "mixer"),
    "tracks.get of every track in the window: fader, pan, mute, solo and sends with their refs. dB is read from the "
    "host's own display text, never converted; pathDb adds the faders of every enclosing group; pan position is "
    "(value - 0.5) * 2. faderDb, atUnity and silentFaders cover every track but the master; sends lists the enabled, "
    "non-silent sends per effect track (by its ref). Per section: the pan positions of the tracks that sound in it "
    "(project.density's rule) and how many sit left, centre (within 0.005 of 0) and right.",
    compute,
    scope="whole",
    units={"db": "dB (as displayed)", "pathDb": "dB", "position": "-1 left .. 1 right"},
)

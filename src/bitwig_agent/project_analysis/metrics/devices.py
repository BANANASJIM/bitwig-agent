"""Devices and routing: every track's root devices with their modulator mappings and sidechain sources, and the
group and bus structure (who each track feeds), all with the refs an agent acts on."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from typing import Any

from bitwig_agent.analysis.metrics import Metric, Whole
from bitwig_agent.project_analysis.model import Device, TrackChain

NO_DEVICES = "the input has no devices (a MIDI file)"
UNSET = ("none", None)


def mappings(modulator: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {"target": m.get("target"), "depth": m.get("depth"), "enabled": m.get("enabled")}
        for output in modulator.get("outputs") or []
        for m in output.get("mappings") or []
    ]


def device_row(device: Device) -> dict[str, Any]:
    row: dict[str, Any] = {
        "device": device.ref,
        "name": device.name,
        "type": device.type,
        "modulators": None
        if device.modulators is None
        else [
            {"modulator": m.get("ref"), "name": m.get("name"), "typeId": m.get("typeId"), "mappings": mappings(m)}
            for m in device.modulators
        ],
        "sidechains": None
        if device.sidechains is None
        else [
            {
                "sidechain": c.get("ref"),
                "label": c.get("label"),
                "kind": c.get("kind"),
                "source": c.get("source"),
                "sourceName": c.get("sourceName"),
            }
            for c in device.sidechains
        ],
    }
    if device.unread:
        row["unread"] = list(device.unread)
    return row


def is_set(component: dict[str, Any]) -> bool:
    return (component.get("source") or {}).get("kind") not in UNSET


def track_row(chain: TrackChain) -> dict[str, Any]:
    row: dict[str, Any] = {
        "track": chain.ref,
        "type": chain.type,
        "parent": chain.parent,
        "output": chain.output,
        "devices": [device_row(d) for d in chain.devices],
    }
    if chain.unread:
        row["unread"] = list(chain.unread)
    return row


def compute(whole: Whole, params: Mapping[str, Any]) -> dict[str, Any]:
    song = whole.data
    if song.chains is None:
        return {"tracks": None, "reason": NO_DEVICES}
    groups: dict[str, dict[str, Any]] = {}
    feeds: dict[str, dict[str, Any]] = {}
    for chain in song.chains:
        if chain.parent:
            groups.setdefault(chain.parent["id"], {"group": chain.parent, "children": []})["children"].append(chain.ref)
        if chain.output is not None:
            entry = chain.output.get("entry") or {}
            key = (entry.get("track") or {}).get("id") or chain.output.get("name")
            row = feeds.setdefault(key, {"output": entry, "name": chain.output.get("name"), "tracks": []})
            row["tracks"].append(chain.ref)
    devices = [d for c in song.chains for d in c.devices]
    sidechains = [
        {
            "track": c.ref,
            "device": d.ref,
            "sidechain": comp.get("ref"),
            "label": comp.get("label"),
            "source": comp.get("source"),
            "sourceName": comp.get("sourceName"),
        }
        for c in song.chains
        for d in c.devices
        for comp in d.sidechains or ()
        if is_set(comp)
    ]
    modulated = [
        {
            "track": c.ref,
            "device": d.ref,
            "modulator": m.get("ref"),
            "name": m.get("name"),
            "mappings": len(mappings(m)),
        }
        for c in song.chains
        for d in c.devices
        for m in d.modulators or ()
        if mappings(m)
    ]
    return {
        "tracks": [track_row(c) for c in song.chains],
        "groups": list(groups.values()),
        "feeds": list(feeds.values()),
        "deviceNames": dict(Counter(d.name for d in devices).most_common()),
        "sidechainSources": sidechains,
        "modulation": modulated,
        "unread": sum(len(c.unread) + sum(len(d.unread) for d in c.devices) for c in song.chains),
    }


METRIC = Metric(
    "project.devices",
    ("project", "devices"),
    "Per track in the window: tracks.routing.get output (the track it feeds), devices.list root devices, and per "
    "device modulators.list (each modulator's mappings: target ref, depth, enabled) and devices.sidechain.get "
    "(components with their source). groups lists each group's children (tracks.list parent), feeds the tracks per "
    "output (both by ref), sidechainSources every component with a source set, modulation every modulator with a mapping. A read "
    "that fails leaves its element null and is listed under unread; devices inside chains are not read.",
    compute,
    scope="whole",
)

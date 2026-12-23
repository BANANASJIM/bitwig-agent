"""song.view level 3: the mix as records per track (a pure function of the acquired song and the state metrics).

Each channel carries what the state metrics read, with its refs: fader, pan and sends (`project.mixer`), the root
device chain with bypass and sidechain sources (`devices.list`, `devices.get`, `devices.sidechain.get`) and the shape of
every automation lane per section (`project.automation`: direction, start, end, range, travel and the ramp into the
section's end). Nothing is measured here. An element that could not be read is `{unknown: reason}` and listed under
`source.unknown`, never empty, zero or false: a lane whose points are fewer than its count (cut at the read's cap) or
that maps to no parameter ref has no shape, only the reason.
"""

from __future__ import annotations

from collections import Counter
from typing import Any

from bitwig_agent.client import HostClient
from bitwig_agent.core.serialize import canonical_key
from bitwig_agent.errors import BridgeError
from bitwig_agent.project_analysis.model import Device, Lane, Song, TrackChain
from bitwig_agent.protocol import TOOLS

DIRECTIONS = {"up": "rise", "down": "fall", "flat": "flat"}
"""The metric's words for how a lane moves, as the intent writes them."""


async def read_enabled(client: HostClient, song: Song, timeout_ms: int, reads: Counter[str]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for chain in song.chains or ():
        for device in chain.devices:
            if device.enabled is not None:
                out[canonical_key(device.ref)] = device.enabled
                continue
            reads["devices.get"] += 1
            try:
                out[canonical_key(device.ref)] = (
                    await client.call("devices.get", {"target": device.ref}, TOOLS["devices.get"].bound(timeout_ms))
                )["enabled"]
            except BridgeError as exc:
                out[canonical_key(device.ref)] = {"unknown": exc.error["reason"]}
    return out


def gap(element: str, track: str, method: str, reason: str, **detail: Any) -> dict[str, Any]:
    return {"element": element, "track": track, "method": method, "reason": reason, **detail}


def unread_reason(unread: tuple[dict[str, Any], ...], method: str) -> str | None:
    return next((str(u["reason"]) for u in unread if u["method"] == method), None)


def source_name(component: dict[str, Any]) -> Any:
    """What feeds a sidechain component: its source track's name, else the chooser's own name."""
    return ((component.get("source") or {}).get("track") or {}).get("name") or component.get("sourceName")


def sidechain_row(component: dict[str, Any]) -> dict[str, Any]:
    keys = ("ref", "label", "kind", "kinds", "writable", "source", "sourceName")
    return {k: component[k] for k in keys if k in component}


def device_record(device: Device, enabled: Any, track: str, gaps: list[dict[str, Any]]) -> dict[str, Any]:
    state = enabled[canonical_key(device.ref)]
    if isinstance(state, dict):
        gaps.append(gap("deviceBypass", track, "devices.get", state["unknown"], device=device.name))
    reason = unread_reason(device.unread, "devices.sidechain.get")
    if reason:
        gaps.append(gap("sidechain", track, "devices.sidechain.get", reason, device=device.name))
    return {
        "name": device.name,
        "ref": device.ref,
        "type": device.type,
        "index": device.ref["index"],
        "bypass": state if isinstance(state, dict) else not state,
        "sidechains": {"unknown": reason} if reason else [sidechain_row(c) for c in device.sidechains or ()],
    }


def devices_record(
    chain: TrackChain, enabled: Any, gaps: list[dict[str, Any]]
) -> list[dict[str, Any]] | dict[str, Any]:
    name = chain.ref["name"]
    reason = unread_reason(chain.unread, "devices.list")
    if reason:
        gaps.append(gap("devices", name, "devices.list", reason))
        return {"unknown": reason}
    return [device_record(d, enabled, name, gaps) for d in chain.devices]


def lane_record(lane: Lane, rows: list[dict[str, Any]], track: str, gaps: list[dict[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {
        "target": lane.target,
        "name": lane.name,
        "count": lane.count,
        "pointsHash": lane.points_hash,
        "automationClips": lane.automation_clips,
    }
    why = lane.reason or (
        "no_parameter_ref"
        if lane.target is None
        else "truncated"
        if lane.points is not None and lane.count is not None and len(lane.points) != lane.count
        else None
    )
    if why:
        gaps.append(gap("automation", track, "automation.points.get", why, lane=lane.name))
        return out | {"unknown": why}
    return out | {"sections": rows}


def shape_rows(song: Song, parts: list[dict[str, Any]], lane: Lane) -> list[dict[str, Any]]:
    """The automation metric's rows of one lane, one per section, as the intent words them."""
    return [
        {
            "section": part["name"],
            "startBar": round(song.bar_of(part["startBeat"]), 3),
            "bars": round(song.bar_of(part["endBeat"]) - song.bar_of(part["startBeat"]), 3),
            "direction": DIRECTIONS[row["direction"]],
            **{k: row[k] for k in ("start", "end", "min", "max", "travel", "rampIntoEnd")},
        }
        for part in parts
        for row in part["lanes"]
        if row["track"] == lane.track and row["target"] == lane.target
    ]


def automation_record(
    song: Song, metric: dict[str, Any], track: dict[str, Any], gaps: list[dict[str, Any]]
) -> list[dict[str, Any]] | dict[str, Any]:
    listed = next(t for t in metric["tracks"] if t["track"]["id"] == track["id"])
    if listed["lanes"] is None:
        gaps.append(gap("automation", track["name"], "automation.lanes.list", listed["reason"]))
        return {"unknown": listed["reason"]}
    return [
        lane_record(lane, shape_rows(song, metric["sections"], lane), track["name"], gaps)
        for lane in song.lanes or ()
        if lane.track["id"] == track["id"]
    ]


def records(
    song: Song, metrics: dict[str, Any], enabled: dict[str, Any], wanted: set[str]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """(the mix of each wanted channel, the reads that failed): fader, pan, sends, devices and automation per track."""
    gaps: list[dict[str, Any]] = []
    chains = {c.ref["id"]: c for c in song.chains or ()}
    strips = {s["track"]["id"]: s for s in metrics["mixer"]["channels"]}
    out = []
    for channel in song.channels or ():
        if channel.ref["name"] not in wanted:
            continue
        strip = strips[channel.ref["id"]]
        out.append(
            {
                "track": channel.ref["name"],
                "ref": channel.ref,
                "type": channel.type,
                "mute": strip["mute"],
                "solo": strip["solo"],
                "volume": strip["volume"],
                "pan": strip["pan"],
                "sends": strip["sends"],
                "devices": devices_record(chains[channel.ref["id"]], enabled, gaps),
                "automation": automation_record(song, metrics["automation"], channel.ref, gaps),
            }
        )
    return out, gaps

"""The host calls of an audition: each item's track, device and clip, and the deletion of what the run inserted."""

from __future__ import annotations

import dataclasses
from pathlib import PurePath
from typing import Any

from bitwig_agent.analysis_tree.execute import Host
from bitwig_agent.errors import BridgeError, not_applied
from bitwig_agent.presets_audition import plan
from bitwig_agent.presets_audition.manifest import Manifest
from bitwig_agent.protocol.base import SUCCEEDED, Outcome

NOT_INSTRUMENT = "not_instrument"
SENDS_NOT_SUPPORTED = "sends_not_supported"
CONFIRMED, MISMATCH, UNKNOWN = "confirmed", "mismatch", "unknown"
PLAYABLE = ("instrument", "hybrid")
OTHER_TRACK = ("pre_fader", "post_fader", "track_notes")
STATIC, KEEP = "static", "keep"


class Unfinished(Exception):
    """A write that ended unknown: the host may have changed, so the run stops writing."""

    def __init__(self, method: str, result: dict[str, Any]):
        self.method = method
        self.result = result
        super().__init__(result.get("message", "write did not finish"))


class Rejected(Exception):
    """A call Bitwig refused, or a write the run would not make: it ends the item, the run goes on."""

    def __init__(self, step: str, reason: str, message: str):
        self.step, self.reason, self.message = step, reason, message
        super().__init__(message)


@dataclasses.dataclass(frozen=True)
class Setup:
    """What every item of a run is built from: the timeline, where preset tracks go, whether a copy keeps its
    automation, and the project's tracks as tracks.list read them."""

    line: plan.Timeline
    position: Any
    automation: str
    tracks: dict[str, dict[str, Any]]


def track_ids(value: Any) -> set[str]:
    """The ids of every track ref inside a request."""
    if isinstance(value, dict):
        own = {value["id"].lower()} if value.get("kind") == "track" else set()
        return own.union(*(track_ids(v) for v in value.values()))
    if isinstance(value, list):
        return set().union(*(track_ids(v) for v in value))
    return set()


async def read(host: Host, method: str, params: dict[str, Any]) -> dict[str, Any]:
    try:
        result: dict[str, Any] = await host.call(method, params, host.remaining_ms())
    except BridgeError as exc:
        raise Rejected(method, exc.error["reason"], exc.error["message"]) from exc
    return result


async def write(
    host: Host, manifest: Manifest, row: dict[str, Any], method: str, params: dict[str, Any]
) -> dict[str, Any]:
    """One host write of an item, recorded as pending before it is dispatched and cleared once the host answered:
    a pending step in a stored run is a write whose outcome was never seen. A track item's writes may name its copy
    only, never the track it was copied from."""
    if "source" in row and (foreign := track_ids(params) - {row["track"]["id"].lower()}):
        raise Rejected(method, "side_effect", f"The write names track {sorted(foreign)}, not this item's copy.")
    row["pending"] = method
    manifest.save()
    try:
        result: dict[str, Any] = await host.call(method, params, host.remaining_ms())
    except BridgeError as exc:
        row.pop("pending")
        manifest.save()
        raise Rejected(method, exc.error["reason"], exc.error["message"]) from exc
    row.pop("pending")
    manifest.save()
    outcome = result.get("outcome")
    if outcome == Outcome.NOT_APPLIED:
        raise Rejected(method, result["reason"], result["message"])
    if outcome not in SUCCEEDED:
        raise Unfinished(method, result)
    return result


def identity(requested: dict[str, Any], preset: str | None) -> str:
    """The preset the device reports against the file the row asked for; the device's own name proves nothing."""
    insert = requested["insert"]
    if preset is None or insert["kind"] != "file":
        return UNKNOWN
    return CONFIRMED if preset == PurePath(insert["path"]).stem else MISMATCH


async def pads_of(host: Host, device: dict[str, Any]) -> list[int]:
    try:
        listed = await host.call("chains.list", {"target": device["ref"]}, host.remaining_ms())
    except BridgeError:
        return []
    return sorted({c["pad"] for c in listed.get("chains", ()) if "pad" in c})


def shown(device: dict[str, Any] | None) -> dict[str, Any] | None:
    return None if device is None else {"ref": device["ref"], "name": device["name"], "type": device["type"]}


async def open_preset(host: Host, manifest: Manifest, row: dict[str, Any], setup: Setup) -> dict[str, Any] | None:
    """A temporary track holding the preset; its instrument, or None when the device is not one."""
    track = (
        await write(
            host,
            manifest,
            row,
            "tracks.insert",
            {"type": "instrument", "name": f"{plan.TRACK_NAME} {row['index'] + 1}", "position": setup.position},
        )
    )["ref"]
    row["track"] = track
    manifest.save()
    params = {"to": track, "insert": row["requested"]["insert"]}
    inserted = (await write(host, manifest, row, "devices.insert", params))["ref"]
    listed = await read(host, "devices.list", {"target": track, "presetNames": True})
    device: dict[str, Any] | None = next(
        (d for d in listed["devices"] if d["ref"].get("index") == inserted.get("index")), None
    )
    row["device"] = shown(device)
    if device is None or device["type"] != plan.INSTRUMENT:
        raise Rejected("devices.list", NOT_INSTRUMENT, "The device is not an instrument; nothing was rendered.")
    row["presetName"] = device.get("presetName")
    row["identity"] = identity(row["requested"], row["presetName"])
    if row["identity"] == MISMATCH:
        row["notes"] = [f"The device reports preset {row['presetName']!r}, not the requested file."]
    return device


def active_sends(sends: list[dict[str, Any]]) -> list[str]:
    """The sends that feed an effect track: enabled and not at minus infinity."""
    return [
        f"{s['name']} ({s['display']})" for s in sends if s.get("enabled") and "-inf" not in str(s["display"]).lower()
    ]


async def refuse_sends(host: Host, source: dict[str, Any], info: dict[str, Any]) -> None:
    """A copy keeps its sends, and their return audio is not in a stem of the copy: such a track is not auditioned."""
    sends = info.get("sends")
    if sends is None:
        sends = (await read(host, "tracks.get", {"target": source})).get("sends") or []
    if active := active_sends(sends):
        raise Rejected(
            "tracks.duplicate",
            SENDS_NOT_SUPPORTED,
            f"The track sends to effect tracks ({', '.join(active)}); the audio they return is not auditioned yet, "
            "so nothing was written.",
        )


def state_notes(info: dict[str, Any], setup: Setup) -> list[str]:
    out = []
    if info.get("mute"):
        out.append("The track is muted: its copy may render silent.")
    soloed = [t["name"] for t in setup.tracks.values() if t.get("solo") and t["ref"]["id"] != info["ref"]["id"]]
    if info.get("solo") or soloed:
        out.append("A track is soloed: the soloed tracks may be the only ones that render.")
    return out


async def routing_notes(host: Host, copy: dict[str, Any], devices: list[dict[str, Any]]) -> list[str]:
    """What feeds the copy from another track: its input, and the sidechains of its root devices."""
    out = []
    source = (await read(host, "tracks.routing.get", {"target": copy})).get("input") or {}
    if (source.get("entry") or {}).get("kind") in OTHER_TRACK:
        out.append(f"The copy takes its input from {source.get('name') or 'another track'}, which plays in the render.")
    for device in devices:
        listed = await read(host, "devices.sidechain.get", {"target": device["ref"]})
        out.extend(
            f"{device['name']} listens to {part.get('sourceName') or 'another track'} ({part['label']}), "
            "which plays in the render."
            for part in listed.get("components", ())
            if (part.get("source") or {}).get("kind") in OTHER_TRACK
        )
    return out


async def clear_clips(host: Host, manifest: Manifest, row: dict[str, Any], copy: dict[str, Any]) -> None:
    """The copy's arranger clips, each deleted by its own ref (with its automation clips). Launcher clips never
    render and go with the copy."""
    listed = await read(host, "arranger.list", {"target": copy})
    for clip in listed.get("clips", ()):
        await write(host, manifest, row, "clips.delete", {"target": clip["ref"]})


def automation_left(lanes: list[dict[str, Any]]) -> list[str]:
    """The names of the lanes that still move: those that cannot be addressed, or hold points or clips."""
    return [
        lane.get("name") or "an unnamed lane"
        for lane in lanes
        if lane.get("target") is None or lane["count"] > 1 or lane["automationClips"]
    ]


async def clear_automation(host: Host, manifest: Manifest, row: dict[str, Any], copy: dict[str, Any]) -> list[str]:
    """Every lane of the copy that holds more than its base point emptied, so the copy plays at the values it has; the
    lanes that still move afterwards, by name."""
    lanes = (await read(host, "automation.lanes.list", {"target": copy}))["lanes"]
    moving = [lane for lane in lanes if lane.get("target") is not None and automation_left([lane])]
    for lane in moving:
        try:
            await write(
                host,
                manifest,
                row,
                "automation.points.set",
                {"target": lane["target"], "range": "all", "points": []},
            )
        except Rejected:
            continue
    if not moving:
        return automation_left(lanes)
    return automation_left((await read(host, "automation.lanes.list", {"target": copy}))["lanes"])


async def open_track(host: Host, manifest: Manifest, row: dict[str, Any], setup: Setup) -> dict[str, Any] | None:
    """The copy of a track, stripped to its sound source: its clips deleted and its automation cleared. Its first
    instrument, or None when it has none."""
    source = row["requested"]["track"]
    info = setup.tracks.get(source["id"].lower())
    if info is None:
        raise Rejected("tracks.duplicate", "target_not_found", "The track is not in the project.")
    if info.get("isGroup") or str(info.get("type")).lower() not in PLAYABLE:
        raise Rejected(
            "tracks.duplicate",
            NOT_INSTRUMENT,
            "Only an instrument or hybrid track can play the test notes; nothing was written.",
        )
    await refuse_sends(host, source, info)
    copy = (await write(host, manifest, row, "tracks.duplicate", {"target": source}))["ref"]
    row["track"], row["source"] = copy, source
    manifest.save()
    listed = (await read(host, "devices.list", {"target": copy, "presetNames": True}))["devices"]
    instrument: dict[str, Any] | None = next((d for d in listed if d["type"] == plan.INSTRUMENT), None)
    row["device"] = shown(instrument)
    if instrument is not None:
        row["presetName"] = instrument.get("presetName")
    notes = state_notes(info, setup)
    if effects := [d["name"] for d in listed if d["type"] == plan.NOTE_EFFECT]:
        notes.append(f"Note effects before the instrument ({', '.join(effects)}) change what the sweep plays.")
    notes += await routing_notes(host, copy, listed)
    await clear_clips(host, manifest, row, copy)
    row["automation"] = {"mode": setup.automation}
    if setup.automation == STATIC:
        kept = await clear_automation(host, manifest, row, copy)
        row["automation"]["kept"] = kept
        if kept:
            notes.append(f"Automation lanes that could not be cleared and still move: {', '.join(kept)}.")
    row["notes"] = notes
    return instrument


async def build_item(host: Host, manifest: Manifest, index: int, setup: Setup) -> None:
    """The track, the device and the notes of one item; what Bitwig refuses ends the row, an unfinished write stops
    the run. Every ref is saved the moment it is known."""
    row = manifest.rows[index]
    try:
        device = await (open_track if "track" in row["requested"] else open_preset)(host, manifest, row, setup)
        pads = await pads_of(host, device) if device is not None and device["name"] == plan.DRUM_MACHINE else []
        item = plan.item_plan(setup.line, pads)
        row["plan"] = dataclasses.asdict(item)
        await write(host, manifest, row, "clips.insert", plan.clip_request(row["track"], item))
        row.update(ready=True)
        row.pop("reason")
    except Rejected as stop:
        row.update(not_applied(stop.reason, stop.message, step=stop.step))
    manifest.save()


def cleanup_state(manifest: Manifest) -> dict[str, list[dict[str, Any]]]:
    state: dict[str, list[dict[str, Any]]] = manifest.data.setdefault(
        "cleanup", {"deleted": [], "unknown": [], "leftovers": []}
    )
    return state


def settle_pending(manifest: Manifest) -> bool:
    """A stored run's writes whose outcome was never seen (the client died between dispatch and answer): each is
    unknown, listed as a leftover to inspect, and never done again. True when there was one."""
    state = cleanup_state(manifest)
    found = False
    for row in manifest.rows:
        if "pending" in row:
            found = True
            state["leftovers"].append(
                {"item": row["index"], "step": row.pop("pending"), "reason": "not_observed", "next": "tracks.list"}
            )
            row.update(
                outcome="unknown", reason="not_observed", message="The write was dispatched; its result was never seen."
            )
            row.pop("ready", None)
    for track in manifest.data.pop("deleting", []):
        found = True
        state["unknown"].append({"track": track, "next": "tracks.list"})
    manifest.save()
    return found


async def delete_tracks(host: Host, manifest: Manifest) -> dict[str, list[dict[str, Any]]]:
    """Delete, one call each, the tracks this run inserted or copied. An unknown delete is never retried; a refused one
    stays."""
    state = cleanup_state(manifest)
    settled = {r["id"] for r in state["deleted"]} | {
        e["track"]["id"] for e in (*state["unknown"], *state["leftovers"]) if "track" in e
    }
    for row in reversed(manifest.rows):
        track = row.get("track")
        if track is None or track["id"] in settled:
            continue
        manifest.data["deleting"] = [track]
        manifest.save()
        try:
            result = await host.call("tracks.delete", {"target": track}, host.remaining_ms())
        except BridgeError as exc:
            state["leftovers"].append({"track": track, "reason": exc.error["reason"], "next": "tracks.list"})
        else:
            if result.get("outcome") in SUCCEEDED:
                state["deleted"].append(track)
            else:
                state["unknown"].append({"track": track, "next": "tracks.list"})
        manifest.data.pop("deleting")
        manifest.save()
    return state

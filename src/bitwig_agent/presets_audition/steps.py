"""The host calls of an audition: each item's track, device and clip, and the deletion of what the run inserted."""

from __future__ import annotations

import dataclasses
from collections.abc import Callable
from pathlib import PurePath
from typing import Any

from bitwig_agent.analysis_tree.execute import Host
from bitwig_agent.errors import BridgeError, not_applied
from bitwig_agent.presets_audition import plan
from bitwig_agent.presets_audition.manifest import Manifest
from bitwig_agent.project_analysis.metrics.mixer import silent
from bitwig_agent.protocol.base import SUCCEEDED, Outcome

NOT_INSTRUMENT = "not_instrument"
SENDS_NOT_SUPPORTED = "sends_not_supported"
CONFIRMED, MISMATCH, UNKNOWN = "confirmed", "mismatch", "unknown"
PLAYABLE = ("instrument",)
OTHER_TRACK = ("pre_fader", "post_fader", "track_notes")
STATIC = "static"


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


def reason_of(result: dict[str, Any]) -> str:
    return str(result.get("reason") or "not_observed")


def message_of(result: dict[str, Any]) -> str:
    """What the host said about a result, which it may leave out: its message, else its detail."""
    return str(result.get("message") or result.get("detail") or "The host gave no message.")


async def read(host: Host, method: str, params: dict[str, Any]) -> dict[str, Any]:
    try:
        result: dict[str, Any] = await host.call(method, params, host.remaining_ms())
    except BridgeError as exc:
        raise Rejected(method, exc.error["reason"], exc.error["message"]) from exc
    return result


async def write(  # noqa: PLR0913, PLR0917 - the host, the run, the row, the call and what an answer records are one write
    host: Host,
    manifest: Manifest,
    row: dict[str, Any],
    method: str,
    params: dict[str, Any],
    record: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """One host write of an item, recorded as pending before it is dispatched and cleared once the host answered:
    a pending step in a stored run is a write whose outcome was never seen. What an applied answer gives (the ref of
    a new track) is recorded by `record` in the same save that clears pending, so a stored run holds either the
    pending step or the ref. A track item's writes may name its copy only, never the track it was copied from."""
    if "source" in row and (foreign := track_ids(params) - {row["track"]["id"].lower()}):
        raise Rejected(method, "side_effect", f"The write names track {sorted(foreign)}, not this item's copy.")
    row["pending"] = method
    manifest.save()
    try:
        result: dict[str, Any] = await host.call(method, params, host.remaining_ms())
    except BridgeError as exc:
        row.pop("pending")
        row.update(not_applied(exc.error["reason"], exc.error["message"], step=method))
        manifest.save()
        raise Rejected(method, exc.error["reason"], exc.error["message"]) from exc
    ended = answered(manifest, row, method, result, record)
    row.pop("pending")
    manifest.save()
    if ended is not None:
        raise ended
    return result


def answered(
    manifest: Manifest,
    row: dict[str, Any],
    method: str,
    result: dict[str, Any],
    record: Callable[[dict[str, Any]], None] | None,
) -> Rejected | Unfinished | None:
    """What a write's answer changes in the row, recorded before pending is cleared: what an applied one gives, how a
    refused or an unobserved one ended the item, and the leftover an unobserved one may have made."""
    outcome = result.get("outcome")
    if outcome in SUCCEEDED:
        if record is not None:
            record(result)
        return None
    if outcome == Outcome.NOT_APPLIED:
        row.update(not_applied(reason_of(result), message_of(result), step=method))
        return Rejected(method, reason_of(result), message_of(result))
    row.update(outcome=Outcome.UNKNOWN.value, reason=reason_of(result), message=message_of(result))
    entry: dict[str, Any] = {
        "item": row["index"],
        "step": method,
        "reason": reason_of(result),
        "next": "tracks.list",
    }
    if "track" in row:
        entry["track"] = row["track"]
    cleanup_state(manifest)["leftovers"].append(entry)
    return Unfinished(method, result)


def counted(row: dict[str, Any], what: str) -> Callable[[dict[str, Any]], None]:
    """The record of a write that clears something of the copy: one more of `what` in the row's cleared."""

    def record(_: dict[str, Any]) -> None:
        row.setdefault("cleared", {"clips": 0, "lanes": 0})[what] += 1

    return record


def made_ready(row: dict[str, Any]) -> Callable[[dict[str, Any]], None]:
    """The record of the notes: the row is ready to render."""

    def record(_: dict[str, Any]) -> None:
        row.update(ready=True)
        row.pop("reason")

    return record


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


async def open_preset(host: Host, manifest: Manifest, row: dict[str, Any], setup: Setup) -> dict[str, Any]:
    """A temporary track holding the preset; its instrument."""
    inserting = {"type": "instrument", "name": f"{plan.TRACK_NAME} {row['index'] + 1}", "position": setup.position}
    track = (await write(host, manifest, row, "tracks.insert", inserting, lambda r: row.update(track=r["ref"])))["ref"]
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


def sends_known(got: dict[str, Any]) -> bool:
    """Whether every send of a tracks.get read, and the window they are in, was observed: an enabled send needs the
    display of its level, which the host leaves out when it could not read it."""
    return bool(
        got.get("sendObservationsComplete")
        and (got.get("sendWindow") or {}).get("complete")
        and all(
            s.get("enabled") is False or (s.get("enabled") and (s.get("value") or {}).get("display") is not None)
            for s in got["sends"]
        )
    )


def active_sends(sends: list[dict[str, Any]]) -> list[str]:
    """The sends of a tracks.get read that feed an effect track: enabled, and not at minus infinity."""
    return [
        f"{(s.get('effectTrack') or {}).get('name') or 'an effect track'} ({s['value']['display']})"
        for s in sends
        if s["enabled"] and not silent(s["value"]["display"])
    ]


async def refuse_sends(host: Host, source: dict[str, Any]) -> None:
    """A copy keeps its sends, and the audio they return is not in a stem of the copy: such a track is not auditioned.
    So is one whose sends were not fully observed."""
    got = await read(host, "tracks.get", {"target": source})
    if not sends_known(got):
        raise Rejected(
            "tracks.get",
            SENDS_NOT_SUPPORTED,
            "The sends of the track were not fully observed, so it cannot be told whether it feeds an effect track; "
            "nothing was written.",
        )
    if active := active_sends(got["sends"]):
        raise Rejected(
            "tracks.get",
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
        await write(host, manifest, row, "clips.delete", {"target": clip["ref"]}, counted(row, "clips"))


def automation_left(lanes: list[dict[str, Any]]) -> list[str]:
    """The names of the lanes that still move: those that cannot be addressed, or hold points or clips."""
    return [
        lane.get("name") or "an unnamed lane"
        for lane in lanes
        if lane.get("target") is None or lane["count"] > 1 or lane["automationClips"]
    ]


async def clear_automation(host: Host, manifest: Manifest, row: dict[str, Any], copy: dict[str, Any]) -> list[str]:
    """Every lane of the copy that holds more than its base point emptied, so the copy plays at the values it has; the
    lanes that cannot be addressed, by name. A lane that still holds an automation clip refuses the whole row before
    any lane is written: Bitwig plays the clip instead of the lane and refuses a write that reaches behind it."""
    lanes = (await read(host, "automation.lanes.list", {"target": copy}))["lanes"]
    moving = [lane for lane in lanes if lane.get("target") is not None and automation_left([lane])]
    if held := [lane.get("name") or "an unnamed lane" for lane in lanes if lane["automationClips"]]:
        raise Rejected(
            "automation.points.set",
            "unsupported_scope",
            f"The copy's lanes {', '.join(held)} hold automation clips that stay when its clips are deleted; they "
            "cannot be cleared here (automation: keep plays them).",
        )
    for lane in moving:
        clearing = {"target": lane["target"], "range": "all", "points": []}
        await write(host, manifest, row, "automation.points.set", clearing, counted(row, "lanes"))
    return [lane.get("name") or "an unnamed lane" for lane in lanes if lane.get("target") is None]


async def launcher_busy(host: Host, source: dict[str, Any]) -> bool:
    """Whether a launcher clip of the track plays or is queued: it would override the arranger the render follows."""
    offset = 0
    while True:
        listed = await read(host, "launcher.list", {"target": source, "sceneOffset": offset})
        if any(s.get("playing") or s.get("queued") for s in listed["slots"]):
            return True
        following = (listed.get("next") or {}).get("sceneOffset")
        if listed.get("complete") is not False or following is None:
            return False
        offset = following


async def open_track(host: Host, manifest: Manifest, row: dict[str, Any], setup: Setup) -> dict[str, Any]:
    """The copy of a track, stripped to its sound source: its clips deleted and its automation cleared. Everything that
    can refuse the track is read before the copy is made. Its first instrument."""
    source = row["requested"]["track"]
    info = setup.tracks.get(source["id"].lower())
    if info is None:
        raise Rejected("tracks.duplicate", "target_not_found", "The track is not in the project.")
    if info.get("isGroup") or str(info.get("type")).lower() not in PLAYABLE:
        raise Rejected(
            "tracks.duplicate",
            NOT_INSTRUMENT,
            "Only an instrument track can take the test notes (clips.insert); nothing was written.",
        )
    await refuse_sends(host, source)
    if not any(d["type"] == plan.INSTRUMENT for d in (await read(host, "devices.list", {"target": source}))["devices"]):
        raise Rejected(
            "devices.list", NOT_INSTRUMENT, "The track has no instrument to play the notes; nothing was written."
        )
    if await launcher_busy(host, source):
        raise Rejected(
            "launcher.list",
            "unsafe_state",
            "A launcher clip of the track plays or is queued and overrides the arranger the render follows; "
            "launcher.returnToArrangement first. Nothing was written.",
        )
    copied = {"target": source}
    await write(host, manifest, row, "tracks.duplicate", copied, lambda r: row.update(track=r["ref"], source=source))
    copy = row["track"]
    listed = (await read(host, "devices.list", {"target": copy, "presetNames": True}))["devices"]
    instrument: dict[str, Any] = next(d for d in listed if d["type"] == plan.INSTRUMENT)
    row["device"] = shown(instrument)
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
        pads = await pads_of(host, device) if device["name"] == plan.DRUM_MACHINE else []
        item = plan.item_plan(setup.line, pads)
        row["plan"] = dataclasses.asdict(item)
        await write(host, manifest, row, "clips.insert", plan.clip_request(row["track"], item), made_ready(row))
    except Rejected as stop:
        row.update(not_applied(stop.reason, stop.message, step=stop.step))
    manifest.save()


def cleanup_state(manifest: Manifest) -> dict[str, list[dict[str, Any]]]:
    state: dict[str, list[dict[str, Any]]] = manifest.data.setdefault(
        "cleanup", {"deleted": [], "unknown": [], "refused": [], "leftovers": []}
    )
    state.setdefault("refused", [])
    return state


def unresolved(manifest: Manifest) -> list[dict[str, Any]]:
    """The cleanup entries whose track may still be in the project: a delete that ended unknown, one that was refused
    and a write whose track was never seen."""
    state = cleanup_state(manifest)
    return [*state["unknown"], *state["refused"], *state["leftovers"]]


def record_leftovers(manifest: Manifest, reason: str) -> None:
    state = cleanup_state(manifest)
    known = {r["id"] for r in state["deleted"]} | {e["track"]["id"] for e in unresolved(manifest) if "track" in e}
    for row in manifest.rows:
        track = row.get("track")
        if track is not None and track["id"] not in known:
            state["leftovers"].append({"track": track, "reason": reason, "next": "tracks.list"})
            known.add(track["id"])


def settle_pending(manifest: Manifest) -> bool:
    """A stored run's writes whose outcome was never seen (the client died between dispatch and answer): each is
    unknown, listed as a leftover to inspect, and never done again. True when there was one."""
    state = cleanup_state(manifest)
    found = False
    for row in manifest.rows:
        if "pending" in row:
            found = True
            entry: dict[str, Any] = {
                "item": row["index"],
                "step": row.pop("pending"),
                "reason": "not_observed",
                "next": "tracks.list",
            }
            if "track" in row:
                entry["track"] = row["track"]
            state["leftovers"].append(entry)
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
    """Delete, one call each, the tracks this run inserted or copied. An unknown or a refused delete is never retried;
    the track stays and the call's outcome says so."""
    state = cleanup_state(manifest)
    settled = {r["id"] for r in state["deleted"]} | {e["track"]["id"] for e in unresolved(manifest) if "track" in e}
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
            elif result.get("outcome") == Outcome.NOT_APPLIED:
                state["refused"].append(
                    {"track": track, "reason": reason_of(result), "message": message_of(result), "next": "tracks.list"}
                )
            else:
                state["unknown"].append({"track": track, "next": "tracks.list"})
        manifest.data.pop("deleting")
        manifest.save()
    return state

"""The host calls of an audition: each item's track, device and clip, and the deletion of what the run inserted."""

from __future__ import annotations

import dataclasses
from pathlib import PurePath
from typing import Any

from bitwig_agent.analysis_tree.execute import Host
from bitwig_agent.errors import BridgeError, not_applied
from bitwig_agent.presets_audition import plan
from bitwig_agent.presets_audition.manifest import Manifest
from bitwig_agent.protocol.base import SUCCEEDED

READY = "ready"
NOT_INSTRUMENT = "not_instrument"
CONFIRMED, MISMATCH, UNKNOWN = "confirmed", "mismatch", "unknown"


class Unfinished(Exception):
    """A write that ended neither applied nor refused: the host may have changed, so the run stops writing."""

    def __init__(self, result: dict[str, Any]):
        self.result = result
        super().__init__(result.get("message", "write did not finish"))


async def write(host: Host, method: str, params: dict[str, Any]) -> dict[str, Any]:
    result: dict[str, Any] = await host.call(method, params, host.remaining_ms())
    if result.get("outcome") not in SUCCEEDED:
        raise Unfinished(result)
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


async def build_item(host: Host, manifest: Manifest, index: int, line: plan.Timeline, position: Any) -> None:
    """The track, the device and the notes of one item; what Bitwig refuses ends the row, an unfinished write stops
    the run. Every ref is saved the moment it is known."""
    row = manifest.rows[index]
    step = "tracks.insert"
    try:
        track = (
            await write(
                host,
                "tracks.insert",
                {"type": "instrument", "name": f"{plan.TRACK_NAME} {index + 1}", "position": position},
            )
        )["ref"]
        row["track"] = track
        manifest.save()
        step = "devices.insert"
        inserted = (await write(host, "devices.insert", {"to": track, "insert": row["requested"]["insert"]}))["ref"]
        step = "devices.list"
        listed = await host.call("devices.list", {"target": track, "presetNames": True}, host.remaining_ms())
        device = next((d for d in listed["devices"] if d["ref"].get("index") == inserted.get("index")), None)
        if device is None or device["type"] != plan.INSTRUMENT:
            row.update(
                not_applied(
                    NOT_INSTRUMENT, "The device is not an instrument; nothing was rendered.", step="devices.list"
                )
            )
            row["device"] = (
                None if device is None else {"ref": device["ref"], "name": device["name"], "type": device["type"]}
            )
            manifest.save()
            return
        row["device"] = {"ref": device["ref"], "name": device["name"], "type": device["type"]}
        row["presetName"] = device.get("presetName")
        row["identity"] = identity(row["requested"], row["presetName"])
        pads = await pads_of(host, device) if device["name"] == plan.DRUM_MACHINE else []
        item = plan.item_plan(line, pads)
        row["plan"] = dataclasses.asdict(item)
        step = "clips.insert"
        await write(
            host,
            "clips.insert",
            {
                "to": {"track": track, "start": 0},
                "name": plan.CLIP_NAME,
                "length": item.clip_length,
                "notes": item.notes,
            },
        )
        row["outcome"] = READY
    except BridgeError as exc:
        row.update(not_applied(exc.error["reason"], exc.error["message"], step=step))
    manifest.save()


def cleanup_state(manifest: Manifest) -> dict[str, list[dict[str, Any]]]:
    state: dict[str, list[dict[str, Any]]] = manifest.data.setdefault(
        "cleanup", {"deleted": [], "unknown": [], "leftovers": []}
    )
    return state


async def delete_tracks(host: Host, manifest: Manifest) -> dict[str, list[dict[str, Any]]]:
    """Delete, one call each, the tracks this run inserted. An unknown delete is never retried; a refused one stays."""
    state = cleanup_state(manifest)
    settled = {r["id"] for r in state["deleted"]} | {
        e["track"]["id"] for e in (*state["unknown"], *state["leftovers"]) if "track" in e
    }
    for row in reversed(manifest.rows):
        track = row.get("track")
        if track is None or track["id"] in settled:
            continue
        try:
            result = await host.call("tracks.delete", {"target": track}, host.remaining_ms())
        except BridgeError as exc:
            state["leftovers"].append({"track": track, "reason": exc.error["reason"], "next": "tracks.list"})
        else:
            if result.get("outcome") in SUCCEEDED:
                state["deleted"].append(track)
            else:
                state["unknown"].append({"track": track, "next": "tracks.list"})
        manifest.save()
    return state

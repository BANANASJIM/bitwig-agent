"""A fake host for presets.audition. It encodes only what the design cites of Bitwig: tracks.insert returns a ref,
devices.insert returns the device ref, devices.list reads each device's type and the preset it was loaded from
(which is not the device's name), chains.list gives a Drum Machine's pads, clips.insert takes notes, export.audio
writes one file per source in order and reports each with its source ref, jobs.get follows a running job, and
tracks.delete refuses a ref whose name no longer matches."""

import asyncio
import math
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pytest
from audio_support import RATE
from fakes import ARRANGER_FRAME, ProjectReads, RunningRender, project_read, track_ref

from bitwig_agent.core.composed import HANDLERS
from bitwig_agent.errors import bridge_error, unknown_result
from bitwig_agent.protocol import validate_call

PHRASE = [{"beat": 0, "pitch": 60, "velocity": 100, "duration": 3}]
SWEEP = {"low": 36, "high": 47}
SECONDS_PER_BEAT = 0.5
EXISTING = [track_ref(f"00000000-0000-4000-8000-{i:012d}", name) for i, name in ((1, "Lead"), (2, "Bass"))]


class Killed(BaseException):
    """The client process dying: nothing after the call it interrupts runs."""


@dataclass
class Original:
    """A track of the project the audition may copy: what tracks.duplicate keeps and what it must clear."""

    name: str
    preset: "Preset"
    type: str = "Instrument"
    is_group: bool = False
    clips: int = 2
    lanes: tuple[dict, ...] = ()
    sends: tuple[dict, ...] = ()
    mute: bool = False
    solo: bool = False
    note_effects: tuple[str, ...] = ()
    input_kind: str = "all_ins"
    sidechain: str | None = None
    refuses_duplicate: bool = False
    queued: bool = False
    no_instrument: bool = False
    sends_observed: bool = True
    sends_window: bool = True


@dataclass
class Preset:
    stem: str
    device: str = "Polymer"
    kind: str = "instrument"
    db: float = -20.0
    sounds: frozenset[int] | None = None
    pads: tuple[int, ...] = ()
    drone: bool = False
    shows_as: str | None = None
    attack: float = 0.0
    release: float = 0.0
    click: bool = False
    noise_db: float | None = None
    cold_silent_passes: int = 0


def preset_path(stem):
    return f"/presets/{stem}.bwpreset"


def file_insert(stem):
    return {"kind": "file", "path": preset_path(stem)}


class AuditionHost(ProjectReads, RunningRender):
    def __init__(self, folder: Path, presets: list[Preset]):
        self.folder = folder
        self.presets = {preset_path(p.stem): p for p in presets}
        self.tracks = list(EXISTING)
        self.devices: dict[str, tuple[dict, Preset]] = {}
        self.notes: dict[str, list[dict]] = {}
        self.calls: list[tuple[str, dict]] = []
        self.exports: list[dict] = []
        self.unknown_delete: set[str] = set()
        self.refused_delete: set[str] = set()
        self.not_applied_delete: set[str] = set()
        self.unknown_insert: str | None = None
        self.renamed_on_load: set[str] = set()
        self.playing = False
        self.export_answer: dict | None = None
        self.next_id = 100
        self.holds: list[dict] = []
        self.counts: dict[str, int] = {}
        self.kill_before: tuple[str, int] | None = None
        self.kill_after: tuple[str, int] | None = None
        self.originals: dict[str, Original] = {}
        self.copies: dict[str, dict] = {}
        self.unknown_duplicate = False
        self.deleted_clips: list[dict] = []
        self.cleared_lanes: list[dict] = []
        self.clip_notes: dict[str, dict] = {}
        self.refused_inserts: set[str] = set()
        self.unknown_insert_device: set[str] = set()
        self.export_warnings: list[str] = []
        self.refuse_automation = False
        self.stem_renders: dict[str, int] = {}

    def add_original(self, original: Original):
        self.next_id += 1
        ref = track_ref(f"00000000-0000-4000-8000-{self.next_id:012d}", original.name)
        self.tracks.append(ref)
        self.originals[ref["id"]] = original
        return ref

    def methods(self):
        return [m for m, _ in self.calls]

    async def call(self, method, params, timeout_ms=5000):
        self.calls.append((method, params))
        self.counts[method] = self.counts.get(method, 0) + 1
        here = (method, self.counts[method])
        if self.kill_before == here:
            raise Killed
        result = await project_read(self.read, params) if method == "project.read" else await self.read(method, params)
        if self.kill_after == here:
            raise Killed
        return result

    def status(self, params):
        return {"projectName": "Audition Test", "holds": self.holds, "engineActive": True}

    def transport_get(self, params):
        return {"playing": self.playing, "projectName": "Audition Test"}

    def tracks_list(self, params):
        row = {"mute": False, "parent": None, "type": "Instrument"}
        return {
            "window": {"complete": True},
            "tracks": [{**row, **self.listed(r), "ref": r, "name": r["name"]} for r in self.tracks],
        }

    def listed(self, ref):
        original = self.originals.get(ref["id"])
        if original is None:
            return {}
        return {
            "type": original.type,
            "isGroup": original.is_group,
            "mute": original.mute,
            "solo": original.solo,
        }

    def tracks_duplicate(self, params):
        source = params["target"]
        original = self.originals[source["id"]]
        if original.refuses_duplicate:
            return {"outcome": "not_applied", "reason": "unsupported_scope", "message": "Cannot duplicate this track."}
        if self.unknown_duplicate:
            return {
                "outcome": "unknown",
                "reason": "not_observed",
                "detail": "unique_copy_not_observed",
                "requested": params,
                "next": "Inspect tracks.list, then ack tracks.duplicate; never retry before that.",
            }
        self.next_id += 1
        ref = track_ref(f"00000000-0000-4000-8000-{self.next_id:012d}", f"{source['name']} 2")
        at = next(i for i, r in enumerate(self.tracks) if r["id"] == source["id"])
        self.tracks.insert(at + 1, ref)
        device = {"kind": "device", "track": ref, "index": 0, "name": original.preset.device}
        self.devices[ref["id"]] = (device, original.preset)
        self.copies[ref["id"]] = {
            "original": original,
            "clips": [
                {"kind": "clip", "track": ref, "lane": "main", "start": 4.0 * i, "name": f"Clip {i}"}
                for i in range(original.clips)
            ],
            "lanes": [{**lane, "owner": ref} for lane in original.lanes],
        }
        return {"outcome": "applied", "verification": "native_readback", "ref": ref, "source": source}

    def tracks_get(self, params):
        original = self.originals[params["target"]["id"]]
        sends = [
            {
                "ref": {"kind": "send", "track": params["target"], "index": i, "name": send["name"]},
                "value": {
                    "value": 0.0 if send["display"].startswith("-Inf") else 0.5,
                    **({} if send.get("hide_display") else {"display": send["display"]}),
                },
                "enabled": send["enabled"],
                "preFader": False,
                "mode": {"value": "post", "options": ["pre", "post"]},
                "effectTrack": {"kind": "track", "id": f"00000000-0000-4000-8000-{900 + i:012d}", "name": send["name"]},
            }
            for i, send in enumerate(original.sends)
        ]
        return {
            "ref": params["target"],
            "sends": sends,
            "sendObservationsComplete": original.sends_observed,
            "sendWindow": {"offset": 0, "capacity": 8, "total": len(sends), "complete": original.sends_window},
            "observationsComplete": original.sends_observed,
        }

    def launcher_list(self, params):
        original = self.originals[params["target"]["id"]]
        slot = {"hasContent": original.queued, "playing": False, "queued": original.queued}
        return {"slots": [slot], "complete": True}

    def arranger_list(self, params):
        target = params.get("target")
        if target is None or target["id"] not in self.copies:
            return {"clips": [], **ARRANGER_FRAME}
        return {"clips": [{"ref": ref} for ref in self.copies[target["id"]]["clips"]], **ARRANGER_FRAME}

    def clips_delete(self, params):
        ref = params["target"]
        self.deleted_clips.append(ref)
        copy = self.copies.get(ref["track"]["id"])
        if copy is not None:
            copy["clips"] = [c for c in copy["clips"] if c["start"] != ref["start"]]
            for lane in copy["lanes"]:
                lane["attached"] = max(0, lane.get("attached", 0) - 1)
        return {"outcome": "applied", "verification": "native_readback"}

    def automation_lanes_list(self, params):
        copy = self.copies[params["target"]["id"]]
        return {
            "lanes": [
                {
                    "target": None
                    if lane.get("unmapped")
                    else {"kind": "parameter", "owner": params["target"], "id": lane["name"]},
                    "name": lane["name"],
                    "count": lane["count"],
                    "automationClips": lane.get("clips", 0) + lane.get("attached", 0),
                }
                for lane in copy["lanes"]
            ]
        }

    def automation_points_set(self, params):
        owner = params["target"]["owner"]
        lane = next(x for x in self.copies[owner["id"]]["lanes"] if x["name"] == params["target"]["id"])
        if self.refuse_automation or lane.get("clips", 0) + lane.get("attached", 0):
            return {
                "outcome": "not_applied",
                "reason": "overlap",
                "message": "This write reaches behind an automation clip, where Bitwig plays the clip instead.",
            }
        self.cleared_lanes.append(params["target"])
        lane["count"] = 1
        return {"outcome": "applied", "verification": "native_readback"}

    def tracks_routing_get(self, params):
        original = self.copies[params["target"]["id"]]["original"]
        return {"input": {"entry": {"kind": original.input_kind}, "name": "Other Track"}}

    def devices_sidechain_get(self, params):
        original = self.copies[params["target"]["track"]["id"]]["original"]
        source = {"kind": original.sidechain or "none"}
        return {"components": [{"label": "Sidechain", "source": source, "sourceName": "Kick"}]}

    def notes_get(self, params):
        return self.clip_notes[params["target"]["name"]]

    def tracks_insert(self, params):
        if self.unknown_insert == params["name"]:
            return unknown_result("not_observed", "No track was observed.")
        self.next_id += 1
        ref = track_ref(f"00000000-0000-4000-8000-{self.next_id:012d}", params["name"])
        self.tracks.append(ref)
        return {"outcome": "applied", "verification": "native_readback", "ref": ref}

    def devices_insert(self, params):
        preset = self.presets[params["insert"]["path"]]
        if preset.stem in self.unknown_insert_device:
            return {"outcome": "unknown", "reason": "not_observed", "beforeCount": 0, "afterCount": 0, "inserted": None}
        if preset.stem in self.refused_inserts:
            return {"outcome": "not_applied", "reason": "invalid_file", "message": "Bitwig cannot load this file."}
        track = params["to"]
        device = {"kind": "device", "track": track, "index": 0, "name": preset.device}
        self.devices[track["id"]] = (device, preset)
        if preset.stem in self.renamed_on_load:
            self.tracks = [{**r, "name": "Renamed"} if r["id"] == track["id"] else r for r in self.tracks]
        return {"outcome": "applied", "verification": "native_readback", "ref": device}

    def devices_list(self, params):
        copy = self.copies.get(params["target"]["id"])
        if copy is not None:
            return self.copied_devices(params, copy)
        if params["target"]["id"] in self.originals:
            return self.copied_devices(params, {"original": self.originals[params["target"]["id"]]})
        device, preset = self.devices[params["target"]["id"]]
        row = {"ref": device, "name": preset.device, "type": preset.kind}
        return {
            "devices": [{**row, "presetName": preset.shows_as or preset.stem} if params.get("presetNames") else row]
        }

    def copied_devices(self, params, copy):
        track = params["target"]
        original = copy["original"]
        rows: list[dict] = []
        for name in original.note_effects:
            rows.append(
                {
                    "ref": {"kind": "device", "track": track, "index": len(rows), "name": name},
                    "name": name,
                    "type": "note-effect",
                }
            )
        preset = original.preset
        if not original.no_instrument:
            rows.append(
                {
                    "ref": {"kind": "device", "track": track, "index": len(rows), "name": preset.device},
                    "name": preset.device,
                    "type": preset.kind,
                    "presetName": preset.shows_as or preset.stem,
                }
            )
        return {"devices": rows}

    def chains_list(self, params):
        _, preset = self.devices[params["target"]["track"]["id"]]
        if not preset.pads:
            raise bridge_error("invalid_target", "The device has no chains.")
        return {"chains": [{"ref": {"kind": "chain"}, "name": f"Pad {p}", "pad": p} for p in preset.pads]}

    def clips_insert(self, params):
        self.notes[params["to"]["track"]["id"]] = params["notes"]
        return {"outcome": "applied", "verification": "native_readback"}

    def tracks_delete(self, params):
        ref = params["target"]
        current = next((r for r in self.tracks if r["id"] == ref["id"]), None)
        if current is None or current["name"] != ref["name"]:
            raise bridge_error("target_changed", "The track's name no longer matches.")
        if ref["name"] in self.unknown_delete:
            return unknown_result("not_observed", "The track was not observed leaving.")
        if ref["name"] in self.refused_delete:
            raise bridge_error("unsafe_state", f"{ref['name']} is in use.")
        if ref["name"] in self.not_applied_delete:
            return {"outcome": "not_applied", "reason": "unsafe_state", "message": f"{ref['name']} is in use."}
        self.tracks = [r for r in self.tracks if r["id"] != ref["id"]]
        return {"outcome": "applied", "verification": "native_readback"}

    def stem(self, track_id, seconds):
        _, preset = self.devices[track_id]
        render_num = self.stem_renders.get(track_id, 0)
        self.stem_renders[track_id] = render_num + 1
        out = np.zeros(int(seconds * RATE))
        if render_num < preset.cold_silent_passes:
            return out
        amplitude = 10 ** (preset.db / 20)
        for note in self.notes.get(track_id, []):
            if preset.sounds is not None and note["pitch"] not in preset.sounds:
                continue
            begin = int(note["beat"] * SECONDS_PER_BEAT * RATE)
            t = np.arange(len(out) - begin) / RATE
            held = note["duration"] * SECONDS_PER_BEAT
            envelope = np.ones_like(t) if not preset.attack else np.minimum(1.0, t / preset.attack)
            if preset.click:
                envelope = (t < 0.005).astype(float)
            elif not preset.drone:
                envelope = envelope * np.where(
                    t < held, 1.0, np.exp(-(t - held) / preset.release) if preset.release else 0.0
                )
            out[begin:] += amplitude * envelope * np.sin(2 * math.pi * 440.0 * t)
        if preset.noise_db is not None:
            out += 10 ** (preset.noise_db / 20) * np.random.default_rng(1).standard_normal(len(out))
        return out

    def export_audio(self, params):
        if self.export_answer is not None:
            return self.export_answer
        self.exports.append(params)
        seconds = (params["end"] - params["start"]) * SECONDS_PER_BEAT
        done = self.rendered(params, [self.stem(source["id"], seconds) for source in params["sources"]])
        if self.export_warnings and "files" in done:
            done["warnings"] = [w.format(**{"track": params["sources"][0]["id"]}) for w in self.export_warnings]
        return done


def rows(items):
    """Presets as search rows; a dict is an item as it is."""
    return [i if isinstance(i, dict) else {"name": i.stem, "insert": file_insert(i.stem)} for i in items]


def clean(result):
    """Every row ends in one of the three outcomes, an applied one with its verification, and no internal state leaks."""
    for row in result.get("items", ()):
        assert row["outcome"] in ("applied", "not_applied", "unknown"), row
        assert not {"pending", "ready"} & row.keys()
        assert ("verification" in row) == (row["outcome"] == "applied")
        if row["outcome"] != "applied":
            assert "reason" in row
    return result


def run(tmp_path, host, items, timeout=5000, **args):
    params, _ = validate_call(
        "presets.audition",
        {"items": rows(items), "directory": str(tmp_path / "cache"), "phrase": PHRASE, "scan": SWEEP, **args},
    )
    return clean(asyncio.run(HANDLERS["presets.audition"](host, params, timeout)))


def resume(tmp_path, host, run_id, timeout=5000, **args):
    params, _ = validate_call("presets.audition", {"run": run_id, "directory": str(tmp_path / "cache"), **args})
    return clean(asyncio.run(HANDLERS["presets.audition"](host, params, timeout)))


def host_for(tmp_path, presets):
    return AuditionHost(tmp_path, presets)


def killed(tmp_path, host, items=None, **args):
    """Run an audition that the host kills, and return the id of the run it left."""
    with pytest.raises(Killed):
        run(tmp_path, host, list(items or [Preset("Warm A", db=-14.0)]), **args)
    (folder,) = (tmp_path / "cache").glob("*/*")
    return folder.name

"""A fake host for presets.audition. It encodes only what the design cites of Bitwig: tracks.insert returns a ref,
devices.insert returns the device ref, devices.list reads each device's type and the preset it was loaded from
(which is not the device's name), chains.list gives a Drum Machine's pads, clips.insert takes notes, export.audio
writes one file per source in order and reports each with its source ref, jobs.get follows a running job, and
tracks.delete refuses a ref whose name no longer matches."""

import math
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from audio_support import RATE
from fakes import ProjectReads, RunningRender, project_read, track_ref

from bitwig_agent.errors import bridge_error, unknown_result

SECONDS_PER_BEAT = 0.5
EXISTING = [track_ref(f"00000000-0000-4000-8000-{i:012d}", name) for i, name in ((1, "Lead"), (2, "Bass"))]


class Killed(BaseException):
    """The client process dying: nothing after the call it interrupts runs."""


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
        self.unknown_insert: str | None = None
        self.renamed_on_load: set[str] = set()
        self.playing = False
        self.export_answer: dict | None = None
        self.next_id = 100
        self.holds: list[dict] = []
        self.counts: dict[str, int] = {}
        self.kill_before: tuple[str, int] | None = None
        self.kill_after: tuple[str, int] | None = None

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
        return {"window": {"complete": True}, "tracks": [{**row, "ref": r, "name": r["name"]} for r in self.tracks]}

    def tracks_insert(self, params):
        if self.unknown_insert == params["name"]:
            return unknown_result("not_observed", "No track was observed.")
        self.next_id += 1
        ref = track_ref(f"00000000-0000-4000-8000-{self.next_id:012d}", params["name"])
        self.tracks.append(ref)
        return {"outcome": "applied", "verification": "native_readback", "ref": ref}

    def devices_insert(self, params):
        preset = self.presets[params["insert"]["path"]]
        track = params["to"]
        device = {"kind": "device", "track": track, "index": 0, "name": preset.device}
        self.devices[track["id"]] = (device, preset)
        if preset.stem in self.renamed_on_load:
            self.tracks = [{**r, "name": "Renamed"} if r["id"] == track["id"] else r for r in self.tracks]
        return {"outcome": "applied", "verification": "native_readback", "ref": device}

    def devices_list(self, params):
        device, preset = self.devices[params["target"]["id"]]
        row = {"ref": device, "name": preset.device, "type": preset.kind}
        return {
            "devices": [{**row, "presetName": preset.shows_as or preset.stem} if params.get("presetNames") else row]
        }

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
        self.tracks = [r for r in self.tracks if r["id"] != ref["id"]]
        return {"outcome": "applied", "verification": "native_readback"}

    def stem(self, track_id, seconds):
        _, preset = self.devices[track_id]
        out = np.zeros(int(seconds * RATE))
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
        return self.rendered(params, [self.stem(source["id"], seconds) for source in params["sources"]])

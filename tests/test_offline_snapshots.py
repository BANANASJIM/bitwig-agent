import asyncio
import hashlib
import json
from typing import Any

import pytest
from fakes import project_read
from song_support import BACK, IDS, Host, locked, mutated, only, seen

from bitwig_agent.core.invoke import Error, Result, invoke
from bitwig_agent.protocol import validate_call


class PoisonHost:
    async def call(self, method: str, params: dict[str, Any], timeout_ms: int = 5000) -> dict[str, Any]:
        raise AssertionError(f"offline call must not touch host: {method}")


class MixSnapshotHost(Host):
    def __init__(self) -> None:
        super().__init__()
        self.chains = {"p": ["Polysynth", "Compressor+"], "l": ["Polymer", "Delay+"], "d": ["Drum Machine"]}
        self.cutoff = [
            {"beat": 20, "value": 0.3, "display": "0.3", "interpolation": "linear"},
            {"beat": 36, "value": 0.85, "display": "0.85", "interpolation": "hold"},
        ]

    def track_by_key(self, key: str) -> dict[str, Any]:
        return next(row["ref"] for row in self.rows if row["ref"]["id"] == IDS[key])

    def dref(self, key: str, index: int) -> dict[str, Any]:
        return {"kind": "device", "track": self.track_by_key(key), "index": index, "name": self.chains[key][index]}

    def param_ref(self, pid: str, name: str) -> dict[str, Any]:
        return {"kind": "parameter", "owner": self.dref("l", 0), "id": pid, "name": name}

    def cutoff_hash(self) -> str:
        return hashlib.sha256(json.dumps(self.cutoff).encode()).hexdigest()

    def _mixer(self, target: dict[str, Any]) -> dict[str, Any]:
        return {
            "ref": target,
            "volume": {"value": 0.75, "display": "-2.0 dB", "ref": {"kind": "parameter", "owner": target, "id": "vol"}},
            "pan": {"value": 0.5, "display": "C", "ref": {"kind": "parameter", "owner": target, "id": "pan"}},
            "mute": target["id"] == IDS["k"],
            "solo": False,
            "sends": [],
        }

    def _devices(self, target: dict[str, Any]) -> dict[str, Any]:
        key = BACK[target["id"]]
        items = [{"ref": self.dref(key, i), "name": n, "type": "inst"} for i, n in enumerate(self.chains.get(key, []))]
        return {"devices": items}

    def _sidechain(self, target: dict[str, Any]) -> dict[str, Any]:
        key = BACK[target["track"]["id"]]
        if self.chains[key][target["index"]] != "Compressor+":
            return {"components": []}
        comp = {
            "ref": {"kind": "sidechain", "device": target, "index": 0, "id": "SC0"},
            "label": "Sidechain",
            "kind": "audio",
            "kinds": ["none", "post_fader"],
            "writable": True,
            "source": {"kind": "post_fader", "track": self.track_by_key("d")},
            "sourceName": "Post-Fader",
        }
        return {"components": [comp]}

    def _lanes(self, target: dict[str, Any]) -> dict[str, Any]:
        if BACK[target["id"]] != "l":
            return {"lanes": []}
        row = {
            "target": self.param_ref("CONTENTS/CUTOFF", "Cutoff"),
            "name": "Cutoff",
            "count": len(self.cutoff),
            "pointsHash": self.cutoff_hash(),
            "automationClips": 0,
        }
        return {"lanes": [row]}

    def _parameters(self, _target: dict[str, Any]) -> dict[str, Any]:
        rows = [
            {"ref": self.param_ref("CONTENTS/CUTOFF", "Cutoff"), "name": "Cutoff", "value": {"value": 0.5}},
            {"ref": self.param_ref("CONTENTS/RES", "Resonance"), "name": "Resonance", "value": {"value": 0.0}},
        ]
        return {"parameters": rows}

    async def read(self, method: str, params: dict[str, Any], timeout_ms: int = 5000) -> dict[str, Any]:
        handlers = {
            "tracks.get": self._mixer,
            "tracks.routing.get": lambda _t: {"output": {"kind": "master"}},
            "devices.list": self._devices,
            "devices.get": lambda _t: {"enabled": True},
            "modulators.list": lambda _t: {"modulators": []},
            "devices.sidechain.get": self._sidechain,
            "automation.lanes.list": self._lanes,
            "parameters.list": self._parameters,
        }
        if method in handlers:
            return handlers[method](params["target"])
        if method == "automation.points.get" and params["target"]["owner"]["kind"] == "device":
            return {"lane": {"pointsHash": self.cutoff_hash()}, "points": list(self.cutoff), "truncated": False}
        return await super().read(method, params, timeout_ms)


def write_json(path: Any, payload: Any) -> str:
    path.write_text(json.dumps(payload), encoding="utf-8")
    return str(path)


def snapshot_pages(
    host: Any,
    *,
    include: tuple[str, ...] = (),
    include_muted: bool = False,
    page: int = 50,
) -> list[dict[str, Any]]:
    async def collect() -> list[dict[str, Any]]:
        pages: list[dict[str, Any]] = []
        offset = 0
        while True:
            params: dict[str, Any] = {"include": list(include), "offset": offset}
            if include_muted:
                params["includeMuted"] = True
            chunk = await project_read(host.read, params, page=page)
            pages.append(chunk)
            if "truncated" not in chunk:
                return pages
            offset = chunk["truncated"]["nextOffset"]

    return asyncio.run(collect())


def append_extra_reads(
    pages: list[dict[str, Any]],
    host: Any,
    *,
    key: bool = False,
    enabled: bool = False,
    parameters: bool = False,
) -> list[dict[str, Any]]:
    async def collect() -> list[dict[str, Any]]:
        extra: list[dict[str, Any]] = []
        if key:
            extra.append({"method": "project.key.get", "result": await host.read("project.key.get", {})})
        if enabled:
            refs = [
                dev["ref"]
                for chunk in pages
                for entry in chunk["reads"]
                if entry["method"] == "devices.list" and "result" in entry
                for dev in entry["result"]["devices"]
                if "ref" in dev
            ]
            extra.extend(
                [
                    {"method": "devices.get", "target": ref, "result": await host.read("devices.get", {"target": ref})}
                    for ref in refs
                ]
            )
        if parameters:
            dev_ref = host.dref("l", 0)
            extra.append(
                {
                    "method": "parameters.list",
                    "target": dev_ref,
                    "result": await host.read("parameters.list", {"target": dev_ref}),
                }
            )
        pages[-1]["reads"].extend(extra)
        return pages

    return asyncio.run(collect())


def run_ok(method: str, args: dict[str, Any], client: Any) -> dict[str, Any]:
    out = asyncio.run(invoke(method, args, client))
    assert isinstance(out, Result), out
    return out.result


def run_err(method: str, args: dict[str, Any], client: Any) -> dict[str, Any]:
    out = asyncio.run(invoke(method, args, client))
    assert isinstance(out, Error), out
    return out.error


@pytest.mark.parametrize("level", [0, 1, 2])
def test_song_view_from_file_matches_live_host_and_hash_offline(tmp_path, level):
    host = Host()
    pages = append_extra_reads(snapshot_pages(host, include_muted=True, page=3), host, key=True)
    snap = write_json(tmp_path / f"snap-{level}.json", pages)
    live = run_ok("song.view", {"level": level, "originBeat": 4}, host)
    offline = run_ok("song.view", {"level": level, "originBeat": 4, "file": snap}, PoisonHost())
    assert offline == live
    assert offline["source"]["viewHash"] == live["source"]["viewHash"]


def test_song_view_level_three_from_file_matches_live_host_offline(tmp_path):
    host = MixSnapshotHost()
    pages = append_extra_reads(
        snapshot_pages(host, include=("mixer", "devices", "automation"), include_muted=True),
        host,
        key=True,
        enabled=True,
    )
    snap = write_json(tmp_path / "mix-snap.json", pages[0])
    live = run_ok("song.view", {"level": 3, "originBeat": 4}, host)
    offline = run_ok("song.view", {"level": 3, "originBeat": 4, "file": snap}, PoisonHost())
    assert offline == live
    assert offline["source"]["viewHash"] == live["source"]["viewHash"]


def test_song_view_from_plain_project_read_fails_closed_on_absent_reads(tmp_path):
    host = MixSnapshotHost()
    plain = write_json(
        tmp_path / "plain.json",
        snapshot_pages(host, include=("mixer", "devices", "automation"), include_muted=True)[0],
    )
    out = run_ok("song.view", {"level": 3, "originBeat": 4, "file": plain}, PoisonHost())
    assert out["song"]["key"]["declared"] == {"unknown": "not_in_file"}
    assert out["source"]["complete"] is False
    assert any(u["element"] == "declaredKey" and u["reason"] == "not_in_file" for u in out["source"]["unknown"])
    pad = next(m for m in out["mix"] if m["track"] == "Pad")
    assert all(d["bypass"] == {"unknown": "not_in_file"} for d in pad["devices"])

    no_mixer = write_json(tmp_path / "no-mixer.json", snapshot_pages(host, include_muted=True)[0])
    err = run_err("song.view", {"level": 3, "originBeat": 4, "file": no_mixer}, PoisonHost())
    assert err["reason"] == "invalid_file"
    assert err["details"]["missing"][0]["method"] == "tracks.get"


def test_song_diff_from_file_matches_live_host_offline(tmp_path):
    host = Host()
    pages = append_extra_reads(snapshot_pages(host, include_muted=True, page=3), host, key=True)
    snap = write_json(tmp_path / "snap.json", pages)
    doc = mutated(["song", "bpm"], 140)
    live = run_ok("song.diff", {"intent": doc, "originBeat": 4}, host)
    offline = run_ok("song.diff", {"intent": doc, "originBeat": 4, "file": snap}, PoisonHost())
    assert offline == live
    assert offline["summary"]["viewHash"] == live["summary"]["viewHash"]


def test_song_diff_from_file_level_three_replays_parameters_and_withholds_catalog(tmp_path):
    host = MixSnapshotHost()
    pages = append_extra_reads(
        snapshot_pages(host, include=("mixer", "devices", "automation"), include_muted=True),
        host,
        key=True,
        enabled=True,
        parameters=True,
    )
    snap = write_json(tmp_path / "mix-params.json", pages[0])
    intent = {
        "intent": 1,
        "mix": {
            "Lead": {
                "devices": [{"name": "Polymer"}, {"name": "Reverb"}],
                "automation": [
                    {
                        "parameter": {"device": "Polymer", "name": "Resonance"},
                        "bars": "5-8",
                        "direction": "rise",
                        "range": [0.1, 0.9],
                    }
                ],
            }
        },
    }
    out = run_ok("song.diff", {"intent": intent, "originBeat": 4, "file": snap}, PoisonHost())
    missing_device = only(out, "L3.Lead.devices[1]")
    assert missing_device["suggestion"] is None
    assert "not_in_file" in missing_device["suggestionNote"]
    missing_lane = only(out, "L3.Lead.automation.Polymer.Resonance.5-8")
    assert missing_lane["suggestion"]["calls"][0]["method"] == "automation.points.set"


def test_song_diff_from_view_file_matches_findings_and_fails_closed_offline(tmp_path):
    host, doc = locked(2)
    _, view_doc = seen(host, 2)
    view_path = write_json(tmp_path / "view-l2.json", view_doc)
    clean = run_ok("song.diff", {"intent": doc, "viewFile": view_path}, PoisonHost())
    assert clean["findings"] == []
    assert clean["summary"]["viewHash"] == view_doc["source"]["viewHash"]

    changed = mutated(["song", "bpm"], 140)
    changed["notes"]["Lead"]["exact"]["5"] = [
        {"beat": 0, "pitch": 69, "duration": 8},
        {"beat": 2, "pitch": 72, "duration": 2},
    ]
    live = run_ok("song.diff", {"intent": changed, "originBeat": 4}, Host())
    offline = run_ok("song.diff", {"intent": changed, "originBeat": 4, "viewFile": view_path}, PoisonHost())
    assert offline["summary"] == live["summary"]
    assert [f["id"] for f in offline["findings"]] == [f["id"] for f in live["findings"]]
    missing = only(offline, "L2.Lead.5.missing[1]")
    assert missing["suggestion"] is None
    assert "placement was not read" in missing["suggestionNote"]
    duration = only(offline, "L2.Lead.5[0].duration")
    assert duration["suggestion"] is None
    assert "placement was not read" in duration["suggestionNote"]


def test_song_diff_from_view_file_handles_partial_clips_and_level_three_safely(tmp_path):
    partial_host = Host()
    partial_host.partial.add("Lead pre")
    _, partial_view = seen(partial_host, 2)
    partial_path = write_json(tmp_path / "partial-view.json", partial_view)
    partial_out = run_ok(
        "song.diff",
        {
            "intent": {"intent": 1, "notes": {"Lead": {"exact": {"5": [{"beat": 0, "pitch": 69, "duration": 16}]}}}},
            "originBeat": 4,
            "viewFile": partial_path,
        },
        PoisonHost(),
    )
    assert only(partial_out, "L2.Lead.5.notes")["kind"] == "unknown"

    mix_host = MixSnapshotHost()
    full_view = run_ok("song.view", {"level": 3, "originBeat": 4}, mix_host)
    full_path = write_json(tmp_path / "view-l3.json", full_view)
    mix_intent = {
        "intent": 1,
        "mix": {
            "Pad": {"sidechain": {"device": "Compressor+", "from": "Bass"}},
            "Lead": {
                "devices": [{"name": "Polymer"}, {"name": "Reverb"}],
                "automation": [
                    {
                        "parameter": {"device": "Polymer", "name": "Cutoff"},
                        "bars": "5-8",
                        "direction": "rise",
                        "range": [0.3, 0.85],
                    },
                    {
                        "parameter": {"device": "Polymer", "name": "Resonance"},
                        "bars": "5-8",
                        "direction": "rise",
                        "range": [0.1, 0.9],
                    },
                ],
            },
        },
    }
    out = run_ok("song.diff", {"intent": mix_intent, "originBeat": 4, "viewFile": full_path}, PoisonHost())
    assert only(out, "L3.Pad.sidechain")["suggestion"]["calls"][0]["method"] == "devices.sidechain.set"
    assert only(out, "L3.Lead.devices[1]")["suggestion"] is None
    cutoff = only(out, "L3.Lead.automation.Polymer.Cutoff.5-8")
    assert (cutoff["kind"], cutoff["reason"]) == ("unknown", "not_in_file")
    assert only(out, "L3.Lead.automation.Polymer.Resonance.5-8")["kind"] == "missing"

    windowed_view = run_ok("song.view", {"level": 3, "originBeat": 4, "tracks": ["Lead"]}, mix_host)
    windowed_path = write_json(tmp_path / "view-l3-lead.json", windowed_view)
    windowed_out = run_ok(
        "song.diff",
        {
            "intent": {"intent": 1, "mix": {"Pad": {"devices": [{"name": "Polysynth"}]}}},
            "originBeat": 4,
            "viewFile": windowed_path,
        },
        PoisonHost(),
    )
    assert (only(windowed_out, "L3.Pad.mix")["kind"], only(windowed_out, "L3.Pad.mix")["reason"]) == (
        "unknown",
        "not_in_file",
    )


def test_project_analyze_from_file_matches_live_host_offline(tmp_path):
    host = MixSnapshotHost()
    core_metrics = ["density", "phrases", "peak", "melody", "velocity", "roles"]
    basic_snap = write_json(tmp_path / "basic.json", snapshot_pages(host, page=3))
    live_core = run_ok("project.analyze", {"metrics": core_metrics, "originBeat": 4}, host)
    off_core = run_ok("project.analyze", {"metrics": core_metrics, "originBeat": 4, "file": basic_snap}, PoisonHost())
    assert off_core == live_core

    full_snap = write_json(
        tmp_path / "full.json",
        snapshot_pages(host, include=("mixer", "devices", "automation"), page=3),
    )
    live_all = run_ok("project.analyze", {"originBeat": 4}, host)
    off_all = run_ok("project.analyze", {"originBeat": 4, "file": full_snap}, PoisonHost())
    assert off_all == live_all


def test_project_analyze_file_missing_reads_reports_invalid_file(tmp_path):
    host = MixSnapshotHost()
    no_mixer = write_json(tmp_path / "no-mixer.json", snapshot_pages(host)[0])
    err = run_err("project.analyze", {"metrics": ["mixer"], "file": no_mixer}, PoisonHost())
    assert err["reason"] == "invalid_file"
    assert err["details"]["missing"][0]["method"] == "tracks.get"

    page = snapshot_pages(host)[0]
    page["reads"] = [e for e in page["reads"] if e["method"] != "notes.get"]
    no_notes = write_json(tmp_path / "no-notes.json", page)
    err_notes = run_err("project.analyze", {"metrics": ["density"], "file": no_notes}, PoisonHost())
    assert err_notes["reason"] == "invalid_file"
    assert err_notes["details"]["missing"][0]["method"] == "notes.get"


@pytest.mark.parametrize(
    ("method", "args", "match"),
    [
        ("song.view", {"file": "relative.json"}, "absolute"),
        ("song.diff", {"intent": {"intent": 1}, "file": "/a.json", "viewFile": "/b.json"}, "mutually exclusive"),
        ("song.diff", {"intent": {"intent": 1}, "viewFile": "relative.json"}, "absolute"),
        ("project.analyze", {"file": "/a.json", "midiPath": "/b.mid"}, "mutually exclusive"),
        ("project.analyze", {"file": "relative.json"}, "absolute"),
    ],
)
def test_offline_argument_validation_refuses_bad_inputs_before_host(method, args, match):
    with pytest.raises(ValueError, match=match):
        validate_call(method, args)
    err = run_err(method, args, PoisonHost())
    assert err["code"] == "invalid_params"


@pytest.mark.parametrize(
    "payload",
    [
        "not json{",
        "[]",
        "{}",
        '{"reads": [1]}',
        '{"reads": [{"method": "tracks.list"}]}',
        '{"reads": [{"method": "tracks.list", "result": {}, "error": {"reason": "x"}}]}',
        '{"reads": [{"method": "tracks.list", "error": {"message": "no reason"}}]}',
        '{"reads": [{"method": "tracks.list", "result": {"tracks": "nope"}}]}',
        '{"reads": []}',
    ],
)
def test_bad_project_read_files_fail_with_invalid_file_across_tools(tmp_path, payload):
    bad = tmp_path / "bad.json"
    bad.write_text(payload, encoding="utf-8")
    for method, extra in (
        ("song.view", {}),
        ("song.diff", {"intent": {"intent": 1}}),
        ("project.analyze", {"metrics": ["density"]}),
    ):
        err = run_err(method, {**extra, "file": str(bad)}, PoisonHost())
        assert err["code"] == "invalid_params"
        assert err["reason"] == "invalid_file"


def test_missing_snapshot_files_fail_with_invalid_file_across_tools(tmp_path):
    missing = str(tmp_path / "does-not-exist.json")
    for method, extra in (
        ("song.view", {"file": missing}),
        ("song.diff", {"intent": {"intent": 1}, "file": missing}),
        ("song.diff", {"intent": {"intent": 1}, "viewFile": missing}),
        ("project.analyze", {"metrics": ["density"], "file": missing}),
    ):
        err = run_err(method, extra, PoisonHost())
        assert err["code"] == "invalid_params"
        assert err["reason"] == "invalid_file"


def test_bad_view_files_fail_cleanly_without_host(tmp_path):
    _, view_l0 = seen(Host(), 0)
    _, view_l2 = seen(Host(), 2)
    l0_path = write_json(tmp_path / "l0.json", view_l0)
    l2_path = write_json(tmp_path / "l2.json", view_l2)

    low = run_err(
        "song.diff",
        {"intent": {"intent": 1, "bars": {"1": {"layers": ["Pad"]}}}, "viewFile": l0_path},
        PoisonHost(),
    )
    assert low["reason"] == "invalid_file"

    mismatch = run_err(
        "song.diff",
        {"intent": {"intent": 1}, "originBeat": 0, "viewFile": l0_path},
        PoisonHost(),
    )
    assert mismatch["reason"] == "invalid_params"

    missing_notes = dict(view_l2)
    missing_notes.pop("notes")
    missing_notes_path = write_json(tmp_path / "no-notes-key.json", missing_notes)
    err_key = run_err(
        "song.diff",
        {"intent": {"intent": 1, "notes": {"Lead": {"exact": {"5": []}}}}, "viewFile": missing_notes_path},
        PoisonHost(),
    )
    assert err_key["reason"] == "invalid_file"

    for name, bad_payload in (
        ("non-dict.json", [1]),
        ("bad-level.json", {**view_l0, "level": True}),
        ("bad-song.json", {**view_l0, "song": "nope"}),
        ("bad-origin.json", {**view_l0, "song": {**view_l0["song"], "originBeat": True}}),
        ("bad-source.json", {**view_l0, "source": {**view_l0["source"], "complete": "yes"}}),
        ("bad-tracks.json", {**view_l0, "tracks": [{"name": "Pad"}]}),
        ("project-read-instead.json", {"reads": []}),
    ):
        p = write_json(tmp_path / name, bad_payload)
        err = run_err("song.diff", {"intent": {"intent": 1}, "viewFile": p}, PoisonHost())
        assert err["reason"] == "invalid_file", name

    assert run_ok("song.diff", {"intent": {"intent": 1}, "viewFile": l2_path}, PoisonHost())["findings"] == []


def test_song_diff_view_file_fails_closed_on_windowed_bar_range(tmp_path):
    host = Host()
    middle_view = run_ok("song.view", {"level": 2, "originBeat": 4, "bars": "3-6"}, host)
    middle_path = write_json(tmp_path / "view-bars-3-6.json", middle_view)
    clamped_end_view = run_ok("song.view", {"level": 2, "originBeat": 4, "bars": "5-20"}, host)
    assert clamped_end_view["barRange"] == {"from": 5, "to": 8, "songBars": [1, 8], "clamped": True}
    clamped_end_path = write_json(tmp_path / "view-bars-5-20.json", clamped_end_view)
    start_edge_view = run_ok("song.view", {"level": 2, "originBeat": 4, "bars": "1-4"}, host)
    start_edge_path = write_json(tmp_path / "view-bars-1-4.json", start_edge_view)
    notes_intent = {
        "intent": 1,
        "bars": {"5-8": {"layers": ["Pad", "Bass", "Lead"]}},
        "notes": {"Lead": {"exact": {"5": [{"beat": 0, "pitch": 69, "duration": 16}]}}},
    }

    omitted = run_err("song.diff", {"intent": notes_intent, "originBeat": 4, "viewFile": middle_path}, PoisonHost())
    assert omitted["reason"] == "invalid_file"
    assert "3-6" in omitted["message"]
    assert "1-8" in omitted["message"]

    for outside in ("1-8", "2-6", "3-7"):
        err = run_err(
            "song.diff",
            {"intent": notes_intent, "originBeat": 4, "bars": outside, "viewFile": middle_path},
            PoisonHost(),
        )
        assert err["reason"] == "invalid_file", outside

    for inside in ("3-6", "4-5", "3"):
        ok = run_ok(
            "song.diff",
            {"intent": notes_intent, "originBeat": 4, "bars": inside, "viewFile": middle_path},
            PoisonHost(),
        )
        assert ok["summary"]["viewHash"] == middle_view["source"]["viewHash"]

    for edge_ok in ("5-8", "5-9", "5-20"):
        ok = run_ok(
            "song.diff",
            {"intent": notes_intent, "originBeat": 4, "bars": edge_ok, "viewFile": clamped_end_path},
            PoisonHost(),
        )
        assert ok["summary"]["viewHash"] == clamped_end_view["source"]["viewHash"]
    assert (
        run_err(
            "song.diff",
            {"intent": notes_intent, "originBeat": 4, "bars": "4-8", "viewFile": clamped_end_path},
            PoisonHost(),
        )["reason"]
        == "invalid_file"
    )

    start_ok = run_ok(
        "song.diff",
        {"intent": notes_intent, "originBeat": 4, "bars": {"from": 0, "to": 4}, "viewFile": start_edge_path},
        PoisonHost(),
    )
    assert start_ok["summary"]["viewHash"] == start_edge_view["source"]["viewHash"]
    assert (
        run_err(
            "song.diff",
            {"intent": notes_intent, "originBeat": 4, "bars": "1-5", "viewFile": start_edge_path},
            PoisonHost(),
        )["reason"]
        == "invalid_file"
    )

    l0_only = run_ok(
        "song.diff",
        {"intent": {"intent": 1, "song": {"bpm": 150}}, "originBeat": 4, "viewFile": middle_path},
        PoisonHost(),
    )
    assert l0_only["findings"] == []

    for name, bad_range in (
        ("bad-range-type.json", "5-8"),
        ("bad-range-bool.json", {"from": True, "to": 8, "songBars": [1, 8]}),
        ("bad-range-songbars.json", {"from": 5, "to": 8, "songBars": [1]}),
        ("bad-range-inverted.json", {"from": 6, "to": 5, "songBars": [1, 8]}),
        ("bad-range-songbars-inverted.json", {"from": 5, "to": 8, "songBars": [8, 1]}),
        ("bad-range-below-song.json", {"from": 0, "to": 8, "songBars": [1, 8]}),
        ("bad-range-above-song.json", {"from": 5, "to": 9, "songBars": [1, 8]}),
    ):
        bad_path = write_json(tmp_path / name, {**clamped_end_view, "barRange": bad_range})
        err = run_err(
            "song.diff",
            {"intent": notes_intent, "originBeat": 4, "bars": "5-8", "viewFile": bad_path},
            PoisonHost(),
        )
        assert err["reason"] == "invalid_file", name

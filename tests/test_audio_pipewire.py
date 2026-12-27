"""audio.* against synthetic WAVs and a fake PipeWire (no real subprocess, no Bitwig)."""

import asyncio
import concurrent.futures
import errno
import io
import math
import os
import re
import struct
import subprocess
import sys
import threading
import wave
from pathlib import Path
from typing import Any

import pytest
from fakes import (
    NODES,
    RATE,
    SINK_LINKS,
    FakeBridge,
    FakeProc,
    FakePW,
    notes,
    overlapping,
    parse_arguments,
    spawn_dead,
    track_ref,
    write_wav,
)
from fakes import (
    execute_cli as execute,
)

from bitwig_agent.audio import analysis, checks, live, offline, pipewire, source
from bitwig_agent.core import composed
from bitwig_agent.errors import BridgeError, HostChanged, bridge_error, unknown_result
from bitwig_agent.protocol import CLIENT_SIDE, TOOLS, validate_call
from bitwig_agent.protocol.base import leaf_rule_holds

REAL_RUN = pipewire.run


def run_analyze(path, **args):
    params, _ = validate_call("audio.analyze", {"path": str(path), **args})
    return asyncio.run(offline.analyze(params))


def test_level_reports_peak_rms_and_silence(tmp_path):
    p = tmp_path / "a.wav"
    write_wav(p, [0.5 * math.sin(2 * math.pi * 440 * i / RATE) if i < RATE else 0.0 for i in range(2 * RATE)])
    r = run_analyze(p, mode="level")
    assert r["peak"] == pytest.approx(0.5, abs=0.01)
    assert r["rms"] == pytest.approx(0.5 / 2, abs=0.01)  # sine rms over half the file
    assert 0.4 < r["silenceRatio"] < 0.6
    assert r["clipping"] is False
    assert r["windows"][0]["t"] == 0
    assert r["windows"][-1]["rms"] == 0


def test_level_flags_clipping_and_tolerates_streamed_header(tmp_path):
    p = tmp_path / "c.wav"
    write_wav(p, [1.0, -1.0] * 4800, header_zero=True)
    r = run_analyze(p, mode="level")
    assert r["clipping"] is True
    assert r["durationSeconds"] == pytest.approx(0.2, abs=0.001)


def test_level_beat_windows_and_reference_delta(tmp_path):
    beat = RATE // 2  # 120 bpm
    tone = [0.5 * math.sin(2 * math.pi * 440 * i / RATE) for i in range(4 * beat)]
    ref, ducked = tmp_path / "ref.wav", tmp_path / "ducked.wav"
    write_wav(ref, tone)
    write_wav(ducked, [v * (0.25 if i // beat % 2 == 0 else 1.0) for i, v in enumerate(tone)])
    r = run_analyze(ducked, mode="level", bpm=120, windowBeats=1, reference=str(ref))
    assert r["windowBeats"] == 1
    assert [w["beat"] for w in r["windows"]] == [0, 1, 2, 3]
    assert [w["deltaDb"] for w in r["windows"]] == pytest.approx([-12.04, 0, -12.04, 0], abs=0.05)
    assert r["summary"] == pytest.approx({"meanDeltaDb": -6.02, "minDeltaDb": -12.04, "maxDeltaDb": 0}, abs=0.05)
    skipped = run_analyze(ducked, mode="level", bpm=120, windowBeats=2, reference=str(ref), skipSeconds=0.5)
    assert [w["beat"] for w in skipped["windows"]] == [1, 3]
    assert skipped["windows"][0]["deltaDb"] == pytest.approx(10 * math.log10((1 + 0.25**2) / 2), abs=0.05)
    bands = run_analyze(ducked, mode="bands", bpm=120, windowBeats=1)
    assert [w["beat"] for w in bands["windows"]] == [0, 1, 2, 3]


@pytest.mark.parametrize(
    "args",
    [
        {"mode": "level", "windowBeats": 1},
        {"mode": "level", "bpm": 120, "windowBeats": 1, "windowSeconds": 0.5},
        {"mode": "onsets", "bpm": 120, "windowBeats": 1},
        {"mode": "bands", "reference": "/tmp/r.wav"},
    ],
)
def test_window_beats_and_reference_rules(args):
    with pytest.raises(ValueError, match=r"(windowBeats|reference) applies"):
        validate_call("audio.analyze", {"path": "/tmp/a.wav", **args})


def test_onsets_and_skip(tmp_path):
    p = tmp_path / "o.wav"
    write_wav(p, notes([60] * 4))
    r = run_analyze(p, mode="onsets")
    assert r["count"] == 4
    assert all(abs(t - (0.1 + 0.125 * i)) < 0.012 for i, t in enumerate(r["onsets"]))
    skipped = run_analyze(p, mode="onsets", skipSeconds=0.3)
    assert skipped["count"] == 2
    assert skipped["onsets"][0] > 0.3


def test_silent_file_reports_silent(tmp_path):
    p = tmp_path / "s.wav"
    write_wav(p, [0.0] * RATE)
    assert run_analyze(p, mode="onsets")["silent"] is True


def test_mono_pitch_summary_and_grid(tmp_path):
    seq = [57, 59, 60, 72, 71, 57, 57, 64]
    p = tmp_path / "m.wav"
    write_wav(p, notes(seq, step=0.125))
    r = run_analyze(p, mode="mono_pitch", bpm=120)
    assert [round(n["midi"]) for n in r["notes"]] == seq
    assert all(abs(n["midi"] - round(n["midi"])) < 0.1 for n in r["notes"])
    s = r["summary"]
    assert s["range"] == {"min": 57, "max": 72, "semitones": 15}
    assert s["intervals"] == [2, 1, 12, -1, -14, 0, 7]
    assert s["leaps"] == 3
    assert s["pitchClassNames"][0] == "C"
    assert s["stepwiseRatio"] == pytest.approx(4 / 7, abs=0.01)
    assert r["grid"]["positions16"] == [1, 2, 3, 4, 5, 6, 7, 8]


def test_step_grid_circular_median_across_wrap_boundary():
    jittered = analysis._step_grid([(t, 60.0) for t in (0.001, 0.499, 1.001, 1.499)], 120.0)
    assert jittered["positions16"] == [0, 4, 8, 12]
    assert jittered["onBeatRatio"] == 1.0
    assert jittered["offsetSeconds"] == 0.0

    early = analysis._step_grid([(t, 60.0) for t in (0.498, 0.998, 1.498, 1.998, 2.498)], 120.0)
    assert early["positions16"] == [4, 8, 12, 0, 4]
    assert early["onBeatRatio"] == 1.0
    assert early["offsetSeconds"] == -0.002

    half = analysis._step_grid([(0.0625, 60.0), (0.5625, 60.0)], 120.0)
    assert half["offsetSeconds"] == 0.0625
    assert half["positions16"] == [0, 4]
    assert half["onBeatRatio"] == 1.0


def test_probe_means(tmp_path):
    p = tmp_path / "p.wav"
    write_wav(p, [0.5] * (RATE // 5) + [-0.25] * (RATE // 5))
    r = run_analyze(p, mode="probe")
    assert r["count"] == 40
    assert r["means"][0] == 0.5
    assert r["means"][-1] == -0.25
    assert r["max"] == 0.5
    assert r["min"] == -0.25
    assert run_analyze(p, mode="probe", skipSeconds=0.2)["means"][0] == -0.25


def test_analyze_errors(tmp_path):
    bad = tmp_path / "x.wav"
    bad.write_bytes(b"nope")
    with pytest.raises(BridgeError) as e:
        run_analyze(bad, mode="level")
    assert e.value.error["reason"] == "invalid_params"
    with pytest.raises(BridgeError):
        run_analyze(tmp_path / "missing.wav", mode="level")
    with pytest.raises(ValueError, match=re.escape("1 validation error for AudioAnalyzeArgs")):
        validate_call("audio.analyze", {"path": "relative.wav", "mode": "level"})
    with pytest.raises(ValueError, match=re.escape("1 validation error for AudioAnalyzeArgs")):
        validate_call("audio.analyze", {"path": "/tmp/a.m4a", "mode": "level"})


@pytest.fixture
def pw(tmp_path, monkeypatch):
    fake = FakePW(
        {("Bitwig Studio:out1", "alsa_output.pci:playback_FL"), ("Bitwig Studio:out2", "alsa_output.pci:playback_FR")}
    )
    monkeypatch.setattr(pipewire, "run", fake.run)
    monkeypatch.setattr(live, "platform", "linux")
    monkeypatch.setattr(pipewire, "check_tools", lambda: None)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    return fake


def route(mode):
    return asyncio.run(live.route(None, *validate_call("audio.route", {"mode": mode})))


def test_silent_then_restore_relinks_exactly(pw):
    original = set(pw.links)
    r = route("silent")
    assert r["silent"]
    assert r["sinkCreated"]
    assert pw.links == SINK_LINKS
    assert pipewire.state_path().exists()
    again = route("silent")  # idempotent: no second sink, previous targets kept
    assert again["sinkCreated"] is False
    assert pw.links == SINK_LINKS
    assert route("status")["silent"] is True
    r = route("restore")
    assert pw.links == original
    assert r["silent"] is False
    assert r["sinkRemoved"] is True
    assert not pw.sink
    assert ["pactl", "unload-module", "42"] in pw.calls
    assert not pipewire.state_path().exists()
    assert route("restore")["restored"] == []


def unloads(pw):
    return [c for c in pw.calls if c[:2] == ["pactl", "unload-module"]]


def test_restore_keeps_a_sink_that_existed_before_silent(pw):
    pw.sink = True
    assert route("silent")["sinkCreated"] is False
    r = route("restore")
    assert r["outcome"] == "applied"
    assert r["sinkRemoved"] is False
    assert pw.sink
    assert not unloads(pw)


def test_restore_keeps_a_sink_whose_saved_index_now_names_another_module(pw):
    route("silent")
    pw.module = 7  # PipeWire restarted and the index was reused; bwtest now has another index
    r = route("restore")
    assert r["outcome"] == "applied"
    assert r["sinkRemoved"] is False
    assert pw.sink
    assert not unloads(pw)


def test_restore_keeps_a_sink_another_client_still_links_to_and_retries_later(pw):
    route("silent")
    pw.links.add(("bwtest:monitor_FL", "recorder:input_FL"))
    r = route("restore")
    assert r["outcome"] == "applied"
    assert r["sinkRemoved"] is False
    assert pw.sink
    assert not unloads(pw)
    assert pipewire.load_state() == {}
    assert pipewire.load_sink_module() == 42  # kept, so a later restore can retry
    assert route("status")["savedSinkModule"] == 42
    pw.links.discard(("bwtest:monitor_FL", "recorder:input_FL"))
    again = route("restore")  # nothing saved to relink: only the pending sink is retried
    assert again["outcome"] == "applied"
    assert again["sinkRemoved"] is True
    assert again["restored"] == []
    assert not pw.sink
    assert not pipewire.state_path().exists()


def test_pending_sink_still_in_use_leaves_restore_already_matched(pw):
    route("silent")
    pw.links.add(("bwtest:monitor_FL", "recorder:input_FL"))
    route("restore")
    again = route("restore")
    assert again["outcome"] == "already_matched"
    assert again["sinkRemoved"] is False
    assert pipewire.load_sink_module() == 42


def test_pending_index_is_dropped_once_it_no_longer_names_the_sink(pw):
    route("silent")
    pw.links.add(("bwtest:monitor_FL", "recorder:input_FL"))
    route("restore")
    pw.links.discard(("bwtest:monitor_FL", "recorder:input_FL"))
    pw.module = 7  # PipeWire restarted: index 42 is no longer the bwtest null sink
    again = route("restore")
    assert again["outcome"] == "already_matched"
    assert again["sinkRemoved"] is False
    assert not unloads(pw)
    assert not pipewire.state_path().exists()


def test_silent_after_a_kept_sink_keeps_its_index(pw):
    route("silent")
    pw.links.add(("bwtest:monitor_FL", "recorder:input_FL"))
    route("restore")
    pw.links.discard(("bwtest:monitor_FL", "recorder:input_FL"))
    assert route("silent")["sinkCreated"] is False
    assert pipewire.load_sink_module() == 42
    assert route("restore")["sinkRemoved"] is True
    assert not pw.sink


def test_failed_unload_keeps_the_index_and_leaves_the_restore_applied(pw, monkeypatch):
    original = set(pw.links)
    route("silent")
    real = pw.run

    def run(args, timeout=5.0):
        return (1, "", "boom") if args[:2] == ["pactl", "unload-module"] else real(args, timeout)

    monkeypatch.setattr(pipewire, "run", run)
    r = route("restore")
    assert r["outcome"] == "applied"
    assert r["sinkRemoved"] is False
    assert pw.links == original
    assert pipewire.load_state() == {}
    assert pipewire.load_sink_module() == 42


def test_timed_out_sink_check_keeps_the_index_and_leaves_the_restore_applied(pw, monkeypatch):
    route("silent")
    real = pw.run

    def run(args, timeout=5.0):
        if args[:4] == ["pactl", "list", "short", "modules"]:
            raise bridge_error("deadline", "pactl did not finish within 5s")
        return real(args, timeout)

    monkeypatch.setattr(pipewire, "run", run)
    r = route("restore")
    assert r["outcome"] == "applied"
    assert r["sinkRemoved"] is False
    assert pw.sink
    assert pipewire.load_sink_module() == 42


@pytest.mark.parametrize("failing", [["pactl", "list", "short", "modules"], ["pactl", "list", "short", "sinks"]])
def test_failed_listing_is_never_a_confirmed_removal(pw, monkeypatch, failing):
    route("silent")
    real = pw.run
    unloaded = []

    def run(args, timeout=5.0):
        if args[:2] == ["pactl", "unload-module"]:
            unloaded.append(args)
        if args[: len(failing)] == failing and (failing[-1] == "modules" or unloaded):
            return 1, "", "Connection failure"
        return real(args, timeout)

    monkeypatch.setattr(pipewire, "run", run)
    r = route("restore")
    assert r["outcome"] == "applied"
    assert r["sinkRemoved"] is False
    assert pipewire.load_sink_module() == 42
    monkeypatch.setattr(pipewire, "run", real)
    again = route("restore")  # the listing works again: a sink already unloaded is ABSENT, a loaded one goes now
    assert again["sinkRemoved"] is (failing[-1] == "modules")
    assert not pw.sink
    assert not pipewire.state_path().exists()


def test_silent_twice_keeps_the_created_sink_index(pw):
    route("silent")
    route("silent")
    assert pipewire.load_sink_module() == 42
    assert route("restore")["sinkRemoved"] is True


def test_other_applications_are_never_touched(pw):
    route("silent")
    route("restore")
    touched = [c for c in pw.calls if c[0] == "pw-link" and c[1] not in {"-l", "-o"}]
    assert touched
    assert all(any(p.startswith("Bitwig Studio:") for p in c) for c in touched)


@pytest.fixture
def graph(pw):
    pw.links = set(SINK_LINKS)
    return pw


def seed(raw):
    path = pipewire.state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(raw, encoding="utf-8")
    return path


def no_changes(graph):
    assert graph.links == SINK_LINKS
    assert all(call in (["pw-link", "-l"], ["pw-link", "-o"]) for call in graph.calls)


@pytest.mark.parametrize("mode", ["silent", "restore"])
@pytest.mark.parametrize(
    "raw",
    [
        "broken",
        '{"previous":{"Bitwig Studio:out1":["left:input"],"Other App:out1":["speaker:input"]}}',
        '{"previous":{"Bitwig Studio:out1":"speaker:left"}}',
        '{"previous":{"Bitwig Studio:out1":[null]}}',
        '{"previous":{"Bitwig Studio:out1":[]}}',
        '{"previous":{"Bitwig Studio:out2":["bwtest:playback_FR"]}}',
        '{"previous":{"Bitwig Studio:out1":["--output:input"]}}',
        '{"previous":{"Bitwig Studio:out2":["bad\\nname:input"]}}',
        '{"previous":{"Bitwig Studio:out1":["a:b"],"Bitwig Studio:out1":["b:c"]}}',
        '{"previous":[]}',
        "[]",
        '{"sinkModule":42}',
        '{"previous":{"Bitwig Studio:out1":["speaker:left"]},"sinkModule":"42"}',
        '{"previous":{"Bitwig Studio:out1":["speaker:left"]},"sinkModule":true}',
        '{"previous":{"Bitwig Studio:out1":["speaker:left"]},"sinkModule":-1}',
    ],
)
def test_invalid_saved_routes_are_preserved_without_relinking(graph, raw, mode):
    path = seed(raw)
    with pytest.raises(BridgeError) as exc:
        route(mode)
    assert exc.value.error["reason"] == "unsafe_state"
    no_changes(graph)
    assert path.read_text(encoding="utf-8") == raw


@pytest.mark.parametrize("mode", ["silent", "restore"])
@pytest.mark.parametrize("extra", ["Bitwig Studio:out2\n", "Bitwig Studio:out1\nBitwig Studio:out2\n"])
def test_duplicate_outputs_rejected_before_saving_or_changing_any_link(graph, mode, extra):
    raw = '{"previous":{"Bitwig Studio:out1":["speaker:in"]}}'
    path = seed(raw)
    graph.extra_outputs = extra
    with pytest.raises(BridgeError) as exc:
        route(mode)
    assert exc.value.error["reason"] == "not_isolated"
    no_changes(graph)
    assert path.read_text(encoding="utf-8") == raw


@pytest.mark.parametrize("audible", [True, False])
def test_duplicate_capture_refusal_precedes_recorder_and_transport(graph, monkeypatch, tmp_path, audible):
    graph.extra_outputs = "Bitwig Studio:out1\n"
    monkeypatch.setattr(pipewire, "spawn", lambda *_: pytest.fail("recording started"))
    host = FakeBridge()
    params, timeout = validate_call(
        "audio.capture", {"seconds": 1, "outPath": str(tmp_path / "take.wav"), "allowAudible": audible}
    )
    with pytest.raises(BridgeError) as exc:
        asyncio.run(composed.run("audio.capture", host, params, timeout))
    assert exc.value.error["reason"] == "not_isolated"
    assert host.calls == [("status", {})]
    no_changes(graph)


def test_silent_never_saves_a_route_restore_would_reject(pw):
    pw.links = {("Bitwig Studio:out1", "-monitor:in"), ("Bitwig Studio:out2", "monitor:right")}
    before = set(pw.links)
    with pytest.raises(BridgeError) as exc:
        route("silent")
    assert exc.value.error["reason"] == "unsafe_state"
    assert pw.links == before
    assert not pw.sink
    assert not pipewire.state_path().exists()
    assert all(call in (["pw-link", "-l"], ["pw-link", "-o"]) for call in pw.calls)


def test_legacy_route_allows_multiple_valid_targets(graph):
    previous = {
        "Bitwig Studio:out1": ["my interface:playback_FL", "headphones:left"],
        "Bitwig Studio:out2": ["my interface:playback_FR"],
    }
    pipewire.save_state(previous)
    path = pipewire.state_path()
    result = route("restore")
    assert result["outcome"] == "applied"
    assert result["sinkRemoved"] is False  # a route saved without sinkModule (0.8.0 and earlier) unloads nothing
    assert graph.links == {(source, target) for source, targets in previous.items() for target in targets}
    assert not path.exists()


def test_silent_without_bitwig_links_fails(pw):
    pw.links.clear()
    with pytest.raises(BridgeError) as e:
        route("silent")
    assert e.value.error["reason"] == "not_ready"


def test_unsupported_platform(monkeypatch):
    monkeypatch.setattr(live, "platform", "win32")
    with pytest.raises(BridgeError) as e:
        route("status")
    assert e.value.error["reason"] == "unsupported_platform"


def capture(tmp_path, monkeypatch, playing=(), solo=None, **extra):
    spawned = []
    NODES.clear()

    def spawn(args):
        spawned.append(args)
        NODES.append(args[2].split("node.name=")[1].split()[0])
        return FakeProc(args[-1])

    async def no_sleep(_):
        return None

    monkeypatch.setattr(pipewire, "spawn", spawn)
    monkeypatch.setattr(live, "sleep", no_sleep)
    params, timeout = validate_call("audio.capture", {"seconds": 1, "outPath": str(tmp_path / "out.wav"), **extra})
    return FakeBridge(playing, solo=solo), spawned, params, timeout


def test_capture_requires_silent_route(tmp_path, monkeypatch, pw):
    bridge, spawned, params, timeout = capture(tmp_path, monkeypatch)
    with pytest.raises(BridgeError) as e:
        asyncio.run(composed.run("audio.capture", bridge, params, timeout))
    assert e.value.error["reason"] == "not_isolated"
    assert not spawned
    assert not bridge.calls


def test_capture_from_start_orders_transport_and_reports_levels(tmp_path, monkeypatch, pw):
    route("silent")
    bridge, spawned, params, timeout = capture(tmp_path, monkeypatch)
    result = asyncio.run(composed.run("audio.capture", bridge, params, timeout))
    assert spawned[0][0] == "pw-record"
    assert "node.autoconnect=false" in spawned[0][2]
    assert pipewire.is_capture_node(spawned[0][2].split("node.name=")[1].split()[0])
    assert "bwtest.monitor" not in spawned[0]
    assert "@DEFAULT_MONITOR@" not in spawned[0]
    assert result["source"]["ports"] == ["Bitwig Studio:out1", "Bitwig Studio:out2"]
    assert result["verification"] == "file_readback"
    assert leaf_rule_holds(result)
    assert bridge.calls == [
        ("status", {}),
        ("context.get", {}),
        ("transport.set", {"playing": False}),
        ("transport.set", {"position": 0}),
        ("transport.set", {"playing": True}),
        ("transport.set", {"playing": False}),
    ]
    assert result["peak"] > 0.5
    assert result["clipping"] is False
    assert result["silent"] is False
    assert result["durationSeconds"] == pytest.approx(1.0, abs=0.01)


def test_capture_overwrite_rules_and_no_transport(tmp_path, monkeypatch, pw):
    route("silent")
    (tmp_path / "out.wav").write_bytes(b"x")
    bridge, _spawned, params, timeout = capture(tmp_path, monkeypatch)
    with pytest.raises(BridgeError) as e:
        asyncio.run(composed.run("audio.capture", bridge, params, timeout))
    assert e.value.error["reason"] == "target_exists"
    bridge, _spawned, params, timeout = capture(tmp_path, monkeypatch, overwrite=True, fromStart=False)
    asyncio.run(composed.run("audio.capture", bridge, params, timeout))
    assert [m for m, _ in bridge.calls] == ["status", "context.get"]


def test_capture_allow_audible_records_bitwig_ports_not_the_default_monitor(tmp_path, monkeypatch, pw):
    bridge, spawned, params, timeout = capture(tmp_path, monkeypatch, allowAudible=True)
    before = set(pw.links)
    result = asyncio.run(composed.run("audio.capture", bridge, params, timeout))
    assert result["audible"] is True
    assert "@DEFAULT_MONITOR@" not in spawned[0]
    node = result["source"]["node"]
    assert ["pw-link", "Bitwig Studio:out1", f"{node}:input_FL"] in pw.calls
    assert ["pw-link", "Bitwig Studio:out2", f"{node}:input_FR"] in pw.calls
    assert pw.links == before  # exactly the links it created are gone, nothing else changed
    assert [c for c in pw.calls if c[:2] == ["pw-link", "-d"]] == [
        ["pw-link", "-d", "Bitwig Studio:out1", f"{node}:input_FL"],
        ["pw-link", "-d", "Bitwig Studio:out2", f"{node}:input_FR"],
    ]


def test_capture_unlinks_its_own_links_when_it_fails(tmp_path, monkeypatch, pw):
    route("silent")
    bridge, _spawned, params, timeout = capture(tmp_path, monkeypatch)
    before = set(pw.links)

    async def broken(method, params, timeout_ms=5000, _call=bridge.call):
        if method == "transport.set" and params.get("position") == 0:
            return unknown_result("deadline", "x")
        return await _call(method, params, timeout_ms)

    bridge.call = broken
    with pytest.raises(HostChanged) as e:
        asyncio.run(composed.run("audio.capture", bridge, params, timeout))
    assert e.value.result["reason"] == "deadline"
    assert pw.links == before


def test_capture_needs_bitwig_output_ports(tmp_path, monkeypatch, pw):
    route("silent")
    bridge, spawned, params, timeout = capture(tmp_path, monkeypatch)
    monkeypatch.setattr(
        pipewire, "bitwig_outputs", lambda: (_ for _ in ()).throw(pipewire.bridge_error("not_ready", "x"))
    )
    with pytest.raises(BridgeError) as e:
        asyncio.run(composed.run("audio.capture", bridge, params, timeout))
    assert e.value.error["reason"] == "not_ready"
    assert not spawned


def test_capture_reports_other_playing_tracks(tmp_path, monkeypatch, pw):
    route("silent")
    bridge, _, params, timeout = capture(tmp_path, monkeypatch, playing=[("a", "Kick"), ("b", "Pad")])
    result = asyncio.run(composed.run("audio.capture", bridge, params, timeout))
    assert result["otherTracksPlaying"] == ["Kick", "Pad"]
    assert "in the recording" in result["warnings"][0]
    # one playing launcher clip is in the recording too (observed natively: a clip on another track mixed in)
    bridge, _, params, timeout = capture(tmp_path, monkeypatch, playing=[("a", "Kick")], overwrite=True)
    result = asyncio.run(composed.run("audio.capture", bridge, params, timeout))
    assert result["otherTracksPlaying"] == ["Kick"]
    assert "Kick" in result["warnings"][0]
    bridge, _, params, timeout = capture(tmp_path, monkeypatch, overwrite=True)
    result = asyncio.run(composed.run("audio.capture", bridge, params, timeout))
    assert result["otherTracksPlaying"] == []
    assert "warnings" not in result


PAD = "00000000-0000-0000-0000-00000000000b"


def capture_solo_with_pad(tmp_path, monkeypatch, solo, **extra):
    return capture(
        tmp_path,
        monkeypatch,
        playing=[(solo, "Kick"), (PAD, "Pad")],
        solo={solo: False, PAD: False},
        soloTrack=track_ref(solo),
        **extra,
    )


def test_capture_solo_track_refuses_while_others_play(tmp_path, monkeypatch, pw):
    route("silent")
    solo = "00000000-0000-0000-0000-000000000001"
    bridge, spawned, params, timeout = capture_solo_with_pad(tmp_path, monkeypatch, solo)
    with pytest.raises(BridgeError) as e:
        asyncio.run(composed.run("audio.capture", bridge, params, timeout))
    assert e.value.error["reason"] == "not_isolated"
    assert not spawned
    assert e.value.error["details"]["otherTracksPlaying"] == ["Pad"]
    assert not [m for m, _ in bridge.calls if m == "tracks.set"]
    # the solo track needs no playing launcher clip (a Poly Grid sounds without one)
    bridge, spawned, params, timeout = capture(tmp_path, monkeypatch, solo={solo: False}, soloTrack=track_ref(solo))
    result = asyncio.run(composed.run("audio.capture", bridge, params, timeout))
    assert result["otherTracksPlaying"] == []
    assert "warnings" not in result
    assert spawned


def test_capture_solo_really_solos_and_restores(tmp_path, monkeypatch, pw):
    route("silent")
    solo = "00000000-0000-0000-0000-000000000001"
    states = {solo: False, "b": True, "c": False}
    bridge, _spawned, params, timeout = capture(tmp_path, monkeypatch, solo=states, soloTrack=track_ref(solo))
    seen = []
    inner = bridge.call

    async def spy(method, p, t=5000):
        out = await inner(method, p, t)
        if method == "transport.set" and p.get("playing") is True:
            seen.append(dict(bridge.solo))  # state while recording
        return out

    bridge.call = spy
    result = asyncio.run(composed.run("audio.capture", bridge, params, timeout))
    assert seen == [{solo: True, "b": False, "c": False}]
    assert bridge.solo == states  # restored
    assert result["soloed"] == track_ref(solo)
    assert result["previousSolo"] == [track_ref("b")]
    assert result["unsoloed"] == [track_ref("b")]
    assert result["restored"] == [
        {"ref": track_ref("b"), "solo": True},
        {"ref": track_ref(solo), "solo": False},
    ]
    assert "restoreFailed" not in result


def test_capture_solo_restores_on_failure_and_reports_restore_errors(tmp_path, monkeypatch, pw):
    route("silent")
    solo = "00000000-0000-0000-0000-000000000001"
    states = {solo: False, "b": True}
    bridge, _spawned, params, timeout = capture(tmp_path, monkeypatch, solo=states, soloTrack=track_ref(solo))
    inner = bridge.call

    async def broken(method, p, t=5000):
        if method == "transport.set" and p.get("position") == 0:
            raise bridge_error("host_refused", "x")
        return await inner(method, p, t)

    bridge.call = broken
    with pytest.raises(HostChanged) as changed:
        asyncio.run(composed.run("audio.capture", bridge, params, timeout))
    result = changed.value.result
    assert (result["outcome"], result["reason"], result["transportStopped"]) == ("not_applied", "host_refused", True)
    assert bridge.solo == states
    bridge, _spawned, params, timeout = capture(
        tmp_path, monkeypatch, solo=states, soloTrack=track_ref(solo), overwrite=True
    )
    bridge.fail_set = solo  # restoring the target (solo off) fails
    result = asyncio.run(composed.run("audio.capture", bridge, params, timeout))
    assert result["restoreFailed"][0]["ref"] == track_ref(solo)
    assert (result["outcome"], result["reason"]) == ("unknown", "job_failed")


def test_capture_solo_refuses_unreadable_or_unknown_tracks(tmp_path, monkeypatch, pw):
    route("silent")
    solo = "00000000-0000-0000-0000-000000000001"
    bridge, spawned, params, timeout = capture(tmp_path, monkeypatch, solo={"b": False}, soloTrack=track_ref(solo))
    with pytest.raises(BridgeError) as e:
        asyncio.run(composed.run("audio.capture", bridge, params, timeout))
    assert e.value.error["reason"] == "target_not_found"
    assert not spawned
    bridge, spawned, params, timeout = capture(tmp_path, monkeypatch, solo={solo: None}, soloTrack=track_ref(solo))
    with pytest.raises(BridgeError) as e:
        asyncio.run(composed.run("audio.capture", bridge, params, timeout))
    assert e.value.error["reason"] == "not_ready"
    assert not spawned


def test_capture_stop_others_stops_then_records(tmp_path, monkeypatch, pw):
    route("silent")
    solo = "00000000-0000-0000-0000-000000000001"
    bridge, spawned, params, timeout = capture_solo_with_pad(tmp_path, monkeypatch, solo, stopOthers=True)
    result = asyncio.run(composed.run("audio.capture", bridge, params, timeout))
    stops = [params for method, params in bridge.calls if method == "launcher.stop"]
    assert stops == [{"target": track_ref(PAD, "Pad")}]
    for params in stops:
        validate_call("launcher.stop", params)  # the real method schema, not the fake bridge
    assert result["stoppedTracks"] == ["Pad"]
    assert result["otherTracksPlaying"] == []
    assert spawned


WRITES = ("launcher.stop", "tracks.set", "transport.set")


def test_capture_resolves_the_solo_target_before_stopping_anything(tmp_path, monkeypatch, pw):
    route("silent")
    bridge, spawned, params, timeout = capture(
        tmp_path,
        monkeypatch,
        playing=[("b", "Pad")],
        solo={"b": False},
        soloTrack=track_ref("00000000-0000-0000-0000-00000000000f"),
        stopOthers=True,
    )
    with pytest.raises(BridgeError) as e:
        asyncio.run(composed.run("audio.capture", bridge, params, timeout))
    assert e.value.error["reason"] == "target_not_found"
    assert not [c for c in bridge.calls if c[0] in WRITES], "an error means no host write happened"
    assert not spawned


def test_a_refusal_after_stopping_tracks_is_a_result_naming_them(tmp_path, monkeypatch, pw):
    route("silent")
    solo = "00000000-0000-0000-0000-000000000001"
    bridge, _spawned, params, timeout = capture_solo_with_pad(tmp_path, monkeypatch, solo, stopOthers=True)
    monkeypatch.setattr(pipewire, "spawn", spawn_dead)
    with pytest.raises(HostChanged) as changed:
        asyncio.run(composed.run("audio.capture", bridge, params, timeout))
    result = changed.value.result
    assert (result["outcome"], result["reason"]) == ("not_applied", "job_failed")
    assert result["stoppedTracks"] == ["Pad"]
    assert result["transportStopped"] is False


def test_a_refusal_after_a_failed_solo_restore_is_an_unknown_result(tmp_path, monkeypatch, pw):
    route("silent")
    solo = "00000000-0000-0000-0000-000000000001"
    bridge, _spawned, params, timeout = capture(
        tmp_path, monkeypatch, solo={solo: False, "b": True}, soloTrack=track_ref(solo)
    )
    monkeypatch.setattr(pipewire, "spawn", spawn_dead)
    bridge.fail_set = solo  # putting the target's solo back fails
    with pytest.raises(HostChanged) as changed:
        asyncio.run(composed.run("audio.capture", bridge, params, timeout))
    result = changed.value.result
    assert (result["outcome"], result["reason"]) == ("unknown", "job_failed")
    assert result["restoreFailed"][0]["ref"] == track_ref(solo)
    assert "tracks.set" in result["next"]


def test_capture_validation():
    for bad in (
        {"seconds": 0.1, "outPath": "/tmp/a.wav"},
        {"seconds": 1801, "outPath": "/tmp/a.wav"},
        {"seconds": 1, "outPath": "a.wav"},
        {"seconds": 1, "outPath": "/tmp/a.flac"},
    ):
        with pytest.raises(ValueError, match=re.escape("1 validation error for AudioCaptureArgs")):
            validate_call("audio.capture", bad)


def test_cli_and_catalog_expose_tools():

    assert {"audio.route", "audio.capture", "audio.analyze"} <= CLIENT_SIDE <= set(TOOLS)
    params, _ = parse_arguments("audio.capture", ["--seconds=2", "--outPath=/tmp/x.wav", "--fromStart=false"])
    assert params == {"seconds": 2.0, "outPath": "/tmp/x.wav", "fromStart": False}
    payload, code = asyncio.run(execute(["audio.analyze", "--path=/nonexistent/x.wav", "--mode=level"]))
    assert code == 2
    assert payload["error"]["code"] == "invalid_params"
    payload, code = asyncio.run(execute(["help", "audio.route", "--schema"]))
    assert code == 0
    assert payload["result"]["method"] == "audio.route"


def test_flux_counts_overlapping_long_decay_notes(tmp_path):
    seq = [60, 64, 67, 72, 60, 67, 64, 72, 60, 64, 67, 72, 71, 67, 64, 60]
    p = tmp_path / "ov.wav"
    write_wav(p, overlapping(seq))
    r = run_analyze(p, mode="onsets")
    assert r["method"] == "flux"
    assert r["count"] == len(seq)
    assert all(abs(t - (0.1 + 0.1 * i)) < 0.03 for i, t in enumerate(r["onsets"]))
    old = run_analyze(p, mode="onsets", method="envelope")
    assert old["method"] == "envelope"
    assert old["count"] < len(seq)


def test_mono_pitch_default_follows_flux_on_overlaps(tmp_path):
    seq = [60, 64, 67, 72, 60, 67, 64, 72]
    p = tmp_path / "ovp.wav"
    write_wav(p, overlapping(seq))
    r = run_analyze(p, mode="mono_pitch")
    assert [round(n["midi"]) for n in r["notes"]] == seq


def test_capture_refuses_an_inactive_engine_before_touching_anything(tmp_path, monkeypatch, pw):
    route("silent")
    bridge, spawned, params, timeout = capture(tmp_path, monkeypatch)
    bridge.engine = False
    with pytest.raises(BridgeError) as e:
        asyncio.run(composed.run("audio.capture", bridge, params, timeout))
    assert e.value.error["reason"] == "engine_inactive"
    assert "project.activateEngine" in e.value.error["message"]
    assert not spawned
    assert bridge.calls == [("status", {})]


@pytest.mark.parametrize("hold", ["render.job", "render.abandoned"])
def test_capture_is_busy_while_a_render_job_is_running_and_touches_nothing(tmp_path, monkeypatch, pw, hold):
    route("silent")
    bridge, spawned, params, timeout = capture(tmp_path, monkeypatch)
    bridge.holds = [
        {
            "id": hold,
            "ackable": False,
            "description": "A export.audio is still rendering natively; follow it with jobs.get render:1.",
        }
    ]
    with pytest.raises(BridgeError) as e:
        asyncio.run(composed.run("audio.capture", bridge, params, timeout))
    assert (e.value.error["code"], e.value.error["reason"]) == ("pending", "busy")
    assert "jobs.get render:1" in e.value.error["message"]
    assert "jobs.get" in e.value.error["next"]
    assert not spawned
    assert bridge.calls == [("status", {})]


def test_capture_ignores_holds_that_are_not_a_running_render(tmp_path, monkeypatch, pw):
    route("silent")
    bridge, _spawned, params, timeout = capture(tmp_path, monkeypatch)
    bridge.holds = [{"id": "render.finished", "ackable": True, "description": "x"}]
    assert asyncio.run(composed.run("audio.capture", bridge, params, timeout))["outcome"] == "applied"


def test_a_running_handle_is_not_rewritten_as_unknown_by_require_success():
    handle = {"job": {"id": "render:1", "method": "export.audio", "state": "running"}, "next": "Follow it."}
    with pytest.raises(HostChanged) as stopped:
        checks.require_success("export.audio", handle)
    assert stopped.value.result == {**handle, "message": "export.audio is still running"}
    assert "outcome" not in stopped.value.result


def write_stereo(path, left, right, rate=RATE):
    frames = b"".join(struct.pack("<hh", int(a * 32767), int(b * 32767)) for a, b in zip(left, right, strict=False))
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(frames)


def tone(hz, seconds, amp=0.5, rate=RATE):
    return [amp * math.sin(2 * math.pi * hz * i / rate) for i in range(int(seconds * rate))]


def run_bands(args):
    return asyncio.run(composed.audio_analyze(None, validate_call("audio.analyze", args)[0], 5000))


def test_bands_places_energy_and_reports_stereo_correlation(tmp_path):
    low = tone(100, 2.5)
    wav = tmp_path / "bands.wav"
    write_stereo(wav, low, low)
    out = run_bands({"path": str(wav), "mode": "bands", "windowSeconds": 1})
    assert out["stereoCorrelation"] == 1.0
    assert len(out["windows"]) == 3
    row = out["windows"][0]
    assert (row["bandsDb"]["low"] > -0.5 and row["bandsDb"]["air"] is None) or row["bandsDb"]["air"] < -40
    assert 90 < row["centroidHz"] < 120
    assert row["t"] == 0.0
    assert 0.3 < row["rms"] < 0.4
    write_stereo(wav, low, [-v for v in low])
    assert run_bands({"path": str(wav), "mode": "bands", "windowSeconds": 1})["stereoCorrelation"] == -1.0
    write_stereo(wav, tone(8800, 1.5), tone(8800, 1.5))
    assert run_bands({"path": str(wav), "mode": "bands"})["windows"][0]["bandsDb"]["air"] > -0.5


def test_bands_chroma_resolves_a_low_register_chord(tmp_path):
    rate, seconds = 48000, 4
    freqs = [(hz * h, 1 / h) for hz in (73.416, 87.307, 110.0) for h in (1, 2, 3, 4)]  # D2 F2 A2 with harmonics
    mix = [sum(a * math.sin(2 * math.pi * f * i / rate) for f, a in freqs) / 6 for i in range(rate * seconds)]
    wav = tmp_path / "chord.wav"
    write_stereo(wav, mix, mix, rate=rate)
    chroma = run_bands({"path": str(wav), "mode": "bands", "key": "D:aeolian", "windowSeconds": 4})["chroma"]
    assert {p["name"] for p in chroma["topPitchClasses"]} == {"D", "F", "A"}
    assert chroma["inKeyShare"] > 0.95


def test_bands_key_chroma_and_spectrogram(tmp_path):
    wav, png = tmp_path / "key.wav", tmp_path / "spec.png"
    a3 = tone(220, 1.5)
    write_stereo(wav, a3, a3)
    out = run_bands({"path": str(wav), "mode": "bands", "key": "A:aeolian", "spectrogramPath": str(png)})
    assert out["chroma"]["inKeyShare"] == 1.0
    assert out["chroma"]["topPitchClasses"][0]["name"] == "A"
    assert out["windows"][0]["chroma"]["inKeyShare"] == 1.0
    assert run_bands({"path": str(wav), "mode": "bands", "key": "C#:ionian"})["chroma"]["inKeyShare"] == 0.0
    data = png.read_bytes()
    width, height = struct.unpack(">II", data[16:24])
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    assert (width, height) == (out["spectrogram"]["width"], 256)
    assert data.endswith(b"IEND\xaeB`\x82")
    with pytest.raises(ValueError, match=re.escape("1 validation error for AudioAnalyzeArgs")):
        validate_call("audio.analyze", {"path": str(wav), "mode": "level", "key": "A:aeolian"})
    with pytest.raises(ValueError, match=re.escape("1 validation error for AudioAnalyzeArgs")):
        validate_call("audio.analyze", {"path": str(wav), "mode": "bands", "key": "H:aeolian"})


def test_route_outcomes(pw):
    assert "outcome" not in route("status")
    assert route("restore")["outcome"] == "already_matched"
    silent = route("silent")
    assert (silent["outcome"], silent["verification"]) == ("applied", "system_readback")
    assert leaf_rule_holds(silent)
    assert route("silent")["outcome"] == "already_matched"
    restore = route("restore")
    assert (restore["outcome"], restore["verification"]) == ("applied", "system_readback")


def test_links_that_do_not_read_back_as_requested_are_unknown(pw, monkeypatch):
    real = pw.run

    def ignored(args, timeout=5.0):  # pw-link reports success but the link never appears
        return (0, "", "") if args[0] == "pw-link" and args[1] not in ("-l", "-o", "-i", "-d") else real(args, timeout)

    monkeypatch.setattr(pipewire, "run", ignored)
    silent = route("silent")
    assert (silent["outcome"], silent["reason"]) == ("unknown", "readback_mismatch")
    assert "verification" not in silent
    monkeypatch.setattr(pipewire, "run", real)
    route("silent")  # a restore whose disconnect is silently refused keeps its saved state
    monkeypatch.setattr(
        pipewire, "run", lambda args, timeout=5.0: (0, "", "") if args[:2] == ["pw-link", "-d"] else real(args, timeout)
    )
    restore = route("restore")
    assert (restore["outcome"], restore["reason"]) == ("unknown", "readback_mismatch")
    assert pipewire.state_path().exists()


def test_failed_or_timed_out_pw_link_is_unknown_not_an_error(pw, monkeypatch):
    real = pw.run

    def failing(args, timeout=5.0):
        return (1, "", "boom") if args[:2] == ["pw-link", "-d"] else real(args, timeout)

    monkeypatch.setattr(pipewire, "run", failing)
    with pytest.raises(HostChanged) as e:
        route("silent")
    assert (e.value.result["outcome"], e.value.result["reason"]) == ("unknown", "job_failed")
    assert "audio.route mode=status" in e.value.result["next"]

    def slow(args, timeout=5.0):
        raise bridge_error("deadline", "pw-link did not finish")

    monkeypatch.setattr(pipewire, "run", slow)
    with pytest.raises(HostChanged) as e:
        pipewire.link(["-d", "a", "b"], "disconnect")
    assert e.value.result["reason"] == "deadline"


def test_capture_stops_on_a_write_that_did_not_succeed(tmp_path, monkeypatch, pw):
    route("silent")
    bridge, _spawned, params, timeout = capture(tmp_path, monkeypatch)
    inner = bridge.call

    async def refused(method, p, t=5000):
        if method == "transport.set" and p.get("playing") is True:
            return {"outcome": "not_applied", "reason": "unsafe_state"}
        return await inner(method, p, t)

    bridge.call = refused
    with pytest.raises(HostChanged) as e:
        asyncio.run(composed.run("audio.capture", bridge, params, timeout))
    assert e.value.result["outcome"] == "not_applied"
    assert e.value.result["transportStopped"] is True
    assert "transport.set ended" in e.value.result["message"]
    assert [p for m, p in bridge.calls if m == "transport.set"] == [{"playing": False}, {"position": 0}]


def test_capture_reports_a_transport_that_could_not_be_stopped(tmp_path, monkeypatch, pw):
    route("silent")
    bridge, _spawned, params, timeout = capture(tmp_path, monkeypatch)
    inner = bridge.call
    stops = {"n": 0}

    async def stuck(method, p, t=5000):
        if method == "transport.set" and p == {"playing": False}:
            stops["n"] += 1
            if stops["n"] == 2:  # the first is the pre-roll stop, the second the final one
                raise bridge_error("not_ready", "no host")
        return await inner(method, p, t)

    bridge.call = stuck
    result = asyncio.run(composed.run("audio.capture", bridge, params, timeout))
    assert (result["outcome"], result["reason"]) == ("unknown", "not_ready")
    assert result["path"]


@pytest.mark.parametrize("failure", ["unknown", "not_applied"])
def test_capture_stop_that_did_not_succeed_is_reported_unknown(tmp_path, monkeypatch, pw, failure):
    route("silent")
    bridge, _spawned, params, timeout = capture(tmp_path, monkeypatch)
    inner = bridge.call
    stops = {"n": 0}

    async def refused(method, p, t=5000):
        if method == "transport.set" and p == {"playing": False}:
            stops["n"] += 1
            if stops["n"] == 2:
                return {"outcome": failure, "reason": "deadline", "message": "slow"}
        return await inner(method, p, t)

    bridge.call = refused
    result = asyncio.run(composed.run("audio.capture", bridge, params, timeout))
    assert (result["outcome"], result["reason"]) == ("unknown", "deadline")
    assert "transport.get" in result["next"]
    assert stops["n"] == 2


def test_subprocess_failures_are_errors(monkeypatch):
    def timeout(*_a, **_k):
        raise subprocess.TimeoutExpired("pw-link", 5)

    def missing(*_a, **_k):
        raise FileNotFoundError(2, "No such file")

    monkeypatch.setattr(subprocess, "run", timeout)
    with pytest.raises(BridgeError) as e:
        REAL_RUN(["pw-link", "-l"])
    assert e.value.error["reason"] == "deadline"
    monkeypatch.setattr(subprocess, "run", missing)
    with pytest.raises(BridgeError) as e:
        REAL_RUN(["pw-link", "-l"])
    assert e.value.error["reason"] == "job_failed"


@pytest.mark.parametrize(
    ("failing", "call"),
    [
        (["pw-link", "-l"], pipewire.current_links),
        (["pactl", "load-module"], pipewire.ensure_sink),
        (["pw-link", "-o"], pipewire.bitwig_outputs),
    ],
)
def test_failed_tool_is_a_job_failure(pw, monkeypatch, failing, call):
    real = pw.run
    pw.sink = False

    def run(args, timeout=5.0):
        return (1, "", "boom") if args[: len(failing)] == failing else real(args, timeout)

    monkeypatch.setattr(pipewire, "run", run)
    with pytest.raises(BridgeError) as e:
        call()
    assert e.value.error["reason"] == "job_failed"


def test_capture_node_that_never_appears_is_a_job_failure(monkeypatch):
    async def no_sleep(_):
        return None

    monkeypatch.setattr(pipewire, "run", lambda args, timeout=5.0: (0, "", ""))
    monkeypatch.setattr(pipewire, "sleep", no_sleep)
    with pytest.raises(BridgeError) as e:
        asyncio.run(pipewire.wait_for_inputs("node"))
    assert e.value.error["reason"] == "job_failed"


def test_linux_route_entrypoint_needs_no_host_and_restores_every_link(pw):
    original = set(pw.links)
    for mode, silent in (("status", False), ("silent", True), ("status", True), ("restore", False)):
        args, timeout = validate_call("audio.route", {"mode": mode})
        result = asyncio.run(composed.run("audio.route", None, args, timeout))
        assert result["silent"] == silent
        assert "backend" not in result
    assert pw.links == original


@pytest.mark.anyio
async def test_commands_run_off_the_event_loop(pw, monkeypatch, tmp_path):
    loop_thread = threading.get_ident()
    bridge, _, args, timeout = capture(tmp_path, monkeypatch)
    spawn = pipewire.spawn

    def run(command):
        assert threading.get_ident() != loop_thread
        return pw.run(command)

    def start(command):
        assert threading.get_ident() != loop_thread
        return spawn(command)

    monkeypatch.setattr(pipewire, "run", run)
    monkeypatch.setattr(pipewire, "spawn", start)
    await live.route(None, {"mode": "silent"}, timeout)
    await live.capture(bridge, args, timeout)
    assert pw.links == SINK_LINKS


@pytest.mark.anyio
@pytest.mark.parametrize("stage", ["spawn", "connect", "failed_connect"])
async def test_cancel_during_recorder_setup_settles_before_cleanup(pw, monkeypatch, tmp_path, stage):
    pw.links = SINK_LINKS.copy()
    host, _, args, timeout = capture(tmp_path, monkeypatch)
    proc = FakeProc(args["outPath"])
    started, release = threading.Event(), threading.Event()

    def pause():
        started.set()
        assert release.wait(5)

    def spawn(command):
        NODES.append(command[2].split("node.name=")[1].split()[0])
        if stage == "spawn":
            pause()
        return proc

    def run(command):
        if command[1] == "Bitwig Studio:out2" and stage != "spawn":
            pause()
            if stage == "failed_connect":
                raise bridge_error("job_failed", "Unavailable")
        return pw.run(command)

    monkeypatch.setattr(pipewire, "spawn", spawn)
    monkeypatch.setattr(pipewire, "run", run)
    stop = pipewire.Recorder.stop

    async def cleanup(recorder):
        assert release.is_set()
        await stop(recorder)

    monkeypatch.setattr(pipewire.Recorder, "stop", cleanup)
    task = asyncio.create_task(live.capture(host, args, timeout))
    try:
        assert await asyncio.to_thread(started.wait, 5)
        for _ in range(1 if stage == "failed_connect" else 2):
            task.cancel()
            await asyncio.sleep(0)
            await asyncio.sleep(0)
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert len(proc.signals) == 1
    assert pw.links == SINK_LINKS
    assert not any(method == "transport.set" for method, _ in host.calls)


def test_mono_pitch_handles_low_frequency_and_dc_without_domain_error(tmp_path, monkeypatch):
    p = tmp_path / "low_dc.wav"
    samples = [0.0] * (RATE // 10) + [0.5 + 0.4 * math.sin(2 * math.pi * 5 * i / RATE) for i in range(RATE)]
    write_wav(p, samples)
    result = run_analyze(p, mode="mono_pitch")
    assert "notes" in result
    assert analysis._parabolic(2.0, 1.0, 0.0) == 0.0
    assert analysis._parabolic(1.0, 1.0, 1.0) == 0.0
    monkeypatch.setattr(analysis, "_parabolic", lambda _a, _b, _c: -100.0)
    assert analysis.pitch_at(analysis.np.array(samples, dtype=analysis.np.float64), RATE, RATE // 10) is None


def test_pipewire_spawn_avoids_stderr_pipe_deadlock_and_closes_stderr(tmp_path, monkeypatch):
    proc = pipewire.spawn([sys.executable, "-c", "import sys; sys.stderr.write('x' * 80000 + 'boom'); sys.exit(1)"])
    stderr_handle = proc.stderr
    assert stderr_handle is not None
    assert proc.wait(timeout=5) == 1
    recorder = pipewire.Recorder(str(tmp_path / "out.wav"), ["Bitwig Studio:out1", "Bitwig Studio:out2"], True)
    recorder.proc = proc
    with pytest.raises(BridgeError) as exc:
        recorder._connect(["n:input_FL", "n:input_FR"])
    assert "boom" in exc.value.error["message"]
    pipewire.stop_recorder(proc)
    assert proc.stderr is None
    assert stderr_handle.closed

    if sys.platform != "win32":
        running = pipewire.spawn([sys.executable, "-c", "import time; time.sleep(30)"])
        running_stderr = running.stderr
        assert running_stderr is not None
        pipewire.stop_recorder(running)
        assert running.poll() is not None
        assert running.stderr is None
        assert running_stderr.closed

    created: list[Any] = []
    real_temp = pipewire.tempfile.TemporaryFile

    def track_temp():
        handle = real_temp()
        created.append(handle)
        return handle

    monkeypatch.setattr(pipewire.tempfile, "TemporaryFile", track_temp)
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: (_ for _ in ()).throw(OSError("spawn failed")))
    with pytest.raises(OSError, match="spawn failed"):
        pipewire.spawn(["pw-record"])
    assert len(created) == 1
    assert created[0].closed

    class StuckProc(FakeProc):
        def __init__(self):
            super().__init__(str(tmp_path / "stuck.wav"))
            self.stderr = real_temp()
            self.killed = False

        def send_signal(self, sig):
            self.signals.append(sig)

        def wait(self, timeout=None):
            if timeout is not None:
                raise subprocess.TimeoutExpired("pw-record", timeout)
            return self.returncode

        def kill(self):
            self.killed = True
            self.returncode = -9

    stuck = StuckProc()
    stuck_stderr = stuck.stderr
    assert stuck_stderr is not None
    pipewire.stop_recorder(stuck)
    assert stuck.killed is True
    assert stuck.stderr is None
    assert stuck_stderr.closed


def test_silent_and_restore_ignore_active_capture_links(pw):
    original = set(pw.links)
    capture_links = {
        ("Bitwig Studio:out1", "bwagent-capture-4321-deadbeef:input_FL"),
        ("Bitwig Studio:out2", "bwagent-capture-4321-deadbeef:input_FR"),
    }
    pw.links |= capture_links
    assert route("status")["silent"] is False
    silent = route("silent")
    assert silent["outcome"] == "applied"
    assert silent["silent"] is True
    assert pw.links == SINK_LINKS | capture_links
    assert silent["savedPrevious"] == {
        "Bitwig Studio:out1": ["alsa_output.pci:playback_FL"],
        "Bitwig Studio:out2": ["alsa_output.pci:playback_FR"],
    }
    assert route("status")["silent"] is True
    again = route("silent")
    assert again["outcome"] == "already_matched"
    assert again["silent"] is True
    assert pw.links == SINK_LINKS | capture_links
    restored = route("restore")
    assert restored["outcome"] == "applied"
    assert restored["silent"] is False
    assert restored["sinkRemoved"] is True
    assert pw.links == original | capture_links
    assert pipewire.describe(list(capture_links))["silent"] is False


def test_load_state_self_heals_saved_capture_ports(graph):
    seed(
        '{"previous":{'
        '"Bitwig Studio:out1":["alsa_output.pci:playback_FL","bwagent-capture-99-abcdef01:input_FL"],'
        '"Bitwig Studio:out2":["alsa_output.pci:playback_FR","bwagent-capture-99-abcdef01:input_FR"]}}'
    )
    assert pipewire.load_state() == {
        "Bitwig Studio:out1": ["alsa_output.pci:playback_FL"],
        "Bitwig Studio:out2": ["alsa_output.pci:playback_FR"],
    }
    restored = route("restore")
    assert restored["outcome"] == "applied"
    assert graph.links == {
        ("Bitwig Studio:out1", "alsa_output.pci:playback_FL"),
        ("Bitwig Studio:out2", "alsa_output.pci:playback_FR"),
    }
    assert not pipewire.state_path().exists()

    seed('{"previous":{"Bitwig Studio:out1":["bwagent-capture-99-abcdef01:input_FL"]}}')
    assert pipewire.load_state() == {}


def _spawn_with(monkeypatch, proc_factory):
    def spawn(args):
        NODES.append(args[2].split("node.name=")[1].split()[0])
        return proc_factory(args[-1])

    monkeypatch.setattr(pipewire, "spawn", spawn)


def test_capture_streams_past_size_limit_and_tolerates_zero_data_header(tmp_path, monkeypatch, pw):
    route("silent")
    monkeypatch.setattr(source, "MAX_BYTES", 100)
    bridge, _spawned, params, timeout = capture(tmp_path, monkeypatch, fromStart=False)

    class StreamedProc(FakeProc):
        def send_signal(self, sig):
            self.signals.append(sig)
            write_wav(Path(self.path), notes([60, 62], total=1.0), header_zero=True, sampwidth=4)
            self.returncode = 0

    _spawn_with(monkeypatch, StreamedProc)
    result = asyncio.run(composed.run("audio.capture", bridge, params, timeout))
    assert result["outcome"] == "applied"
    assert result["durationSeconds"] == pytest.approx(1.0, abs=0.01)
    assert "allZero" not in result
    assert (tmp_path / "out.wav").stat().st_size > source.MAX_BYTES

    no_data = tmp_path / "nodata.wav"
    no_data.write_bytes(struct.pack("<4sI4s4sI", b"RIFF", 12, b"WAVE", b"fmt ", 16) + b"\0" * 16)
    assert source._streamed_data_offset(str(no_data)) is None

    if sys.platform != "win32":
        long_wav = tmp_path / "long700s.wav"
        frames = 700 * RATE
        data_bytes = frames * 2 * 4
        fmt_chunk = struct.pack("<4sIHHIIHH", b"fmt ", 16, 1, 2, RATE, RATE * 8, 8, 32)
        header = struct.pack("<4sI4s", b"RIFF", 0, b"WAVE") + fmt_chunk + struct.pack("<4sI", b"data", 0)
        with open(long_wav, "wb") as handle:
            handle.write(header)
            handle.seek(len(header) + data_bytes - 8)
            handle.write(struct.pack("<ii", int(0.5 * 2147483647), int(0.5 * 2147483647)))
        assert long_wav.stat().st_size > 256 * 1024 * 1024
        stats = analysis.capture_levels(str(long_wav), allow_streamed=True)
        assert stats["durationSeconds"] == 700.0
        assert stats["sampleRate"] == RATE
        assert stats["channels"] == 2
        assert stats["peak"] == pytest.approx(0.5, abs=0.001)


def test_capture_premature_exit_short_and_corrupt_never_clobber_target(tmp_path, monkeypatch, pw):
    route("silent")
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    target = out_dir / "out.wav"

    class MidExitProc(FakeProc):
        def __init__(self, path):
            super().__init__(path)
            self.polls = 0
            self.stderr = io.BytesIO(b"pipewire disconnected")

        def poll(self):
            self.polls += 1
            if self.polls >= 2:
                self.returncode = 1
            return self.returncode

    class ShortProc(FakeProc):
        def send_signal(self, sig):
            self.signals.append(sig)
            write_wav(Path(self.path), notes([60], total=0.3), sampwidth=4)
            self.returncode = 0

    class BadWavProc(FakeProc):
        def send_signal(self, sig):
            self.signals.append(sig)
            Path(self.path).write_bytes(b"not-a-wav")
            self.returncode = 0

    for proc_cls, pattern, reason, overwrite in (
        (MidExitProc, "pipewire disconnected", "job_failed", True),
        (ShortProc, "short", "readback_mismatch", True),
        (ShortProc, "short", "readback_mismatch", False),
        (BadWavProc, "decode", "readback_mismatch", True),
    ):
        if overwrite:
            target.write_bytes(b"existing-audio")
        else:
            target.unlink(missing_ok=True)
        bridge, _spawned, params, timeout = capture(out_dir, monkeypatch, overwrite=overwrite, fromStart=False)
        _spawn_with(monkeypatch, proc_cls)
        with pytest.raises(BridgeError, match=pattern) as exc:
            asyncio.run(composed.run("audio.capture", bridge, params, timeout))
        assert exc.value.error["reason"] == reason
        if overwrite:
            assert target.read_bytes() == b"existing-audio"
            assert list(out_dir.iterdir()) == [target]
        else:
            assert list(out_dir.iterdir()) == []


def test_capture_publish_and_prepare_os_errors(tmp_path, monkeypatch, pw):
    route("silent")
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    bridge, _spawned, params, timeout = capture(out_dir, monkeypatch, fromStart=False)
    monkeypatch.setattr(os, "link", lambda *_args: (_ for _ in ()).throw(FileExistsError("exists")))
    with pytest.raises(BridgeError, match="exists") as exc:
        asyncio.run(composed.run("audio.capture", bridge, params, timeout))
    assert exc.value.error["reason"] == "target_exists"
    assert list(out_dir.iterdir()) == []

    monkeypatch.setattr(os, "link", lambda *_args: (_ for _ in ()).throw(PermissionError(errno.EACCES, "denied")))
    with pytest.raises(BridgeError, match="publish") as exc:
        asyncio.run(composed.run("audio.capture", bridge, params, timeout))
    assert exc.value.error["reason"] == "job_failed"
    assert list(out_dir.iterdir()) == []

    monkeypatch.setattr(
        pipewire.tempfile,
        "TemporaryDirectory",
        lambda **_kwargs: (_ for _ in ()).throw(OSError("no space")),
    )
    with pytest.raises(BridgeError, match="prepare") as exc:
        asyncio.run(composed.run("audio.capture", bridge, params, timeout))
    assert exc.value.error["reason"] == "job_failed"


@pytest.mark.parametrize("code", [errno.EPERM, errno.ENOTSUP, errno.EINVAL])
def test_capture_publish_falls_back_to_exclusive_copy_without_hardlinks(tmp_path, monkeypatch, pw, code):
    route("silent")
    out_dir = tmp_path / "out"
    out_dir.mkdir()

    def no_hardlinks(src, dst):
        raise OSError(code, "hard links unsupported", src, None, dst)

    monkeypatch.setattr(os, "link", no_hardlinks)
    bridge, _spawned, params, timeout = capture(out_dir, monkeypatch, fromStart=False)
    result = asyncio.run(composed.run("audio.capture", bridge, params, timeout))
    assert result["outcome"] == "applied"
    out_path = Path(result["path"])
    assert out_path.is_file()
    assert list(out_dir.iterdir()) == [out_path]


def test_capture_publish_fallback_refuses_target_created_during_recording(tmp_path, monkeypatch, pw):
    route("silent")
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    target = out_dir / "out.wav"

    def no_hardlinks_with_race(src, dst):
        target.write_bytes(b"appeared-meanwhile")
        raise OSError(errno.ENOTSUP, "Operation not supported", src, None, dst)

    monkeypatch.setattr(os, "link", no_hardlinks_with_race)
    bridge, _spawned, params, timeout = capture(out_dir, monkeypatch, fromStart=False)
    with pytest.raises(BridgeError) as exc:
        asyncio.run(composed.run("audio.capture", bridge, params, timeout))
    assert exc.value.error["reason"] == "target_exists"
    assert target.read_bytes() == b"appeared-meanwhile"


def test_check_capture_target_rejects_directories_and_dangling_symlinks_before_writes(tmp_path, monkeypatch, pw):
    route("silent")
    dir_target = tmp_path / "folder.wav"
    dir_target.mkdir()
    for overwrite in (False, True):
        bridge, spawned, params, timeout = capture(tmp_path, monkeypatch, outPath=str(dir_target), overwrite=overwrite)
        with pytest.raises(BridgeError, match="directory") as exc:
            asyncio.run(composed.run("audio.capture", bridge, params, timeout))
        assert exc.value.error["reason"] == "invalid_params"
        assert not bridge.calls
        assert not spawned

    dangling = tmp_path / "dangling.wav"
    try:
        dangling.symlink_to(tmp_path / "missing-target.wav")
    except OSError:
        return
    bridge, spawned, params, timeout = capture(tmp_path, monkeypatch, outPath=str(dangling), overwrite=False)
    with pytest.raises(BridgeError) as exc:
        asyncio.run(composed.run("audio.capture", bridge, params, timeout))
    assert exc.value.error["reason"] == "target_exists"
    assert not bridge.calls
    assert not spawned

    bridge, _spawned, params, timeout = capture(
        tmp_path, monkeypatch, outPath=str(dangling), overwrite=True, fromStart=False
    )
    result = asyncio.run(composed.run("audio.capture", bridge, params, timeout))
    assert result["outcome"] == "applied"
    assert dangling.is_file()
    assert not dangling.is_symlink()


def test_publish_capture_async_runs_off_loop_and_settles_on_cancel(tmp_path, monkeypatch):
    staged = tmp_path / "staged.wav"
    target = tmp_path / "out.wav"
    staged.write_bytes(b"0" * 64)
    stats = {"sampleRate": 48000, "channels": 2, "durationSeconds": 1.0}
    args = {"outPath": str(target), "seconds": 1.0, "overwrite": False}

    def no_hardlinks(src, dst):
        raise OSError(errno.ENOTSUP, "Operation not supported", src, None, dst)

    monkeypatch.setattr(os, "link", no_hardlinks)
    monkeypatch.setattr(checks, "_COPY_CHUNK", 8)

    # Normal async publish runs on a worker thread (not the event loop thread).
    worker_ids: list[int] = []
    real_copy = checks._copy_exclusive

    def spy_copy(src, dst, *, cancel=None):
        worker_ids.append(threading.get_ident())
        real_copy(src, dst, cancel=cancel)

    monkeypatch.setattr(checks, "_copy_exclusive", spy_copy)
    main_id = threading.get_ident()
    asyncio.run(checks.publish_capture_async(str(staged), args, stats, rate=48000, label="test"))
    assert worker_ids == [worker_ids[0]]
    assert worker_ids[0] != main_id
    assert target.read_bytes() == b"0" * 64
    assert not staged.exists()

    # Mid-copy cancellation aborts cleanly, settles worker thread before returning, and unlinks partial target.
    target.unlink()
    staged.write_bytes(b"1" * 64)
    entered = threading.Event()
    settled = threading.Event()

    def slow_copy(src, dst, *, cancel=None):
        try:
            entered.set()
            assert cancel is not None
            cancel.wait(2.0)
            real_copy(src, dst, cancel=cancel)
        finally:
            settled.set()

    monkeypatch.setattr(checks, "_copy_exclusive", slow_copy)

    async def cancel_mid_copy():
        task = asyncio.create_task(checks.publish_capture_async(str(staged), args, stats, rate=48000, label="test"))
        while not entered.is_set():
            await asyncio.sleep(0.005)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert settled.is_set()

    asyncio.run(cancel_mid_copy())
    assert not target.exists()
    assert not staged.exists()


def test_concurrent_restore_and_silent_serialize_and_preserve_saved_route(pw, monkeypatch):
    original = set(pw.links)
    assert route("silent")["outcome"] == "applied"
    assert pw.links == SINK_LINKS

    events: list[str] = []
    restore_paused = threading.Event()
    release_restore = threading.Event()
    real_remove, real_run = pipewire.remove_own_sink, pipewire.run
    restore_tid: list[int] = []

    def tracking_run(args, timeout=5.0):
        if restore_tid and threading.get_ident() != restore_tid[0]:
            events.append("silent_run")
        return real_run(args, timeout)

    def paused_remove(index):
        restore_tid.append(threading.get_ident())
        events.append("restore_after_readback")
        restore_paused.set()
        assert release_restore.wait(2.0)
        result = real_remove(index)
        events.append("restore_removing_state")
        return result

    monkeypatch.setattr(pipewire, "run", tracking_run)
    monkeypatch.setattr(pipewire, "remove_own_sink", paused_remove)

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        f_restore = pool.submit(pipewire._route, {"mode": "restore"})
        assert restore_paused.wait(2.0)
        f_silent = pool.submit(pipewire._route, {"mode": "silent"})
        with pytest.raises(concurrent.futures.TimeoutError):
            f_silent.result(timeout=0.1)
        assert "silent_run" not in events
        release_restore.set()
        assert f_restore.result(timeout=5.0)["outcome"] == "applied"
        assert f_silent.result(timeout=5.0)["outcome"] == "applied"

    assert events.index("restore_removing_state") < events.index("silent_run")
    assert pw.links == SINK_LINKS
    assert pipewire.state_path().exists()

    monkeypatch.setattr(pipewire, "remove_own_sink", real_remove)
    monkeypatch.setattr(pipewire, "run", real_run)
    restored = route("restore")
    assert (restored["outcome"], restored["silent"]) == ("applied", False)
    assert pw.links == original
    assert not pipewire.state_path().exists()


def test_route_lock_serializes_across_processes(pw):
    holder_code = (
        "import sys; from bitwig_agent.audio import pipewire\n"
        "with pipewire._route_lock():\n"
        "    print('locked', flush=True)\n"
        "    sys.stdin.read()\n"
    )
    proc = subprocess.Popen(
        [sys.executable, "-c", holder_code],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        env={**os.environ, "XDG_CACHE_HOME": os.environ["XDG_CACHE_HOME"]},
    )
    try:
        assert proc.stdout is not None
        assert proc.stdin is not None
        assert proc.stdout.readline().strip() == "locked"
        done: list[dict[str, Any]] = []
        worker = threading.Thread(target=lambda: done.append(pipewire._route({"mode": "silent"})))
        worker.start()
        worker.join(0.15)
        assert worker.is_alive()
        assert not done
        assert not pw.calls
        proc.stdin.close()
        worker.join(5.0)
        assert not worker.is_alive()
        assert done[0]["outcome"] == "applied"
        assert pw.links == SINK_LINKS
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait(timeout=5)


def test_route_lock_failure_raises_job_failed(pw, monkeypatch):
    pipewire.lock_path().mkdir(parents=True)
    with pytest.raises(BridgeError) as open_err:
        route("silent")
    assert open_err.value.error["reason"] == "job_failed"

    pipewire.lock_path().rmdir()
    monkeypatch.setattr(pipewire, "_try_lock_stream", lambda _h: (_ for _ in ()).throw(OSError("lock failed")))
    with pytest.raises(BridgeError) as lock_err:
        route("silent")
    assert lock_err.value.error["reason"] == "job_failed"


def test_cancelled_route_waiter_never_mutates_links_after_lock_release(pw, monkeypatch):
    original = set(pw.links)
    attempted = threading.Event()
    real_try_lock = pipewire._try_lock_stream

    def spy_try_lock(handle):
        locked = real_try_lock(handle)
        if not locked:
            attempted.set()
        return locked

    monkeypatch.setattr(pipewire, "_try_lock_stream", spy_try_lock)

    async def scenario():
        with pipewire._route_lock():
            task = asyncio.create_task(pipewire.route(None, {"mode": "silent"}, 5000))
            while not attempted.is_set():
                await asyncio.sleep(0.005)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        await asyncio.sleep(0.05)

    asyncio.run(scenario())
    assert pw.calls == []
    assert pw.links == original
    assert not pipewire.state_path().exists()


def test_route_lock_timeout_raises_deadline_without_mutating(pw):
    original = set(pw.links)
    with pipewire._route_lock(), pytest.raises(BridgeError) as exc:
        asyncio.run(pipewire.route(None, {"mode": "silent"}, 40))
    assert exc.value.error["reason"] == "deadline"
    assert pw.calls == []
    assert pw.links == original
    assert not pipewire.state_path().exists()

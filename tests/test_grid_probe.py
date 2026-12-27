"""grid.probe against the fake Grid host and a fake PipeWire/pw-record (no Bitwig, no subprocess)."""

import asyncio
import math
import re
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest
from fakes import NODES, SINK_LINKS, TARGET, FakeGrid, FakeProc, FakePW, notes, spawn_dead, write_wav

from bitwig_agent.audio import coreaudio, live, offline, pipewire
from bitwig_agent.audio.analysis import FFT_SIZE, spectral_peaks
from bitwig_agent.errors import BridgeError, HostChanged, bridge_error, unknown_result
from bitwig_agent.grid import probe as grid_probe
from bitwig_agent.protocol import CLIENT_SIDE, validate_call
from bitwig_agent.protocol.base import leaf_rule_holds

SAFE = {
    "playing": True,
    "arrangerRecordEnabled": False,
    "arrangerAutomationWriteEnabled": False,
    "clipLauncherAutomationWriteEnabled": False,
}


class ProbeGrid(FakeGrid):
    """Two Audio Outs (each fed), a probe-able oscillator stand-in, and a transport."""

    def __init__(self):
        super().__init__()
        self.transport = dict(SAFE)
        self.engine = True
        self.holds: list[dict] = []
        self.set_calls = 0
        self.fail_on_set = None  # nth connections.set raises
        self.wires_during_capture: dict[Any, Any] | None = None
        self.after_spawn: Any = None
        self.osc = self.add("Add", "P: osc", 0, 0)
        self.mix = self.add("Multiply", "P: mix", 0, 4)
        self.alt = self.add("Add", "P: alt", 0, 8)
        self.out1 = self.add("Audio Out", "P: out1", 6, 0)
        self.out2 = self.add("Audio Out", "P: out2", 6, 4)
        self.conns[(self.out1, "IN")] = (self.mix, "OUT")
        self.conns[(self.out2, "IN")] = (self.alt, "OUT")
        self.original = dict(self.conns)

    async def call(self, method, params, timeout_ms=5000):
        if method == "transport.get":
            self.calls.append((method, params))
            return {**self.transport}
        if method == "status":  # engine pre-check
            self.calls.append((method, params))
            return {"engineActive": self.engine, "holds": self.holds, "instance": {"pid": 222}}
        if method == "context.get":  # audio.capture's isolation pre-check
            self.calls.append((method, params))
            return {"tracks": []}
        if method == "transport.set":
            self.calls.append((method, params))
            self.transport.update(params if "playing" in params else {})
            return {"outcome": "applied"}
        if method == "grid.connections.set":
            self.set_calls += 1
            if self.fail_on_set == self.set_calls:
                self.calls.append((method, params))
                return unknown_result("deadline", "slow")
        return await super().call(method, params, timeout_ms)

    def sets(self):
        return [p for m, p in self.calls if m == "grid.connections.set"]


@pytest.fixture
def rig(tmp_path, monkeypatch):
    pw = FakePW(SINK_LINKS, sink=True)
    monkeypatch.setattr(pipewire, "run", pw.run)
    monkeypatch.setattr(live, "platform", "linux")
    monkeypatch.setattr(pipewire, "check_tools", lambda: None)
    host = ProbeGrid()
    host.wires_during_capture = None
    host.after_spawn = None

    def spawn(args):
        host.wires_during_capture = dict(host.conns)
        NODES[:] = [args[2].split("node.name=")[1].split()[0]]
        if host.after_spawn:
            host.after_spawn()
        return FakeProc(args[-1])

    async def no_sleep(_):
        return None

    monkeypatch.setattr(pipewire, "spawn", spawn)
    monkeypatch.setattr(live, "sleep", no_sleep)
    return host, pw


def probe(host, **extra):
    args, timeout = validate_call(
        "grid.probe", {**TARGET, "port": "P: osc.OUT", "seconds": 1, "mode": "onsets", **extra}
    )
    return asyncio.run(grid_probe.probe(host, args, timeout))


def test_registered_client_side_and_validated():
    assert "grid.probe" in CLIENT_SIDE
    for bad in ({"seconds": 0.1}, {"seconds": 1801}, {"mode": "other"}, {"port": "x"}):
        with pytest.raises(ValueError, match=re.escape("1 validation error for GridProbeArgs")):
            validate_call("grid.probe", {**TARGET, "port": "P: osc.OUT", "seconds": 1, "mode": "onsets", **bad})
    assert (
        validate_call(
            "grid.probe", {**TARGET, "port": "P: osc.OUT", "seconds": 0.2, "mode": "level", "timeoutMs": 60000}
        )[1]
        == 60000
    )


def test_probe_reroutes_records_and_restores_exactly(rig, monkeypatch):
    host, _ = rig
    select = Mock(wraps=live._backend)
    monkeypatch.setattr(live, "_backend", select)
    out = probe(host)
    select.assert_called_once_with()
    assert host.conns == host.original
    assert host.transport["playing"] is False
    assert host.wires_during_capture == {
        (host.out1, "IN"): (host.osc, "OUT")
    }  # probe on one Audio Out, the other silenced
    assert out["outcome"] == "applied"
    assert out["verification"] == "file_readback"
    assert leaf_rule_holds(out)
    assert out["restored"] is True
    assert out["audioOut"] == "P: out1"
    assert out["cablesChanged"] == 2
    assert out["analysis"]["mode"] == "onsets"
    assert out["analysis"]["count"] == 2
    assert "path" not in out["analysis"]
    first, last = host.sets()[0], host.sets()[-1]
    assert len(host.sets()) == 2
    assert len(first["connections"]) == 2
    assert len(last["connections"]) == 2
    # restore is a compare-and-set against the probe wiring
    assert {
        c["targetModuleId"]: c["expectedSource"]["moduleId"] for c in last["connections"] if c["expectedSource"]
    } == {host.out1: host.osc}
    assert ("transport.set", {"playing": False}) in host.calls


def test_probe_uses_the_requested_analysis_mode_and_options(rig):
    host, _ = rig
    out = probe(host, mode="mono_pitch", bpm=120, method="envelope")
    assert out["analysis"]["mode"] == "mono_pitch"
    assert out["analysis"]["method"] == "envelope"
    assert "grid" in out["analysis"]


def test_unsafe_transport_is_refused_before_any_write(rig):
    host, _ = rig
    host.transport["arrangerRecordEnabled"] = True
    with pytest.raises(BridgeError) as e:
        probe(host)
    assert e.value.error["reason"] == "unsafe_state"
    assert host.sets() == []
    assert host.transport["playing"] is True
    host.transport["arrangerRecordEnabled"] = None  # unobserved is not safe
    with pytest.raises(BridgeError):
        probe(host)
    assert host.sets() == []


def test_audible_output_is_refused_unless_allowed(rig):
    host, pw = rig
    pw.links = {
        ("Bitwig Studio:out1", "alsa_output.pci:playback_FL"),
        ("Bitwig Studio:out2", "alsa_output.pci:playback_FR"),
    }
    with pytest.raises(BridgeError) as e:
        probe(host)
    assert e.value.error["reason"] == "not_isolated"
    assert host.sets() == []
    assert host.calls == []
    assert probe(host, allowAudible=True)["capture"]["audible"] is True
    assert host.conns == host.original


@pytest.mark.parametrize(("port", "fragment"), [("P: nope.OUT", "No module named"), ("P: osc.NOPE", "no output port")])
def test_unknown_module_or_port_writes_nothing(rig, port, fragment):
    host, _ = rig
    with pytest.raises(BridgeError) as e:
        probe(host, port=port)
    assert e.value.error["reason"] == "invalid_params"
    assert fragment in e.value.error["message"]
    assert host.sets() == []
    assert host.transport["playing"] is True, "an error means the transport was not stopped either"


def test_no_audio_out_is_refused(rig):
    host, _ = rig
    for iid in (host.out1, host.out2):
        host.h_modules_delete({"moduleId": iid})
    with pytest.raises(BridgeError) as e:
        probe(host)
    assert e.value.error["reason"] == "invalid_params"
    assert "Audio Out" in e.value.error["message"]
    assert host.transport["playing"] is True


def test_capture_failure_still_restores_and_reports_the_capture_error(rig, monkeypatch):
    host, _ = rig

    monkeypatch.setattr(pipewire, "spawn", spawn_dead)
    with pytest.raises(HostChanged) as changed:
        probe(host)
    result = changed.value.result
    assert (result["outcome"], result["reason"]) == ("not_applied", "job_failed")
    assert result["transportStopped"] is True
    assert result["restored"] is True
    assert host.conns == host.original


def test_failed_restore_reports_exactly_what_is_left(rig):
    host, _ = rig
    host.fail_on_set = 2
    with pytest.raises(HostChanged) as e:
        probe(host)
    err = e.value.result
    assert (err["outcome"], err["reason"]) == ("unknown", "job_failed")
    assert err["restoreError"]["reason"] == "deadline"
    assert err["left"] == "unknown: reading or writing the graph failed; inspect with grid.export"
    assert {d["input"]: d["source"] for d in err["originally"]} == {
        "P: out1.IN": "P: mix.OUT",
        "P: out2.IN": "P: alt.OUT",
    }


def test_restore_leaves_foreign_edits_alone_and_names_them(rig):
    host, _ = rig

    def meanwhile():  # someone rewires out2 while recording
        host.conns[(host.out2, "IN")] = (host.mix, "OUT")

    host.after_spawn = meanwhile
    with pytest.raises(HostChanged) as e:
        probe(host)
    d = e.value.result
    assert d["reason"] == "job_failed"
    assert d["changedMeanwhile"] == [{"input": "P: out2.IN", "source": "P: mix.OUT", "wanted": "P: alt.OUT"}]
    assert host.conns[(host.out1, "IN")] == (host.mix, "OUT")  # the cable we did own is back
    assert host.conns[(host.out2, "IN")] == (host.mix, "OUT")  # theirs untouched


def test_partial_rewire_is_restored_from_the_real_state(rig):
    host, _ = rig
    original_set = host.h_connections_set

    def half(p):  # applies the first entry, then reports partial
        original_set({"connections": p["connections"][:1]})
        return {"outcome": "not_applied", "connections": []}

    host.h_connections_set = lambda p: half(p) if host.set_calls == 1 else original_set(p)
    with pytest.raises(HostChanged) as e:
        probe(host)
    assert e.value.result["outcome"] == "not_applied"
    assert host.conns == host.original


def test_inactive_engine_refuses_before_any_cable_is_touched(rig):
    host, _ = rig
    host.engine = False
    with pytest.raises(BridgeError) as e:
        probe(host)
    assert e.value.error["reason"] == "engine_inactive"
    assert host.sets() == []
    assert host.conns == host.original


@pytest.mark.parametrize("hold", ["render.job", "render.abandoned"])
def test_a_running_render_refuses_the_probe_before_any_cable_is_touched(rig, hold):
    host, _ = rig
    host.holds = [{"id": hold, "ackable": False, "description": "A export.audio is still rendering natively."}]
    with pytest.raises(BridgeError) as e:
        probe(host)
    assert e.value.error["reason"] == "busy"
    assert host.sets() == []
    assert host.conns == host.original


def test_missing_audio_extra_refuses_before_any_cable_is_touched(rig, monkeypatch):
    host, _ = rig

    def missing():
        raise bridge_error("unsupported_platform", f"numpy is missing: {offline.AUDIO_EXTRA}")

    monkeypatch.setattr(offline, "load_analysis", missing)
    with pytest.raises(BridgeError) as e:
        probe(host)
    assert e.value.error["reason"] == "unsupported_platform"
    assert host.sets() == []
    assert host.conns == host.original


def test_probe_bands_mode_reports_balance_and_spectral_peaks(rig):
    host, _ = rig
    out = probe(host, mode="bands", windowSeconds=0.5)
    analysis = out["analysis"]
    assert analysis["mode"] == "bands"
    assert "bandsDb" in analysis["windows"][0]
    assert {"C4", "D4"} <= {p["note"] for p in analysis["peaks"]}
    assert "wavPath" not in out
    assert host.conns == host.original


def test_probe_keeps_the_wav_only_with_outpath(rig, tmp_path):
    host, _ = rig
    wav = tmp_path / "kept.wav"
    out = probe(host, outPath=str(wav))
    assert wav.is_file()
    assert out["wavPath"] == str(wav)
    with pytest.raises(BridgeError) as e:  # refused before any cable moves
        probe(host, outPath=str(wav))
    assert e.value.error["reason"] == "target_exists"
    assert host.conns == host.original
    assert probe(host, outPath=str(wav), overwrite=True)["wavPath"] == str(wav)
    with pytest.raises(ValueError, match=re.escape("1 validation error for GridProbeArgs")):
        validate_call("grid.probe", {**TARGET, "port": "P: osc.OUT", "seconds": 1, "mode": "level", "overwrite": True})
    with pytest.raises(ValueError, match=re.escape("1 validation error for GridProbeArgs")):
        validate_call("grid.probe", {**TARGET, "port": "P: osc.OUT", "seconds": 1, "mode": "level", "key": "C:ionian"})


def test_spectral_peaks_flag_low_notes_finer_than_one_bin_as_approximate():

    rate = 48000
    power = [0.0] * (FFT_SIZE // 2 + 1)
    for hz in (55.0, 880.0):
        k = round(hz * FFT_SIZE / rate)
        power[k - 1], power[k], power[k + 1] = 0.5, 1.0, 0.5
    peaks = {round(p["hz"]): p for p in spectral_peaks(power, rate)}
    low = min(peaks.values(), key=lambda p: p["hz"])
    high = max(peaks.values(), key=lambda p: p["hz"])
    assert low.get("approximate") is True
    assert "approximate" not in high
    assert not math.isnan(high["midi"])


def test_failed_restore_after_a_capture_error_reports_both(rig, monkeypatch):
    host, _ = rig
    host.fail_on_set = 2

    monkeypatch.setattr(pipewire, "spawn", spawn_dead)
    with pytest.raises(HostChanged) as e:
        probe(host)
    assert e.value.result["probeError"]["reason"] == "job_failed"
    assert e.value.result["restoreError"]["reason"] == "deadline"


@pytest.mark.parametrize("refused", [True, False])
def test_core_audio_ready_before_probe_writes(rig, monkeypatch, refused, tmp_path):

    host, graph = rig
    monkeypatch.setattr(live, "platform", "darwin")

    @asynccontextmanager
    async def prepare(pid, path, allow_audible):
        assert pid == 222
        assert not allow_audible
        assert host.transport["playing"]
        assert not host.sets()
        if refused:
            raise bridge_error("job_failed", "permission denied")
        write_wav(Path(path), notes([60, 62]))
        recorder = AsyncMock(audible=allow_audible, source={})
        recorder.readback.return_value = await offline.analyze({"path": path, "mode": "level", "windowSeconds": 60})
        yield recorder

    monkeypatch.setattr(coreaudio, "tap", prepare)
    if refused:
        with pytest.raises(BridgeError, match="permission denied"):
            probe(host)
        assert not host.sets()
        assert host.transport["playing"]
    else:
        out = probe(host, outPath=str(tmp_path / "probe.wav"))
        assert out["restored"]
        assert len(host.sets()) == 2
        assert host.conns == host.original
    assert not graph.calls


def test_unexpected_recorder_failure_still_puts_cables_back(rig, monkeypatch):
    host, _ = rig

    async def crash(*_):
        raise RuntimeError("recorder failed")

    monkeypatch.setattr(live, "record", crash)
    with pytest.raises(RuntimeError, match="recorder failed"):
        probe(host)
    assert len(host.sets()) == 2
    assert host.conns == host.original


@pytest.mark.parametrize("backend", ["pipewire", "coreaudio"])
@pytest.mark.parametrize("audible", [False, True])
def test_ambiguous_probe_source_refused_before_transport_or_wiring(rig, monkeypatch, backend, audible):
    host, graph = rig
    graph.extra_outputs = "Bitwig Studio:out1\nBitwig Studio:out2\n"
    if backend == "coreaudio":
        monkeypatch.setattr(live, "platform", "darwin")

        def refuse(pid, path, allow_audible):
            assert pid == 222
            assert allow_audible == audible
            raise bridge_error("not_ready", "no unique engine")

        monkeypatch.setattr(coreaudio, "tap", refuse)

    with pytest.raises(BridgeError) as exc:
        probe(host, allowAudible=audible)
    assert exc.value.error["reason"] == ("not_ready" if backend == "coreaudio" else "not_isolated")
    assert host.wires_during_capture is None
    assert host.transport["playing"]
    assert not host.sets()
    assert not any(name == "transport.set" for name, _ in host.calls)
    assert host.conns == host.original
    if backend == "coreaudio":
        assert not graph.calls
    else:
        assert ["pw-link", "-o"] in graph.calls
        assert all(args in (["pw-link", "-l"], ["pw-link", "-o"]) for args in graph.calls)


def test_duplicate_output_appearing_after_rewire_still_blocks_capture_and_restores(rig):
    host, graph = rig
    apply = host.h_connections_set

    def change(params):
        graph.extra_outputs = "Bitwig Studio:out2\n"
        return apply(params)

    host.h_connections_set = change
    with pytest.raises(HostChanged) as error:
        probe(host)
    assert error.value.result["reason"] == "not_isolated"
    assert error.value.result["restored"]
    assert host.conns == host.original
    assert host.wires_during_capture is None


def test_capture_skips_restore_after_pre_dispatch_stale_refusal(rig):
    host, _ = rig
    read = grid_probe.host_call(host, TARGET, 5000)
    write = grid_probe.host_call(host, TARGET, 5000)
    rows, cables = asyncio.run(grid_probe.read_graph(read))
    names, _, duplicates = grid_probe.module_names(rows)
    source = grid_probe._source_row(rows, names, duplicates, "P: osc", "OUT")
    _, original, probing = grid_probe._plan_rewire(rows, cables, source, "OUT")
    rewire = grid_probe._Rewire(read, write, names, original, probing)

    # Independent user changes the Audio Out cables to match the probe wiring before listen() runs.
    independent = {(host.out1, "IN"): (host.osc, "OUT")}
    host.conns = dict(independent)
    capture = AsyncMock(return_value={"outcome": "applied"})

    with pytest.raises(BridgeError) as refused:
        asyncio.run(grid_probe._capture(rewire, capture))

    assert refused.value.error["reason"] == "target_changed"
    assert host.conns == independent
    assert len(host.sets()) == 1
    assert capture.await_count == 0


@pytest.mark.parametrize("was_playing", [False, True])
def test_probe_preserves_independent_cable_edit_on_stale_listen_refusal(rig, was_playing):
    host, _ = rig
    host.transport["playing"] = was_playing
    independent = {(host.out1, "IN"): (host.osc, "OUT")}
    original_set = host.h_connections_set

    def user_edits_before_write(params):
        host.conns = dict(independent)
        return original_set(params)

    host.h_connections_set = user_edits_before_write
    if was_playing:
        with pytest.raises(HostChanged) as changed:
            probe(host)
        assert (changed.value.result["outcome"], changed.value.result["reason"]) == ("not_applied", "target_changed")
        assert changed.value.result["transportStopped"] is True
        assert changed.value.result["cablesChanged"] == 0
        assert changed.value.result["restored"] is True
    else:
        with pytest.raises(BridgeError) as refused:
            probe(host)
        assert refused.value.error["reason"] == "target_changed"
    assert host.conns == independent
    assert len(host.sets()) == 1


def test_probe_skips_restore_on_confirmed_zero_dispatch_not_applied(rig):
    host, _ = rig
    independent = {(host.out1, "IN"): (host.osc, "OUT")}

    def zero_dispatch(_params):
        host.conns = dict(independent)
        return {"outcome": "not_applied", "reason": "deadline", "mutationDispatched": False, "written": 0}

    host.h_connections_set = zero_dispatch
    with pytest.raises(HostChanged) as changed:
        probe(host)
    assert (changed.value.result["outcome"], changed.value.result["reason"]) == ("not_applied", "deadline")
    assert host.conns == independent
    assert len(host.sets()) == 1


@pytest.mark.parametrize("uncertain", ["unknown", "cancelled"])
def test_probe_still_restores_on_uncertain_listen_outcome(rig, uncertain):
    host, _ = rig
    original_set = host.h_connections_set

    def uncertain_listen(params):
        if host.set_calls == 1:
            original_set({"connections": params["connections"][:1]})
            if uncertain == "unknown":
                return unknown_result("deadline", "slow")
            raise RuntimeError("interrupted mid-write")
        return original_set(params)

    host.h_connections_set = uncertain_listen
    if uncertain == "unknown":
        with pytest.raises(HostChanged) as changed:
            probe(host)
        assert (changed.value.result["outcome"], changed.value.result["reason"]) == ("unknown", "deadline")
    else:
        with pytest.raises(RuntimeError, match="interrupted mid-write"):
            probe(host)
    assert host.conns == host.original
    assert len(host.sets()) == 2


def test_probe_already_wired_skips_connections_set(rig):
    host, _ = rig
    host.conns = {(host.out1, "IN"): (host.osc, "OUT")}
    out = probe(host)
    assert out["outcome"] == "applied"
    assert out["cablesChanged"] == 0
    assert out["restored"] is True
    assert host.sets() == []

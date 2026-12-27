"""Interrupted audio writes through the public clients and the shared capture path."""

import asyncio
import contextlib
import json
from typing import Any
from unittest.mock import AsyncMock

import pytest
from fakes import SINK_LINKS, FakeBridge, FakePW, track_ref
from mcp.types import CallToolRequestParams

from bitwig_agent.audio import coreaudio, live, pipewire
from bitwig_agent.core import invoke
from bitwig_agent.errors import BridgeError, HostChanged, bridge_error
from bitwig_agent.frontends import cli, mcp

STOP, SEEK, PLAY = {"playing": False}, {"position": 0}, {"playing": True}
OUT, SPEAKER, SINK = "Bitwig Studio:out1", "speaker:left", "bwtest:playback_FL"


class InterruptedHost(FakeBridge):
    def __init__(self, turn, failure):
        super().__init__()
        self.turn = turn
        self.failure = failure
        self.writes = []

    async def call(self, method, params, timeout_ms=5000):
        if method == "transport.set":
            self.writes.append(params)
            if len(self.writes) == self.turn:
                if isinstance(self.failure, BaseException):
                    raise self.failure
                return self.failure
        result = await super().call(method, params, timeout_ms)
        if method == "status":
            result["instance"] = {"pid": 123}
        return result


@pytest.fixture(params=["linux", "darwin"])
def recorder(request, monkeypatch):
    recorder = AsyncMock()
    monkeypatch.setattr(live, "platform", request.param)
    monkeypatch.setattr(live, "sleep", AsyncMock())
    if request.param == "linux":
        monkeypatch.setattr(pipewire, "check_tools", lambda: None)
        monkeypatch.setattr(pipewire, "run", FakePW(SINK_LINKS).run)
        monkeypatch.setattr(pipewire, "Recorder", lambda *_: recorder)
    else:
        monkeypatch.setattr(coreaudio, "tap", lambda *_: contextlib.nullcontext(recorder))
    return recorder


@pytest.fixture
def take(tmp_path):
    return {"seconds": 1, "outPath": str(tmp_path / "capture.wav")}


@pytest.mark.anyio
async def test_inactive_engine_never_starts_a_recorder_or_writes(recorder, take):
    host = FakeBridge(engine=False)
    with pytest.raises(BridgeError) as error:
        await live.capture(host, take, 1000)
    assert error.value.error["reason"] == "engine_inactive"
    assert host.calls == [("status", {})]
    recorder.start.assert_not_awaited()


@pytest.mark.anyio
async def test_failed_final_stop_and_recorder_cleanup_preserve_both_errors(recorder, take):
    host = InterruptedHost(4, bridge_error("deadline", "Lost stop"))
    recorder.stop.side_effect = bridge_error("job_failed", "Lost recording")
    with pytest.raises(HostChanged) as error:
        await live.capture(host, take, 1000)
    result = error.value.result
    assert (result["outcome"], result["reason"]) == ("unknown", "deadline")
    assert "transport.get" in result["next"]
    assert result["captureError"]["reason"] == "job_failed"
    assert host.writes == [STOP, SEEK, PLAY, STOP]
    recorder.stop.assert_awaited_once()
    recorder.readback.assert_not_awaited()


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("turn", "expected"),
    [(1, [STOP]), (2, [STOP, SEEK]), (3, [STOP, SEEK, PLAY, STOP])],
)
async def test_only_a_possible_playback_needs_a_cleanup_stop(recorder, take, turn, expected):
    host = InterruptedHost(turn, {"outcome": "unknown", "reason": "deadline"})
    with pytest.raises(HostChanged) as caught:
        await live.capture(host, take, 1000)
    assert host.writes == expected
    recorder.stop.assert_awaited_once()
    assert caught.value.result["outcome"] == "unknown"
    assert "transport.get" in caught.value.result["next"]


@pytest.mark.anyio
@pytest.mark.parametrize("turn", [1, 3])
async def test_refused_transport_dispatch_needs_no_cleanup_stop(recorder, take, turn):
    host = InterruptedHost(turn, bridge_error("not_ready", "Offline"))
    with pytest.raises(BridgeError if turn == 1 else HostChanged):
        await live.capture(host, take, 1000)
    recorder.stop.assert_awaited_once()
    assert host.writes == [STOP, SEEK, PLAY][:turn]


def interrupt_links(monkeypatch, tmp_path, mode, failed_read, *, silent=False):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    monkeypatch.setattr(live, "platform", "linux")
    monkeypatch.setattr(pipewire, "check_tools", lambda: None)
    graph = FakePW({(OUT, SINK if mode == "restore" or silent else SPEAKER)}, sink=True)
    if mode == "restore":
        pipewire.save_state({OUT: [SPEAKER]})

    def run(args, timeout=5.0):
        result = graph.run(args, timeout)
        if args == ["pw-link", "-l"] and graph.calls.count(args) == failed_read:
            return 1, "", "read failed"
        return result

    monkeypatch.setattr(pipewire, "run", run)
    return graph


def changes(graph):
    return [args[1:] for args in graph.calls if args[0] == "pw-link" and args[1] not in ("-o", "-l")]


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("mode", "failed_read", "writes"),
    [
        ("silent", 2, [["-d", OUT, SPEAKER], [OUT, SINK]]),
        ("restore", 2, [[OUT, SPEAKER]]),
        ("restore", 3, [[OUT, SPEAKER], ["-d", OUT, SINK]]),
    ],
)
async def test_failed_route_verification_stops_batch_and_keeps_previous_links(
    monkeypatch, tmp_path, mode, failed_read, writes
):
    graph = interrupt_links(monkeypatch, tmp_path, mode, failed_read)
    host: Any = FakeBridge()
    calls = [{"method": "audio.route", "params": {"mode": mode}}, {"method": "transport.set", "params": PLAY}]
    response = await invoke.invoke("batch", {"calls": calls}, host)
    assert isinstance(response, invoke.Result)
    result = response.result
    assert changes(graph) == writes
    assert not host.calls
    assert pipewire.load_state() == {OUT: [SPEAKER]}
    first, skipped = result["entries"]
    assert result["outcome"] == first["outcome"] == "unknown"
    assert first["reason"] == "job_failed"
    assert "audio.route mode=status" in result["next"]
    assert skipped["reason"] == "not_reached"


@pytest.mark.anyio
@pytest.mark.parametrize("failed_read", [1, 2])
async def test_failed_read_without_any_route_change_remains_a_refusal(monkeypatch, tmp_path, failed_read):
    graph = interrupt_links(monkeypatch, tmp_path, "silent", failed_read, silent=True)
    host: Any = FakeBridge()
    response = await invoke.invoke("audio.route", {"mode": "silent"}, host)
    assert isinstance(response, invoke.Error)
    assert response.error["reason"] == "job_failed"
    assert not changes(graph)


@pytest.mark.anyio
@pytest.mark.parametrize("frontend", ["cli", "mcp"])
@pytest.mark.parametrize("command", ["route", "capture"])
async def test_interrupted_audio_recovery_hint_survives_clients(monkeypatch, tmp_path, frontend, command):
    host = InterruptedHost(1, {"outcome": "unknown", "reason": "deadline"})
    monkeypatch.setattr(invoke, "BridgeClient", lambda port: host)
    graph = interrupt_links(monkeypatch, tmp_path, "silent", 2)
    monkeypatch.setattr(pipewire, "prepare", lambda *_: contextlib.nullcontext(AsyncMock()))
    args = {"mode": "silent"} if command == "route" else {"seconds": 1, "outPath": str(tmp_path / "out.wav")}
    if frontend == "cli":
        out = await cli.execute(["audio", command, *(f"--{k}={v}" for k, v in args.items())], stdin=lambda: "")
        assert (out.code, out.stderr) == (3, "")
        result = json.loads(out.stdout)
    else:
        context: Any = None
        response = await mcp.call_tool(context, CallToolRequestParams(name=f"audio_{command}", arguments=args))
        assert response.is_error
        result = response.structured_content
    assert result["outcome"] == "unknown"
    if command == "route":
        assert "audio.route mode=status" in result["next"]
        assert changes(graph) == [["-d", OUT, SPEAKER], [OUT, SINK]]
    else:
        assert "transport.get" in result["next"]
        assert host.writes == [STOP]


@pytest.mark.anyio
async def test_cancelled_cleanup_stop_still_stops_recorder_and_restores_solo(recorder, take):
    solo_id = "00000000-0000-0000-0000-000000000001"
    host = InterruptedHost(4, asyncio.CancelledError())
    host.solo = {solo_id: False, "b": True}
    with pytest.raises(asyncio.CancelledError):
        await live.capture(host, {**take, "soloTrack": track_ref(solo_id)}, 1000)
    recorder.stop.assert_awaited_once()
    assert host.solo == {solo_id: False, "b": True}


T1 = "00000000-0000-0000-0000-000000000001"
T2 = "00000000-0000-0000-0000-000000000002"
T3 = "00000000-0000-0000-0000-000000000003"


@pytest.mark.anyio
async def test_apply_solo_host_changed_preserves_restore_failed_and_upgrades_unknown(recorder, take, monkeypatch):
    host = FakeBridge(solo={T1: False, T2: True})
    inner = host.call
    solo_sets: list[tuple[str, bool]] = []

    async def scripted(method, params, timeout_ms=5000):
        if method == "tracks.set":
            tid, want = params["target"]["id"], params["solo"]
            solo_sets.append((tid, want))
            if tid == T2 and want is False:
                return {"outcome": "not_applied", "reason": "host_refused", "message": "refused"}
            if tid == T1 and want is False:
                return {"outcome": "not_applied", "reason": "host_refused", "message": "restore refused"}
        return await inner(method, params, timeout_ms)

    monkeypatch.setattr(host, "call", scripted)
    with pytest.raises(HostChanged) as caught:
        await live.record(host, {**take, "soloTrack": track_ref(T1)}, 1000, recorder)
    result = caught.value.result
    assert result["outcome"] == "unknown"
    assert result["restoreFailed"][0]["ref"] == track_ref(T1)
    assert "tracks.set" in result["next"]
    assert result["transportStopped"] is False
    # T2 was confirmed not_applied so restore_solo only tries to put T1 back
    assert solo_sets == [(T1, True), (T2, False), (T1, False)]

    # If the very first solo write is confirmed not_applied, restore_solo makes no spurious write.
    solo_sets.clear()
    host_first = FakeBridge(solo={T1: False, T2: True})
    inner_first = host_first.call

    async def refuse_first(method, params, timeout_ms=5000):
        if method == "tracks.set":
            solo_sets.append((params["target"]["id"], params["solo"]))
            return {"outcome": "not_applied", "reason": "host_refused", "message": "refused"}
        return await inner_first(method, params, timeout_ms)

    monkeypatch.setattr(host_first, "call", refuse_first)
    with pytest.raises(HostChanged) as first_caught:
        await live.record(host_first, {**take, "soloTrack": track_ref(T1)}, 1000, recorder)
    assert first_caught.value.result["outcome"] == "not_applied"
    assert "restoreFailed" not in first_caught.value.result
    assert solo_sets == [(T1, True)]


@pytest.mark.anyio
async def test_host_changed_merges_stopped_tracks_transport_unsettled_and_restore_failed(recorder, take, monkeypatch):
    # Case 1: second launcher.stop returns not_applied after first succeeded
    host1 = FakeBridge(playing=[(T2, "Pad1"), (T3, "Pad2")], solo={T1: False, T2: False, T3: False})
    inner1 = host1.call

    async def stop_second_refused(method, params, timeout_ms=5000):
        if method == "launcher.stop" and params["target"]["id"] == T3:
            return {"outcome": "not_applied", "reason": "host_refused", "message": "cannot stop"}
        return await inner1(method, params, timeout_ms)

    monkeypatch.setattr(host1, "call", stop_second_refused)
    with pytest.raises(HostChanged) as caught1:
        await live.record(host1, {**take, "soloTrack": track_ref(T1), "stopOthers": True}, 1000, recorder)
    assert caught1.value.result["stoppedTracks"] == ["Pad1"]
    assert caught1.value.result["transportStopped"] is False
    assert caught1.value.result["outcome"] == "not_applied"

    # Case 2: play returns unknown, cleanup stop fails (unsettled), AND solo restore fails (restoreFailed)
    host2 = FakeBridge(playing=[(T2, "Pad1")], solo={T1: False, T2: True})
    inner2 = host2.call
    transport_calls = 0

    async def play_and_cleanup_fail(method, params, timeout_ms=5000):
        nonlocal transport_calls
        if method == "transport.set":
            transport_calls += 1
            if transport_calls == 3:
                return {"outcome": "unknown", "reason": "deadline", "message": "play timed out"}
            if transport_calls == 4:
                raise bridge_error("deadline", "stop timed out")
        if method == "tracks.set" and params["target"]["id"] == T1 and params["solo"] is False:
            raise bridge_error("deadline", "unsolo timed out")
        return await inner2(method, params, timeout_ms)

    monkeypatch.setattr(host2, "call", play_and_cleanup_fail)
    with pytest.raises(HostChanged) as caught2:
        await live.record(host2, {**take, "soloTrack": track_ref(T1), "stopOthers": True}, 1000, recorder)
    result = caught2.value.result
    assert result["outcome"] == "unknown"
    assert result["stoppedTracks"] == ["Pad1"]
    assert result["transportStopped"] is True
    assert result["captureError"]["message"] == "play timed out"
    assert result["message"] == "stop timed out"
    assert result["restoreFailed"][0]["ref"] == track_ref(T1)
    assert "transport.get" in result["next"]
    assert "tracks.set" in result["next"]

    # Case 3: pre-roll seek returns unknown (writes.unsettled is empty) AND solo restore fails -> keep both hints
    host3 = FakeBridge(solo={T1: False, T2: True})
    inner3 = host3.call

    async def seek_unknown_and_restore_fail(method, params, timeout_ms=5000):
        if method == "transport.set" and params == SEEK:
            return {"outcome": "unknown", "reason": "deadline", "message": "seek timed out"}
        if method == "tracks.set" and params["target"]["id"] == T1 and params["solo"] is False:
            raise bridge_error("deadline", "unsolo timed out")
        return await inner3(method, params, timeout_ms)

    monkeypatch.setattr(host3, "call", seek_unknown_and_restore_fail)
    with pytest.raises(HostChanged) as caught3:
        await live.record(host3, {**take, "soloTrack": track_ref(T1)}, 1000, recorder)
    result3 = caught3.value.result
    assert result3["outcome"] == "unknown"
    assert result3["transportStopped"] is True
    assert result3["restoreFailed"][0]["ref"] == track_ref(T1)
    assert "transport.get" in result3["next"]
    assert "tracks.set" in result3["next"]

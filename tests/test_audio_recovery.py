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

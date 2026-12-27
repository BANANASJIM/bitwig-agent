from __future__ import annotations

import asyncio
import gc
import json
import os
import pickle
import sys
from typing import Any, cast

import pytest
from audition_support import EXISTING, AuditionHost, Preset, file_insert
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.types import CallToolRequestParams

import bitwig_agent
from bitwig_agent import (
    AsyncBitwig,
    BridgeError,
    NotApplied,
    RunningJob,
    UnknownOutcome,
    connect,
    find_one,
    ref_of,
    song_intent,
    validate_batch,
)
from bitwig_agent.client import BridgeClient, HostClient, is_read_only
from bitwig_agent.core import batch as core_batch
from bitwig_agent.core import composed, views
from bitwig_agent.core import jobs as core_jobs
from bitwig_agent.core.invoke import Error, Result, Running, _ReadOnlyClient, _select_bridge, invoke, make_client
from bitwig_agent.errors import bridge_error
from bitwig_agent.frontends import cli, mcp
from bitwig_agent.frontends import python as py_frontend
from bitwig_agent.protocol import TOOLS
from bitwig_agent.protocol.tracks import EXAMPLE_TRACK

TRACK_B = {"kind": "track", "id": "22222222-2222-2222-2222-222222222222", "name": "Bass"}
CLIP_REF = {
    "kind": "clip",
    "track": EXAMPLE_TRACK,
    "lane": "main",
    "start": 0.0,
    "name": "Intro",
}
SLOT_REF = {
    "kind": "slot",
    "track": EXAMPLE_TRACK,
    "scene": {"kind": "scene", "index": 0, "name": "Scene 1"},
}
DEVICE_REF = {"kind": "device", "track": EXAMPLE_TRACK, "index": 0, "name": "Poly Grid"}
HIDDEN = sorted(name for name, spec in TOOLS.items() if not spec.expose)
NO_CONTEXT: Any = None


def _arranger_insert(track: dict[str, Any], start: float, length: float, name: str) -> dict[str, Any]:
    return {
        "method": "clips.insert",
        "params": {"to": {"track": track, "start": start}, "length": length, "name": name},
    }


def _song_view_payload(view_hash: str) -> dict[str, Any]:
    return {"level": 0, "source": {"viewHash": view_hash, "complete": True, "unknown": []}}


class FakeClient:
    def __init__(self, handler: Any = None, *, read_only: bool = False) -> None:
        self.calls: list[tuple[str, dict[str, Any], int]] = []
        self.handler = handler or (lambda method, params, timeout_ms: {"ok": True})
        self.read_only = read_only

    async def call(self, method: str, params: dict[str, Any], timeout_ms: int = 5000) -> dict[str, Any]:
        self.calls.append((method, dict(params), timeout_ms))
        outcome = self.handler(method, params, timeout_ms)
        if asyncio.iscoroutine(outcome):
            return cast(dict[str, Any], await outcome)
        return cast(dict[str, Any], outcome)


def _attr(obj: Any, name: str) -> Any:
    return getattr(obj, name)


def test_top_level_exports_and_unknown_attr(monkeypatch):
    expected_exports = (
        "AsyncBitwig",
        "Bitwig",
        "BridgeError",
        "NotApplied",
        "RunningJob",
        "UnknownOutcome",
        "__version__",
        "connect",
        "find_one",
        "ref_of",
        "song_intent",
        "validate_batch",
    )
    listed = dir(bitwig_agent)
    for name in expected_exports:
        assert hasattr(bitwig_agent, name)
        assert name in listed
    assert isinstance(bitwig_agent.__version__, str)
    assert bitwig_agent.__version__
    monkeypatch.setattr(
        bitwig_agent.metadata,
        "version",
        lambda _: (_ for _ in ()).throw(bitwig_agent.metadata.PackageNotFoundError("bitwig-agent")),
    )
    assert bitwig_agent.__version__ == "unknown"
    with pytest.raises(AttributeError):
        _attr(bitwig_agent, "not_a_real_export")


def test_error_properties_and_disjoint_outcome_exceptions():
    err = bridge_error(
        "target_changed",
        "Moved.",
        "tracks.list",
        fields={
            "current": EXAMPLE_TRACK,
            "observed": {"volume": 0.5},
            "entries": [{"code": "invalid_params"}],
            "alternatives": [{"methods": ["tracks.get"]}],
        },
        extra=1,
    )
    assert err.code == "stale"
    assert err.reason == "target_changed"
    assert err.message == "Moved."
    assert err.next == "tracks.list"
    assert err.details == {"extra": 1}
    assert err.current == EXAMPLE_TRACK
    assert err.observed == {"volume": 0.5}
    assert err.entries == [{"code": "invalid_params"}]
    assert err.alternatives == [{"methods": ["tracks.get"]}]
    restored = pickle.loads(pickle.dumps(err))
    assert restored.error == err.error

    na = NotApplied({"outcome": "not_applied", "reason": "busy", "message": "Held", "next": "status", "entries": []})
    assert na.reason == "busy"
    assert na.message == "Held"
    assert na.next == "status"
    assert na.entries == []
    assert str(na) == "busy: Held (next: status)"
    assert not isinstance(na, BridgeError)
    assert not isinstance(na, UnknownOutcome)
    restored_na = pickle.loads(pickle.dumps(na))
    assert restored_na.result == na.result
    assert str(restored_na) == str(na)

    unk = UnknownOutcome({"outcome": "unknown", "reason": "deadline", "message": "Late", "next": "transport.get"})
    assert unk.reason == "deadline"
    assert unk.message == "Late"
    assert unk.next == "transport.get"
    assert str(unk) == "deadline: Late (next: transport.get)"
    assert not isinstance(unk, BridgeError)
    assert not isinstance(unk, NotApplied)
    restored_unk = pickle.loads(pickle.dumps(unk))
    assert restored_unk.result == unk.result
    assert str(restored_unk) == str(unk)

    assert str(UnknownOutcome({"outcome": "unknown", "reason": "not_observed", "next": "tracks.get"})) == (
        "not_observed (next: tracks.get)"
    )
    assert str(NotApplied({"outcome": "not_applied", "reason": "busy", "message": "Busy"})) == "busy: Busy"
    assert str(UnknownOutcome({"outcome": "unknown", "message": "Only message"})) == "Only message"
    assert str(UnknownOutcome({"outcome": "unknown"})) == "unknown"
    assert str(NotApplied({"outcome": "not_applied"})) == "not_applied"


def test_song_intent_helper_exports_valid_intent():
    sample_view = {
        "level": 0,
        "song": {
            "bpm": 128.0,
            "timeSignature": "4/4",
            "originBeat": 0.0,
            "bars": 8.0,
            "key": {"declared": {"root": "A♯ / B♭", "scale": "Major", "spec": "Bb:ionian"}},
        },
        "sections": [{"name": "verse", "startBar": 1, "bars": 4, "marker": {"kind": "marker", "index": 0}}],
        "tracks": [{"name": "Lead", "type": "Instrument", "ref": EXAMPLE_TRACK}],
    }
    doc = song_intent(sample_view)
    assert doc["intent"] == 1
    assert doc["song"] == {"bpm": 128.0, "timeSignature": "4/4", "key": "Bb:ionian", "bars": 8}
    assert doc["sections"] == [{"name": "verse", "bars": "1-4"}]
    assert doc["tracks"] == {"Lead": {"kind": "instrument"}}


def test_running_job_properties():
    job = RunningJob(
        {
            "job": {
                "id": "render:1:1",
                "method": "export.audio",
                "state": "running",
                "progress": {"phase": "rendering"},
            },
            "next": "jobs.get",
        }
    )
    assert isinstance(job, dict)
    assert job.id == "render:1:1"
    assert job.method == "export.audio"
    assert job.progress == {"phase": "rendering"}
    assert job.next == "jobs.get"


def test_sync_lifecycle_lazy_enter_runner_reuse_and_close():
    loops: list[int] = []

    async def capture_loop(method: str, params: dict[str, Any], timeout_ms: int) -> dict[str, Any]:
        loops.append(id(asyncio.get_running_loop()))
        return {"tracks": []}

    fake = FakeClient(capture_loop)
    with connect(client=fake) as bw:
        assert bw._runner is None
        assert bw.read_only is False
        assert bw.allow_local_files is True
        assert "tracks.list" in bw.help()["tools"]
        assert bw._runner is None
        assert bw.tracks.list() == {"tracks": []}
        assert bw.tracks.list() == {"tracks": []}
        assert len(loops) == 2
        assert loops[0] == loops[1]
    assert bw._runner is None
    with pytest.raises(RuntimeError, match="closed"):
        bw.tracks.list()


def test_sync_client_gc_closes_runner_and_explicit_close_detaches_finalizer():
    bw = connect(client=FakeClient(lambda *_: {"tracks": []}))
    assert bw.tracks.list() == {"tracks": []}
    runner = bw._runner
    finalizer = bw._runner_finalizer
    assert runner is not None
    assert finalizer is not None
    loop = runner.get_loop()
    assert finalizer.alive
    assert not loop.is_closed()
    del runner
    del bw
    gc.collect()
    assert loop.is_closed()
    assert not finalizer.alive

    bw2 = connect(client=FakeClient(lambda *_: {"tracks": []}))
    assert bw2.tracks.list() == {"tracks": []}
    runner2 = bw2._runner
    finalizer2 = bw2._runner_finalizer
    assert runner2 is not None
    assert finalizer2 is not None
    loop2 = runner2.get_loop()
    bw2.close()
    assert bw2._runner_finalizer is None
    assert not finalizer2.alive
    assert loop2.is_closed()


@pytest.mark.anyio
async def test_sync_client_refuses_running_event_loop():
    fake = FakeClient()
    with connect(client=fake) as bw, pytest.raises(RuntimeError, match="AsyncBitwig"):
        bw.tracks.list()
    assert fake.calls == []


def test_envelope_mappings_and_disjoint_catching():
    answers: dict[str, Any] = {
        "tracks.list": {"tracks": [{"name": "Lead", "ref": EXAMPLE_TRACK}]},
        "transport.set": {"outcome": "applied", "verification": "api_readback"},
        "tracks.set": {"outcome": "not_applied", "reason": "busy", "message": "Busy"},
        "tracks.select": {"outcome": "unknown", "reason": "not_observed", "next": "tracks.get"},
        "export.audio": {
            "job": {
                "id": "render:1:1",
                "method": "export.audio",
                "state": "running",
                "progress": {"phase": "rendering"},
            },
            "next": "jobs.get",
        },
    }
    fake = FakeClient(lambda method, params, timeout_ms: answers[method])
    with connect(client=fake) as bw:
        assert bw.tracks.list()["tracks"][0]["name"] == "Lead"
        assert bw.transport.set(tempo=120.0)["outcome"] == "applied"
        assert isinstance(bw.invoke("tracks.list"), Result)
        assert isinstance(bw.invoke("tracks.set", target=EXAMPLE_TRACK, mute=True), Result)
        assert isinstance(bw.invoke("transport.set", tempo=10), Error)
        running = bw.export.audio(
            sources=["master"],
            directory="/tmp",
            baseName="Mix",
            start=0,
            end=4,
            fileType="wav",
        )
        assert isinstance(running, RunningJob)
        assert running.id == "render:1:1"
        assert isinstance(
            bw.invoke(
                "export.audio",
                sources=["master"],
                directory="/tmp",
                baseName="Mix",
                start=0,
                end=4,
                fileType="wav",
            ),
            Running,
        )

        def run_not_applied() -> None:
            try:
                bw.tracks.set(target=EXAMPLE_TRACK, mute=True)
            except BridgeError:
                pytest.fail("NotApplied must not be caught by except BridgeError")

        def run_unknown() -> None:
            try:
                bw.tracks.select(target=EXAMPLE_TRACK)
            except BridgeError:
                pytest.fail("UnknownOutcome must not be caught by except BridgeError")

        with pytest.raises(NotApplied) as caught_na:
            run_not_applied()
        assert caught_na.value.reason == "busy"
        with pytest.raises(UnknownOutcome) as caught_unk:
            run_unknown()
        assert caught_unk.value.reason == "not_observed"
        assert caught_unk.value.next == "tracks.get"
        with pytest.raises(BridgeError) as caught_err:
            bw.transport.set(tempo=5)
        assert caught_err.value.code == "invalid_params"


def test_keyboard_interrupt_during_write_becomes_unknown_and_reads_reraise():
    def interrupt(method: str, params: dict[str, Any], timeout_ms: int) -> dict[str, Any]:
        raise KeyboardInterrupt

    fake = FakeClient(interrupt)
    with connect(client=fake) as bw:
        with pytest.raises(UnknownOutcome) as caught:
            bw.transport.set(tempo=120.0)
        assert caught.value.reason == "cancelled"
        assert caught.value.next == "transport.get"
        assert len(fake.calls) == 1
        env = bw.invoke("transport.set", tempo=120.0)
        assert isinstance(env, Result)
        assert env.result["outcome"] == "unknown"
        assert env.result["reason"] == "cancelled"
        with pytest.raises(KeyboardInterrupt):
            bw.tracks.list()


def test_zero_retries_on_write_transport_timeout():
    async def run_test() -> None:
        connections = 0
        release = asyncio.Event()

        async def slow_handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            nonlocal connections
            connections += 1
            await reader.readline()
            try:
                await release.wait()
            finally:
                writer.close()

        server = await asyncio.start_server(slow_handler, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        async with server:
            try:
                async with AsyncBitwig(port, response_grace_seconds=0.05) as bw:
                    with pytest.raises(UnknownOutcome) as caught:
                        await bw.transport.set(tempo=120.0, timeoutMs=100)
                    assert caught.value.reason == "deadline"
                    assert caught.value.next == "transport.get"
                    assert connections == 1
            finally:
                release.set()

    asyncio.run(run_test())


def test_namespaces_keyword_unescaping_hidden_and_suggestions():
    fake = FakeClient(lambda method, params, timeout_ms: {"outcome": "applied", "verification": "native_readback"})
    with connect(client=fake) as bw:
        bw.clips.copy(from_=CLIP_REF, to={"track": EXAMPLE_TRACK, "start": 8})
        assert fake.calls[-1][0] == "clips.copy"
        assert fake.calls[-1][1]["from"] == CLIP_REF

        bw.clips.fades.set(target=CLIP_REF, in_={"length": 0.5})
        assert fake.calls[-1][0] == "clips.fades.set"
        assert fake.calls[-1][1]["in"] == {"length": 0.5}

        bw.automation.points.set(
            target={"kind": "parameter", "owner": {"kind": "transport"}, "id": "tempo"},
            points=[{"beat": 0.0, "value": 0.5}],
        )
        assert fake.calls[-1][0] == "automation.points.set"

        bw.call("transport.set", {"tempo": 120.0})
        assert fake.calls[-1][0] == "transport.set"
        assert fake.calls[-1][1] == {"tempo": 120.0}

        with pytest.raises(TypeError, match="Duplicate"):
            bw.call("clips.copy", {"from": CLIP_REF}, from_=CLIP_REF)
        with pytest.raises(TypeError, match="mapping"):
            bw.call("tracks.list", cast(Any, "bad"))

        assert "import_" in dir(bw.clips)
        assert "tracks" in dir(bw)
        with pytest.raises(AttributeError, match="did you mean"):
            _attr(bw.tracks, "lst")
        with pytest.raises(AttributeError):
            _attr(bw.tracks, "list_")
        with pytest.raises(AttributeError):
            _attr(bw, "_nonexistent")

        def resolve_hidden(dotted: str) -> Any:
            obj: Any = bw
            for part in dotted.split("."):
                obj = getattr(obj, part)
            return obj

        for hidden in HIDDEN:
            with pytest.raises(AttributeError):
                resolve_hidden(hidden)
            with pytest.raises(BridgeError) as caught:
                bw.call(hidden, {})
            assert caught.value.code == "unknown_method"


def test_clips_import_keyword_unescaping(monkeypatch):
    seen: list[tuple[str, dict[str, Any]]] = []

    async def fake_import(client: Any, args: dict[str, Any], timeout_ms: int) -> dict[str, Any]:
        seen.append(("clips.import", dict(args)))
        return {"outcome": "applied", "verification": "api_readback"}

    monkeypatch.setitem(composed.HANDLERS, "clips.import", fake_import)
    with connect(client=FakeClient()) as bw:
        res = bw.clips.import_(path="/tmp/a.mid", to=SLOT_REF)
        assert res["outcome"] == "applied"
    assert seen == [("clips.import", {"path": "/tmp/a.mid", "to": SLOT_REF})]


def test_help_and_validate_batch_offline():
    fake = FakeClient()
    with connect(client=fake) as bw:
        listing = bw.help()
        assert "outcomes" in listing["topics"]
        assert "tracks.list" in listing["tools"]
        assert "unknown" in bw.help("outcomes")["text"]
        assert bw.help("tracks.list")["tool"] == "tracks.list"
        with pytest.raises(BridgeError) as bad_topic:
            bw.help("no_such_topic")
        assert bad_topic.value.code == "invalid_params"

        valid = [
            {"method": "tracks.set", "params": {"target": EXAMPLE_TRACK, "mute": True}},
            {"method": "transport.set", "params": {"tempo": 120.0}},
        ]
        assert bw.validate_batch(valid) == {"valid": True, "calls": 2}
        assert validate_batch(valid) == {"valid": True, "calls": 2}

        with pytest.raises(BridgeError) as empty_err:
            validate_batch([])
        assert empty_err.value.code == "invalid_params"

        overlap = [_arranger_insert(EXAMPLE_TRACK, 0, 8, "A"), _arranger_insert(EXAMPLE_TRACK, 4, 8, "B")]
        with pytest.raises(BridgeError) as overlap_err:
            bw.validate_batch(overlap)
        assert (overlap_err.value.code, overlap_err.value.reason) == ("conflict", "overlap")
        assert overlap_err.value.entries is not None
        assert overlap_err.value.entries[1]["reason"] == "overlap"
    assert fake.calls == []


def test_sync_and_async_batcher_recording_dispatch_and_abort(monkeypatch):
    monkeypatch.setitem(
        composed.HANDLERS, "song.view", lambda client, args, timeout_ms: asyncio.sleep(0, _song_view_payload("abc123"))
    )

    fake = FakeClient(lambda method, params, timeout_ms: {"outcome": "applied", "verification": "native_readback"})
    with connect(client=fake) as bw:
        with bw.batcher(expectViewHash="abc123", timeoutMs=5000) as b:
            assert "tracks" in dir(b)
            b.tracks.set(target=EXAMPLE_TRACK, mute=True)
            b.call("transport.set", tempo=128.0)
            assert len(fake.calls) == 0
            assert len(b.calls) == 2
        assert b.result is not None
        assert b.result["outcome"] == "applied"
        assert [m for m, _, _ in fake.calls] == ["tracks.set", "transport.set"]

        fake.calls.clear()
        with bw.batcher() as empty:
            pass
        assert empty.result is None
        assert fake.calls == []

        aborted = bw.batcher()

        def abort_sync() -> None:
            with aborted:
                aborted.transport.set(tempo=130.0)
                raise ValueError("boom")

        with pytest.raises(ValueError, match="boom"):
            abort_sync()
        assert aborted.result is None
        assert fake.calls == []

    async def check_async() -> None:
        fake.calls.clear()
        async with AsyncBitwig(client=fake) as abw:
            assert abw.read_only is False
            assert abw.allow_local_files is True
            assert "tracks" in dir(abw)
            assert abw.validate_batch([{"method": "transport.set", "params": {"tempo": 120.0}}]) == {
                "valid": True,
                "calls": 1,
            }
            async with abw.batcher(expectViewHash="abc123") as ab:
                ab.tracks.set(target=EXAMPLE_TRACK, mute=False)
                assert fake.calls == []
            assert ab.result is not None
            assert ab.result["outcome"] == "applied"
            assert [m for m, _, _ in fake.calls] == ["tracks.set"]

            fake.calls.clear()
            ab2 = abw.batcher()

            async def abort_async() -> None:
                async with ab2:
                    ab2.transport.set(tempo=120.0)
                    raise RuntimeError("abort")

            with pytest.raises(RuntimeError, match="abort"):
                await abort_async()
            assert ab2.result is None
            assert fake.calls == []

    asyncio.run(check_async())


def test_batch_expect_view_hash_match_mismatch_and_view_error(monkeypatch):
    current_hash = "h1"

    async def fake_song_view(client: Any, args: dict[str, Any], timeout_ms: int) -> dict[str, Any]:
        assert args == {"level": 0}
        if current_hash == "ERROR":
            raise bridge_error("not_ready", "Project still loading.")
        return _song_view_payload(current_hash)

    monkeypatch.setitem(composed.HANDLERS, "song.view", fake_song_view)
    fake = FakeClient(lambda method, params, timeout_ms: {"outcome": "applied", "verification": "api_readback"})

    with connect(client=fake) as bw:
        ok = bw.batch(calls=[{"method": "transport.set", "params": {"tempo": 120.0}}], expectViewHash="h1")
        assert ok["outcome"] == "applied"
        assert [m for m, _, _ in fake.calls] == ["transport.set"]

        fake.calls.clear()
        current_hash = "h2"
        with pytest.raises(BridgeError) as stale:
            bw.batch(calls=[{"method": "transport.set", "params": {"tempo": 120.0}}], expectViewHash="h1")
        assert (stale.value.code, stale.value.reason) == ("stale", "target_changed")
        assert stale.value.observed == {"viewHash": "h2"}
        assert fake.calls == []

        current_hash = "ERROR"
        with pytest.raises(BridgeError) as read_err:
            bw.batch(calls=[{"method": "transport.set", "params": {"tempo": 120.0}}], expectViewHash="h1")
        assert read_err.value.reason == "not_ready"
        assert fake.calls == []


def test_wait_follows_running_job_and_handles_outcomes(clock):
    running = {
        "job": {"id": "render:1:1", "method": "export.audio", "state": "running", "progress": {"phase": "rendering"}},
        "next": "jobs.get",
    }
    replies = iter(
        [
            running,
            {
                "job": {"id": "render:1:1", "method": "export.audio", "state": "completed"},
                "outcome": "applied",
                "verification": "file_readback",
            },
        ]
    )
    fake = FakeClient(lambda method, params, timeout_ms: next(replies))
    with connect(client=fake) as bw:
        settled = bw.wait(running, timeoutMs=5000)
        assert settled["outcome"] == "applied"
        assert len(fake.calls) == 2

        already = bw.wait({"outcome": "applied", "verification": "api_readback"})
        assert already["outcome"] == "applied"

        with pytest.raises(UnknownOutcome):
            bw.wait({"outcome": "unknown", "reason": "not_observed"})
        with pytest.raises(BridgeError) as bad_wait:
            bw.wait(running, timeoutMs=0)
        assert bad_wait.value.code == "invalid_params"

    still_fake = FakeClient(lambda method, params, timeout_ms: running)
    with connect(client=still_fake) as bw:
        still = bw.wait(running, timeoutMs=500)
        assert isinstance(still, RunningJob)
        assert still.id == "render:1:1"


def test_read_only_mode_python_and_bridge_client(tmp_path, monkeypatch):
    fake = FakeClient(lambda method, params, timeout_ms: {"tracks": []})
    with connect(client=fake, read_only=True) as bw:
        assert bw.tracks.list() == {"tracks": []}
        for method, params in (
            ("tracks.set", {"target": EXAMPLE_TRACK, "mute": True}),
            ("batch", {"calls": [{"method": "transport.set", "params": {"tempo": 120.0}}]}),
            ("notes.get", {"target": CLIP_REF}),
            ("presets.audition", {}),
            ("audio.capture", {}),
            ("audio.route", {}),
            ("grid.probe", {}),
            ("grid.apply", {}),
            ("project.analyzeTree", {}),
        ):
            with pytest.raises(BridgeError) as exc:
                bw.call(method, params)
            assert (exc.value.code, exc.value.reason) == ("refused", "read_only"), method

    done_id = "20261222T010203000000Z-deadbeef"
    pending_id = "20261222T010204000000Z-cafebabe"
    run_dir = tmp_path / "cache" / "proj" / done_id
    run_dir.mkdir(parents=True)
    (run_dir / "result.json").write_text(
        json.dumps({"outcome": "applied", "verification": "file_readback", "runId": done_id, "ranked": []}),
        encoding="utf-8",
    )
    (run_dir / "tree.json").write_text(json.dumps({"runId": done_id, "nodes": []}), encoding="utf-8")
    pending_dir = tmp_path / "cache" / "proj" / pending_id
    pending_dir.mkdir(parents=True)
    (pending_dir / "pending.json").write_text(json.dumps({"args": {}}), encoding="utf-8")

    with connect(client=fake, read_only=True) as bw:
        stored = bw.project.analyzeTree(run=done_id, cacheDir=str(tmp_path / "cache"))
        assert stored["stored"] is True
        with pytest.raises(BridgeError) as pending_err:
            bw.project.analyzeTree(run=pending_id, cacheDir=str(tmp_path / "cache"))
        assert pending_err.value.reason == "read_only"
        with pytest.raises(BridgeError) as invalid_run:
            bw.project.analyzeTree(run="bad", cacheDir=str(tmp_path / "cache"))
        assert invalid_run.value.code == "invalid_params"

    called_local: list[str] = []

    async def fake_local(client: Any, args: dict[str, Any], timeout_ms: int) -> dict[str, Any]:
        called_local.append("ok")
        return {"outcome": "applied", "verification": "file_readback"}

    monkeypatch.setitem(composed.HANDLERS, "grid.render", fake_local)
    with connect(client=fake, read_only=True, allow_local_files=True) as bw_allow:
        assert bw_allow.grid.render(target=DEVICE_REF, outPath="/tmp/grid.svg")["outcome"] == "applied"
    assert called_local == ["ok"]

    with connect(client=fake, read_only=True, allow_local_files=False) as bw_deny:
        for method in ("audio.excerpt", "audio.ab", "audio.exportReference", "grid.render"):
            with pytest.raises(BridgeError) as local_err:
                bw_deny.call(method, {})
            assert (local_err.value.code, local_err.value.reason) == ("refused", "read_only"), method

    ro_client = make_client(61172, read_only=True)
    assert isinstance(ro_client, BridgeClient)
    assert ro_client.read_only is True
    ro_grace = make_client(61172, response_grace_seconds=0.5, read_only=True)
    assert ro_grace.response_grace_seconds == 0.5
    with pytest.raises(BridgeError) as direct_err:
        asyncio.run(ro_client.call("transport.set", {"tempo": 120.0}))
    assert (direct_err.value.code, direct_err.value.reason) == ("refused", "read_only")
    with pytest.raises(BridgeError) as notes_err:
        asyncio.run(ro_client.call("notes.get", {"target": CLIP_REF}))
    assert (notes_err.value.code, notes_err.value.reason) == ("refused", "read_only")
    env_from_client = asyncio.run(invoke("transport.set", {"tempo": 120.0}, ro_client))
    assert isinstance(env_from_client, Error)
    assert env_from_client.error["reason"] == "read_only"


def test_find_one_and_ref_of_fail_closed():
    rows = [
        {"name": "Lead", "ref": EXAMPLE_TRACK},
        {"name": "Bass", "ref": TRACK_B},
    ]
    assert find_one(rows, name="Bass")["ref"] == TRACK_B
    assert find_one([{"ref": EXAMPLE_TRACK}], name="Lead")["ref"] == EXAMPLE_TRACK
    assert find_one([{"other": 1}, {"name": "Lead", "ref": EXAMPLE_TRACK}], name="Lead")["ref"] == EXAMPLE_TRACK
    with pytest.raises(LookupError, match="No row"):
        find_one(rows, name="Missing")
    with pytest.raises(LookupError, match="Ambiguous"):
        find_one([*rows, {"name": "Bass", "ref": TRACK_B}], name="Bass")

    assert ref_of({"tracks": rows, "window": {"complete": True}}, "Lead") == EXAMPLE_TRACK
    assert ref_of(rows, "Bass") == TRACK_B
    assert ref_of({"clips": [{"name": "Intro", "ref": CLIP_REF}], "markers": []}, "Intro", key="clips") == CLIP_REF

    with pytest.raises(LookupError, match="multiple row lists"):
        ref_of({"clips": rows, "markers": rows}, "Lead")
    with pytest.raises(LookupError, match="no row list"):
        ref_of({"status": "ok"}, "Lead")
    with pytest.raises(LookupError, match="no row list under"):
        ref_of({"tracks": rows}, "Lead", key="missing")
    with pytest.raises(LookupError, match="carries no ref"):
        ref_of([{"name": "NoRef"}], "NoRef")
    with pytest.raises(TypeError, match="result mapping"):
        ref_of(rows, "Lead", key="tracks")


@pytest.mark.anyio
async def test_cli_read_only_and_batch_check_and_expect_view_hash(host, monkeypatch, tmp_path):
    monkeypatch.setenv("BITWIG_AGENT_PORT", str(host.port))
    host.reply = lambda req: {"id": req["id"], "result": {"tracks": []}}

    ok_read = await cli.execute(["--read-only", "tracks", "list"])
    assert ok_read.code == 0
    assert host.connections == 1

    blocked = await cli.execute(["--read-only", "transport", "set", "--tempo=120"])
    assert blocked.code == 1
    assert json.loads(blocked.stderr)["reason"] == "read_only"
    assert host.connections == 1

    valid_lines = json.dumps({"method": "transport.set", "params": {"tempo": 120.0}}) + "\n"
    blocked_batch = await cli.execute(["--read-only", "batch"], stdin=lambda: valid_lines)
    assert blocked_batch.code == 1
    assert json.loads(blocked_batch.stderr)["reason"] == "read_only"
    assert host.connections == 1

    checked_ok = await cli.execute(["batch", "--check"], stdin=lambda: valid_lines)
    assert checked_ok.code == 0
    assert json.loads(checked_ok.stdout) == {"valid": True, "calls": 1}
    assert host.connections == 1

    overlap_file = tmp_path / "overlap.jsonl"
    overlap_file.write_text(
        "\n".join(
            [
                json.dumps(_arranger_insert(EXAMPLE_TRACK, 0, 8, "A")),
                json.dumps(_arranger_insert(EXAMPLE_TRACK, 4, 8, "B")),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    checked_bad = await cli.execute(["batch", "--check", f"@{overlap_file}"])
    assert checked_bad.code == 2
    bad_err = json.loads(checked_bad.stderr)
    assert (bad_err["code"], bad_err["reason"]) == ("conflict", "overlap")
    assert len(bad_err["entries"]) == 2
    assert host.connections == 1

    bad_opts = await cli.execute(["batch", "--expectViewHash"])
    assert bad_opts.code == 2
    dup_opts = await cli.execute(["batch", "--expectViewHash=a", "--expectViewHash=b"])
    assert dup_opts.code == 2
    dup_src = await cli.execute(["batch", "-", "-"])
    assert dup_src.code == 2

    monkeypatch.setitem(
        composed.HANDLERS,
        "song.view",
        lambda client, args, timeout_ms: asyncio.sleep(0, _song_view_payload("actual-hash")),
    )
    stale = await cli.execute(["batch", "--expectViewHash", "wrong-hash"], stdin=lambda: valid_lines)
    assert stale.code == 1
    assert json.loads(stale.stderr)["reason"] == "target_changed"
    assert host.connections == 1


@pytest.mark.anyio
async def test_mcp_read_only_hides_writes_and_refuses_mutations(host, monkeypatch):
    monkeypatch.setenv("BITWIG_AGENT_PORT", str(host.port))
    listed = await mcp.list_tools(NO_CONTEXT, None, read_only=True)
    names = {tool.name for tool in listed.tools}
    assert {"tracks_list", "song_view", "status", "help", "grid_render", "audio_excerpt"} <= names
    for forbidden in (
        "tracks_set",
        "transport_set",
        "batch",
        "notes_get",
        "clips_insert",
        "grid_apply",
        "grid_probe",
        "audio_capture",
        "audio_route",
        "presets_audition",
        "project_analyzeTree",
    ):
        assert forbidden not in names

    refused = await mcp.call_tool(
        NO_CONTEXT,
        CallToolRequestParams(name="transport_set", arguments={"tempo": 120.0}),
        read_only=True,
    )
    assert refused.is_error is True
    assert refused.structured_content is not None
    assert (refused.structured_content["code"], refused.structured_content["reason"]) == ("refused", "read_only")
    assert host.connections == 0

    params = StdioServerParameters(
        command=sys.executable,
        args=["-c", "from bitwig_agent.frontends.mcp import main; main(['--read-only'])"],
        env=dict(os.environ, BITWIG_AGENT_PORT=str(host.port)),
    )
    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
        await session.initialize()
        tools = {tool.name for tool in (await session.list_tools()).tools}
        assert "tracks_list" in tools
        assert "tracks_set" not in tools
        assert "batch" not in tools
        call_res = await session.call_tool("transport_set", {"tempo": 120.0})
        assert call_res.is_error is True
        assert call_res.structured_content is not None
        assert call_res.structured_content["reason"] == "read_only"
    assert host.connections == 0


def test_core_batch_validate_batch_direct():
    assert core_batch.validate_batch([{"method": "transport.set", "params": {"tempo": 120.0}}]) is None
    err = core_batch.validate_batch([{"method": "tracks.list"}])
    assert err is not None
    assert err.error["code"] == "invalid_params"


def test_audio_analyze_spectrogram_blocked_when_read_only_and_local_files_disabled(monkeypatch):
    seen_calls: list[dict[str, Any]] = []

    async def fake_analyze(client: Any, args: dict[str, Any], timeout_ms: int) -> dict[str, Any]:
        seen_calls.append(dict(args))
        return {"mode": args["mode"], "peak": 0.5}

    monkeypatch.setitem(composed.HANDLERS, "audio.analyze", fake_analyze)
    fake = FakeClient()
    spec_args: dict[str, Any] = {"path": "/tmp/a.wav", "mode": "bands", "spectrogramPath": "/tmp/spec.png"}
    plain_args: dict[str, Any] = {"path": "/tmp/a.wav", "mode": "level"}

    with connect(client=fake, read_only=True, allow_local_files=False) as bw_deny:
        with pytest.raises(BridgeError) as denied:
            bw_deny.audio.analyze(path="/tmp/a.wav", mode="bands", spectrogramPath="/tmp/spec.png")
        assert (denied.value.code, denied.value.reason) == ("refused", "read_only")
        assert "spectrogramPath" in denied.value.message
        assert bw_deny.audio.analyze(path="/tmp/a.wav", mode="level") == {"mode": "level", "peak": 0.5}

    with connect(client=fake, read_only=True, allow_local_files=True) as bw_allow:
        assert bw_allow.audio.analyze(path="/tmp/a.wav", mode="bands", spectrogramPath="/tmp/spec.png") == {
            "mode": "bands",
            "peak": 0.5,
        }

    direct_env = asyncio.run(invoke("audio.analyze", spec_args, read_only=True, allow_local_files=False))
    assert isinstance(direct_env, Error)
    assert direct_env.error["reason"] == "read_only"

    mcp_res = asyncio.run(
        mcp.call_tool(
            NO_CONTEXT,
            CallToolRequestParams(name="audio_analyze", arguments=spec_args),
            read_only=True,
            allow_local_files=False,
        )
    )
    assert mcp_res.is_error is True
    assert mcp_res.structured_content is not None
    assert (mcp_res.structured_content["code"], mcp_res.structured_content["reason"]) == ("refused", "read_only")
    assert seen_calls == [plain_args, spec_args]


def test_python_wait_resumes_composed_runs_and_raw_dicts(monkeypatch, clock):
    run_id = "20261222T010203000000Z-deadbeef"
    tree_running: dict[str, Any] = {
        "job": {"id": "render:1", "method": "export.audio", "state": "running"},
        "runId": run_id,
        "next": f"project.analyzeTree run={run_id} cacheDir=/tmp/tree",
    }
    tree_done: dict[str, Any] = {"runId": run_id, "findings": [], "nodes": []}
    tree_calls: list[dict[str, Any]] = []
    tree_replies = iter([tree_running, tree_done, tree_done])

    async def fake_tree(client: Any, args: dict[str, Any], timeout_ms: int) -> dict[str, Any]:
        tree_calls.append(dict(args))
        return next(tree_replies)

    audition_running: dict[str, Any] = {
        "job": {"id": "render:2", "method": "export.audio", "state": "running"},
        "runId": run_id,
        "next": f"presets.audition run={run_id} directory=/tmp/aud",
    }
    audition_done: dict[str, Any] = {"outcome": "applied", "runId": run_id, "items": []}
    audition_calls: list[dict[str, Any]] = []
    audition_replies = iter([audition_running, audition_done, audition_done])

    async def fake_audition(client: Any, args: dict[str, Any], timeout_ms: int) -> dict[str, Any]:
        audition_calls.append(dict(args))
        return next(audition_replies)

    monkeypatch.setitem(composed.HANDLERS, "project.analyzeTree", fake_tree)
    monkeypatch.setitem(composed.HANDLERS, "presets.audition", fake_audition)
    fake = FakeClient()

    with connect(client=fake) as bw:
        started = bw.project.analyzeTree(cacheDir="/tmp/tree", limit=5, start=0)
        assert isinstance(started, RunningJob)
        assert started.method == "project.analyzeTree"
        assert started.params == {"cacheDir": "/tmp/tree", "limit": 5, "start": 0}
        assert bw.wait(started) == tree_done
        assert bw.wait(dict(tree_running)) == tree_done

    assert tree_calls == [
        {"cacheDir": "/tmp/tree", "limit": 5, "start": 0},
        {"run": run_id, "cacheDir": "/tmp/tree", "limit": 5},
        {"run": run_id, "cacheDir": "/tmp/tree"},
    ]

    async def run_async_audition() -> None:
        async with AsyncBitwig(client=fake) as abw:
            started_aud = await abw.presets.audition(
                directory="/tmp/aud",
                limit=10,
                items=[{"insert": {"kind": "file", "path": "/tmp/a.bwpreset"}}],
            )
            assert isinstance(started_aud, RunningJob)
            assert started_aud.method == "presets.audition"
            assert await abw.wait(started_aud) == audition_done
            assert await abw.wait(dict(audition_running)) == audition_done

    asyncio.run(run_async_audition())
    assert audition_calls == [
        {"directory": "/tmp/aud", "limit": 10, "items": [{"insert": {"kind": "file", "path": "/tmp/a.bwpreset"}}]},
        {"run": run_id, "directory": "/tmp/aud", "limit": 10},
        {"run": run_id, "directory": "/tmp/aud"},
    ]

    still_calls: list[tuple[dict[str, Any], int]] = []

    async def always_running(client: Any, args: dict[str, Any], timeout_ms: int) -> dict[str, Any]:
        still_calls.append((dict(args), timeout_ms))
        return tree_running

    monkeypatch.setitem(composed.HANDLERS, "project.analyzeTree", always_running)
    with connect(client=fake) as bw:
        still = bw.wait(dict(tree_running), timeoutMs=500)
        assert isinstance(still, RunningJob)
        assert still.method == "project.analyzeTree"
        assert len(still_calls) == 1
        assert still_calls[0][1] == 500
        acked: dict[str, Any] = {**tree_running, "job": {**dict(tree_running["job"]), "acknowledged": True}}
        assert bw.wait(acked) == acked
        assert len(still_calls) == 1


def test_python_wait_resolves_running_job_method_and_caps_default_follow_budget(monkeypatch):
    run_id = "20261222T010203000000Z-deadbeef"
    tree_running: dict[str, Any] = {
        "job": {"id": "render:1", "method": "export.audio", "state": "running"},
        "runId": run_id,
        "next": f"project.analyzeTree run={run_id} cacheDir=/tmp/tree",
    }
    audition_running: dict[str, Any] = {
        "job": {"id": "render:2", "method": "export.audio", "state": "running"},
        "runId": run_id,
        "next": f"presets.audition run={run_id} directory=/tmp/aud",
    }
    tree_done: dict[str, Any] = {"runId": run_id, "findings": [], "nodes": []}
    now = [0.0]

    async def fake_sleep(seconds: float) -> None:
        now[0] += seconds

    monkeypatch.setattr(core_jobs, "clock", lambda: now[0])
    monkeypatch.setattr(core_jobs, "sleep", fake_sleep)

    async def always_running_tree(client: Any, args: dict[str, Any], timeout_ms: int) -> dict[str, Any]:
        return tree_running

    async def always_running_audition(client: Any, args: dict[str, Any], timeout_ms: int) -> dict[str, Any]:
        return audition_running

    monkeypatch.setitem(composed.HANDLERS, "project.analyzeTree", always_running_tree)
    monkeypatch.setitem(composed.HANDLERS, "presets.audition", always_running_audition)
    fake = FakeClient()

    with connect(client=fake) as bw:
        still_tree = bw.wait(RunningJob(tree_running), timeoutMs=500)
        assert isinstance(still_tree, RunningJob)
        assert still_tree.method == "project.analyzeTree"

        still_aud = bw.wait(RunningJob(audition_running), timeoutMs=500)
        assert isinstance(still_aud, RunningJob)
        assert still_aud.method == "presets.audition"

    now[0] = 0.0
    budget_timeouts: list[int] = []

    async def slow_resume(client: Any, args: dict[str, Any], timeout_ms: int) -> dict[str, Any]:
        budget_timeouts.append(timeout_ms)
        if len(budget_timeouts) == 1:
            now[0] += 590.0
            return tree_running
        return tree_done

    monkeypatch.setitem(composed.HANDLERS, "project.analyzeTree", slow_resume)
    with connect(client=fake) as bw:
        assert bw.wait(RunningJob(tree_running)) == tree_done
    assert budget_timeouts == [600000, 10000]

    now[0] = 0.0
    param_timeouts: list[int] = []

    async def param_resume(client: Any, args: dict[str, Any], timeout_ms: int) -> dict[str, Any]:
        param_timeouts.append(timeout_ms)
        if len(param_timeouts) == 1:
            now[0] += 595.0
            return tree_running
        return tree_done

    monkeypatch.setitem(composed.HANDLERS, "project.analyzeTree", param_resume)
    with connect(client=fake) as bw:
        assert bw.wait(RunningJob(tree_running, method="project.analyzeTree", params={"timeoutMs": 30000})) == tree_done
    assert param_timeouts == [30000, 5000]


def test_python_client_read_only_reflects_bridge_client_and_cli_batch_check_validates_expect_view_hash():
    ro_bridge = make_client(61172, read_only=True)
    with connect(client=ro_bridge) as bw:
        assert bw.read_only is True
    abw = AsyncBitwig(client=ro_bridge)
    assert abw.read_only is True

    valid_lines = json.dumps({"method": "transport.set", "params": {"tempo": 120.0}}) + "\n"
    empty_hash = asyncio.run(cli.execute(["batch", "--check", "--expectViewHash="], stdin=lambda: valid_lines))
    assert empty_hash.code == 2
    assert json.loads(empty_hash.stderr)["code"] == "invalid_params"

    ok_hash = asyncio.run(cli.execute(["batch", "--check", "--expectViewHash=abc123"], stdin=lambda: valid_lines))
    assert ok_hash.code == 0
    assert json.loads(ok_hash.stdout) == {"valid": True, "calls": 1}


def test_typed_namespace_kwargs_allow_params_and_method_fields(monkeypatch: pytest.MonkeyPatch):
    seen: list[tuple[str, dict[str, Any]]] = []

    async def fake_core_invoke(method: str, params: dict[str, Any], *args: Any, **kwargs: Any) -> Result:
        seen.append((method, dict(params)))
        return Result({"ok": True})

    monkeypatch.setattr(py_frontend, "core_invoke", fake_core_invoke)

    with connect(client=FakeClient()) as bw:
        bw.devices.insert(to=EXAMPLE_TRACK, insert={"name": "Polysynth"}, params={"Cutoff": 0.5})
        bw.modulators.insert(to=DEVICE_REF, typeName="LFO", params={"Rate": 0.25})
        bw.audio.analyze(path="/tmp/a.wav", mode="onsets", method="flux")
        bw.grid.probe(target=DEVICE_REF, method="flux")

    assert seen == [
        ("devices.insert", {"to": EXAMPLE_TRACK, "insert": {"name": "Polysynth"}, "params": {"Cutoff": 0.5}}),
        ("modulators.insert", {"to": DEVICE_REF, "typeName": "LFO", "params": {"Rate": 0.25}}),
        ("audio.analyze", {"path": "/tmp/a.wav", "mode": "onsets", "method": "flux"}),
        ("grid.probe", {"target": DEVICE_REF, "method": "flux"}),
    ]

    async def run_async() -> None:
        seen.clear()
        async with AsyncBitwig(client=FakeClient()) as abw:
            await abw.devices.insert(to=EXAMPLE_TRACK, insert={"name": "Polysynth"}, params={"Cutoff": 0.5})
            await abw.modulators.insert(to=DEVICE_REF, typeName="LFO", params={"Rate": 0.25})
            await abw.audio.analyze(path="/tmp/a.wav", mode="onsets", method="flux")
            await abw.grid.probe(target=DEVICE_REF, method="flux")

    asyncio.run(run_async())
    assert len(seen) == 4
    assert seen[0][1]["params"] == {"Cutoff": 0.5}
    assert seen[2][1]["method"] == "flux"

    with connect(client=FakeClient()) as bw:
        for name in views.names():
            spec = views.method(name)
            for example in spec.get("examples", []):
                if not isinstance(example, dict):
                    continue
                target_fn: Any = bw
                for segment in name.split("."):
                    target_fn = getattr(target_fn, py_frontend._escape(segment))
                escaped = {py_frontend._escape(k): v for k, v in example.items()}
                seen.clear()
                target_fn(**escaped)
                assert seen == [(name, example)]


def test_close_runner_safe_inside_active_event_loop():
    runner = asyncio.Runner()
    loop = runner.get_loop()

    async def inside_other_loop() -> None:
        py_frontend._close_runner(runner)
        assert asyncio.get_running_loop() is not loop

    asyncio.run(inside_other_loop())
    assert loop.is_closed()


def test_host_client_protocol_and_is_read_only_resolution():
    class MinimalHost:
        def __init__(self) -> None:
            self.calls: list[tuple[str, dict[str, Any], int]] = []

        async def call(self, method: str, params: dict[str, Any], timeout_ms: int) -> dict[str, Any]:
            self.calls.append((method, dict(params), timeout_ms))
            return {"tracks": []}

    minimal: HostClient = MinimalHost()
    assert is_read_only(None) is False
    assert is_read_only(None, True) is True
    assert is_read_only(minimal) is False
    assert is_read_only(minimal, True) is True
    assert is_read_only(make_client(61172, read_only=False)) is False
    assert is_read_only(make_client(61172, read_only=True)) is True

    with connect(client=minimal) as bw:
        assert bw.read_only is False
        assert bw.tracks.list() == {"tracks": []}
    with connect(client=minimal, read_only=True) as ro_bw:
        assert ro_bw.read_only is True
        with pytest.raises(BridgeError) as exc:
            ro_bw.transport.set(tempo=120.0)
        assert exc.value.reason == "read_only"


def test_sync_batcher_single_use_and_never_replays_after_unknown_outcome():
    fake = FakeClient(
        lambda method, params, timeout_ms: {"outcome": "unknown", "reason": "deadline", "next": "tracks.list"}
    )
    with connect(client=fake) as bw:
        b = bw.batcher()
        with pytest.raises(UnknownOutcome), b:
            b.tracks.insert(type="audio", name="Take")
        assert len(fake.calls) == 1
        with pytest.raises(RuntimeError, match="single-use"), b:
            pass
        assert len(fake.calls) == 1
        with pytest.raises(RuntimeError, match="consumed"):
            b.transport.set(tempo=120.0)
        with pytest.raises(RuntimeError, match="consumed"):
            b.__exit__(None, None, None)

    ok_fake = FakeClient(lambda *_: {"outcome": "applied", "verification": "api_readback"})
    with connect(client=ok_fake) as ok_bw:
        used = ok_bw.batcher()
        with used:
            used.transport.set(tempo=120.0)
        with pytest.raises(RuntimeError, match="single-use"), used:
            pass

        empty = ok_bw.batcher()
        with empty:
            pass
        with pytest.raises(RuntimeError, match="single-use"), empty:
            pass

        aborted = ok_bw.batcher()

        def abort_body() -> None:
            with aborted:
                aborted.transport.set(tempo=130.0)
                raise ValueError("boom")

        with pytest.raises(ValueError, match="boom"):
            abort_body()
        with pytest.raises(RuntimeError, match="single-use"), aborted:
            pass

        nested = ok_bw.batcher()

        def reenter_nested() -> None:
            with nested:
                nested.transport.set(tempo=135.0)
                with nested:
                    pass

        with pytest.raises(RuntimeError, match="single-use"):
            reenter_nested()
        assert len(ok_fake.calls) == 1


def test_sync_batcher_single_use_after_not_applied():
    na_fake = FakeClient(lambda *_: {"outcome": "not_applied", "reason": "busy", "message": "Held"})
    with connect(client=na_fake) as na_bw:
        b_na = na_bw.batcher()
        with pytest.raises(NotApplied), b_na:
            b_na.transport.set(tempo=120.0)
        with pytest.raises(RuntimeError, match="single-use"), b_na:
            pass
        assert len(na_fake.calls) == 1


def test_async_batcher_single_use_and_never_replays_after_unknown_outcome():
    async def check_async() -> None:
        afake = FakeClient(
            lambda method, params, timeout_ms: {"outcome": "unknown", "reason": "deadline", "next": "tracks.list"}
        )
        async with AsyncBitwig(client=afake) as abw:
            ab = abw.batcher()
            with pytest.raises(UnknownOutcome):
                async with ab:
                    ab.tracks.insert(type="audio", name="Take")
            assert len(afake.calls) == 1
            with pytest.raises(RuntimeError, match="single-use"):
                async with ab:
                    pass
            assert len(afake.calls) == 1
            with pytest.raises(RuntimeError, match="consumed"):
                ab.transport.set(tempo=120.0)
            with pytest.raises(RuntimeError, match="consumed"):
                await ab.__aexit__(None, None, None)

            ab_abort = abw.batcher()

            async def abort_async_body() -> None:
                async with ab_abort:
                    ab_abort.transport.set(tempo=120.0)
                    raise ValueError("abort")

            with pytest.raises(ValueError, match="abort"):
                await abort_async_body()
            with pytest.raises(RuntimeError, match="single-use"):
                async with ab_abort:
                    pass

            ab_nested = abw.batcher()

            async def reenter_async_nested() -> None:
                async with ab_nested:
                    ab_nested.transport.set(tempo=120.0)
                    async with ab_nested:
                        pass

            with pytest.raises(RuntimeError, match="single-use"):
                await reenter_async_nested()
            assert len(afake.calls) == 1

    asyncio.run(check_async())


def test_python_wait_on_batched_audition_resumes_and_preserves_entries(monkeypatch, clock):
    run_id = "20261222T010203000000Z-deadbeef"
    aud_running: dict[str, Any] = {
        "job": {"id": "render:2", "method": "export.audio", "state": "running"},
        "runId": run_id,
        "next": f"presets.audition run={run_id} directory=/tmp/aud",
    }
    aud_done: dict[str, Any] = {
        "outcome": "applied",
        "verification": "file_readback",
        "runId": run_id,
        "items": [{"outcome": "applied", "verification": "file_readback"}],
    }
    aud_unknown: dict[str, Any] = {
        "outcome": "unknown",
        "reason": "not_observed",
        "runId": run_id,
        "next": "Inspect tracks.list.",
    }
    aud_calls: list[tuple[dict[str, Any], int]] = []
    aud_replies = iter([aud_running, aud_running, aud_done, aud_running, aud_done, aud_running, aud_unknown])

    async def fake_audition(client: Any, args: dict[str, Any], timeout_ms: int) -> dict[str, Any]:
        aud_calls.append((dict(args), timeout_ms))
        return next(aud_replies)

    monkeypatch.setitem(composed.HANDLERS, "presets.audition", fake_audition)
    fake = FakeClient(lambda method, params, timeout_ms: {"outcome": "applied", "verification": "api_readback"})
    aud_params = {
        "directory": "/tmp/aud",
        "limit": 10,
        "items": [{"insert": {"kind": "file", "path": "/tmp/a.bwpreset"}}],
    }

    with connect(client=fake) as bw:
        with bw.batcher() as b:
            b.transport.set(playing=False)
            b.presets.audition(**aud_params)
            b.transport.set(tempo=120.0)
        assert isinstance(b.result, RunningJob)
        assert b.result.method == "batch"
        assert b.result["runId"] == run_id
        assert [m for m, _, _ in fake.calls] == ["transport.set"]

        still = bw.wait(b.result, timeoutMs=500)
        assert isinstance(still, RunningJob)
        assert still.method == "batch"
        assert still["runId"] == run_id
        assert still["entries"][2] == {"outcome": "not_applied", "reason": "not_reached"}
        assert "jobs.get" not in [m for m, _, _ in fake.calls]

        with pytest.raises(NotApplied) as settled_exc:
            bw.wait(still)
        assert settled_exc.value.reason == "not_reached"
        assert settled_exc.value.entries == [
            {"outcome": "applied", "verification": "api_readback"},
            aud_done,
            {"outcome": "not_applied", "reason": "not_reached"},
        ]
        assert "Call 2 (presets.audition) completed" in (settled_exc.value.next or "")
        assert "Call 3 was not run." in (settled_exc.value.next or "")
        assert [m for m, _, _ in fake.calls] == ["transport.set"]

        fake.calls.clear()
        running_last = bw.batch(
            calls=[
                {"method": "transport.set", "params": {"playing": False}},
                {"method": "presets.audition", "params": aud_params},
            ]
        )
        done_last = bw.wait(dict(running_last))
        assert done_last["outcome"] == "applied"
        assert done_last["entries"] == [{"outcome": "applied", "verification": "api_readback"}, aud_done]
        assert "jobs.get" not in [m for m, _, _ in fake.calls]

        running_unk = bw.batch(
            calls=[
                {"method": "transport.set", "params": {"playing": False}},
                {"method": "presets.audition", "params": aud_params},
                {"method": "transport.set", "params": {"tempo": 120.0}},
            ]
        )
        with pytest.raises(UnknownOutcome) as unk_exc:
            bw.wait(running_unk)
        assert unk_exc.value.reason == "not_observed"
        assert unk_exc.value.result["entries"][1] == aud_unknown
        assert unk_exc.value.result["entries"][2] == {"outcome": "not_applied", "reason": "not_reached"}
        assert "Never resend it." in (unk_exc.value.next or "")

    assert aud_calls[1] == ({"run": run_id, "directory": "/tmp/aud", "limit": 10}, 500)
    assert aud_calls[2][0] == {"run": run_id, "directory": "/tmp/aud", "limit": 10}
    assert aud_calls[4][0] == {"run": run_id, "directory": "/tmp/aud"}


def test_python_wait_on_batched_analyze_tree_and_export_reconstruct_batch(monkeypatch, clock):
    run_id = "20261222T010203000000Z-deadbeef"
    tree_running: dict[str, Any] = {
        "job": {"id": "render:3", "method": "export.audio", "state": "running"},
        "runId": run_id,
        "next": f"project.analyzeTree run={run_id} cacheDir=/tmp/tree",
    }
    tree_done: dict[str, Any] = {"outcome": "applied", "verification": "file_readback", "runId": run_id, "nodes": []}
    tree_replies = iter([tree_running, tree_done])

    async def fake_tree(client: Any, args: dict[str, Any], timeout_ms: int) -> dict[str, Any]:
        return next(tree_replies)

    monkeypatch.setitem(composed.HANDLERS, "project.analyzeTree", fake_tree)
    export_running = {
        "job": {"id": "render:4", "method": "export.audio", "state": "running"},
        "next": "Follow it with jobs.get render:4; never resend it.",
    }
    export_done = {
        "outcome": "applied",
        "verification": "file_readback",
        "job": {"id": "render:4", "method": "export.audio", "state": "completed"},
    }
    raw_answers: dict[str, Any] = {
        "transport.set": {"outcome": "applied", "verification": "api_readback"},
        "export.audio": export_running,
        "jobs.get": export_done,
    }
    raw_fake = FakeClient(lambda m, p, t: raw_answers[m])
    with connect(client=raw_fake) as bw:
        running_tree = bw.batch(calls=[{"method": "project.analyzeTree", "params": {"cacheDir": "/tmp/tree"}}])
        assert isinstance(running_tree, RunningJob)
        assert running_tree["runId"] == run_id
        assert bw.wait(running_tree) == {
            "outcome": "applied",
            "verification": "file_readback",
            "entries": [tree_done],
        }

        running_export = bw.batch(
            calls=[
                {"method": "transport.set", "params": {"playing": False}},
                {"method": "export.audio", "params": TOOLS["export.audio"].examples[0]},
                {"method": "transport.set", "params": {"tempo": 120.0}},
            ]
        )
        assert isinstance(running_export, RunningJob)
        with pytest.raises(NotApplied) as exp_exc:
            bw.wait(running_export)
        assert exp_exc.value.reason == "not_reached"
        assert exp_exc.value.entries == [
            {"outcome": "applied", "verification": "api_readback"},
            export_done,
            {"outcome": "not_applied", "reason": "not_reached"},
        ]


def test_python_wait_on_real_batched_audition_runs_cleanup_and_measurement(tmp_path, clock, in_process_pool):
    class BatchAuditionHost(AuditionHost):
        async def call(self, method: str, params: dict[str, Any], timeout_ms: int = 5000) -> dict[str, Any]:
            if method == "transport.set":
                self.calls.append((method, dict(params)))
                if "playing" in params:
                    self.playing = bool(params["playing"])
                return {"outcome": "applied", "verification": "api_readback"}
            return cast(dict[str, Any], await super().call(method, params, timeout_ms))

    preset = Preset("PolyLead", db=-18.0)
    aud_dir = tmp_path / "audition"
    host = BatchAuditionHost(tmp_path, [preset])
    host.follows, host.running = True, 10**9

    calls = [
        {"method": "transport.set", "params": {"playing": False}},
        {
            "method": "presets.audition",
            "params": {
                "directory": str(aud_dir),
                "items": [{"insert": file_insert(preset.stem)}],
                "timeoutMs": 2000,
            },
        },
        {"method": "transport.set", "params": {"tempo": 128.0}},
    ]
    with connect(client=host) as bw:
        running = bw.batch(calls=calls)
        assert isinstance(running, RunningJob)
        assert isinstance(running.get("runId"), str)
        assert len(host.tracks) == len(EXISTING) + 1

        host.running = 1
        with pytest.raises(NotApplied) as done:
            bw.wait(running)

    assert done.value.reason == "not_reached"
    entries = done.value.entries
    assert entries is not None
    assert len(entries) == 3
    assert entries[0]["outcome"] == "applied"
    assert entries[1]["outcome"] == "applied"
    assert entries[1]["original"]["equal"] is True
    assert entries[1]["items"][0]["outcome"] == "applied"
    assert entries[2] == {"outcome": "not_applied", "reason": "not_reached"}
    assert host.tracks == EXISTING
    assert host.methods().count("tracks.delete") == 1
    assert host.methods().count("export.audio") == 1
    assert [p for m, p in host.calls if m == "transport.set"] == [{"playing": False}]


def test_python_wait_on_batched_job_snapshots_resume_params_and_fails_closed_without_outcome(monkeypatch, clock):
    run_id = "20261222T010203000000Z-cafe1234"
    tree_running: dict[str, Any] = {
        "job": {"id": "render:10", "method": "export.audio", "state": "running"},
        "runId": run_id,
        "next": f"project.analyzeTree run={run_id} cacheDir=/tmp/orig",
    }
    tree_done: dict[str, Any] = {
        "outcome": "applied",
        "verification": "file_readback",
        "runId": run_id,
        "nodes": [],
    }
    seen_tree: list[dict[str, Any]] = []
    tree_replies = iter([tree_running, tree_done])

    async def fake_tree(client: Any, args: dict[str, Any], timeout_ms: int) -> dict[str, Any]:
        seen_tree.append(dict(args))
        return next(tree_replies)

    monkeypatch.setitem(composed.HANDLERS, "project.analyzeTree", fake_tree)
    fake = FakeClient(lambda m, p, t: {"outcome": "applied", "verification": "api_readback"})
    calls: list[dict[str, Any]] = [
        {"method": "transport.set", "params": {"playing": False}},
        {"method": "project.analyzeTree", "params": {"cacheDir": "/tmp/orig", "limit": 7}},
    ]

    with connect(client=fake) as bw:
        running = bw.batch(calls=calls)
        assert isinstance(running, RunningJob)
        calls[1]["method"] = "presets.audition"
        calls[1]["params"]["cacheDir"] = "/tmp/mutated"
        calls[1]["params"]["limit"] = 99
        calls.clear()
        exposed = running.params
        exposed["calls"][1]["params"]["cacheDir"] = "/tmp/mutated-copy"

        settled = bw.wait(running)
        assert settled["outcome"] == "applied"
        assert settled["entries"][1] == tree_done
    assert seen_tree == [
        {"cacheDir": "/tmp/orig", "limit": 7},
        {"run": run_id, "cacheDir": "/tmp/orig", "limit": 7},
    ]

    export_running = {
        "job": {"id": "render:11", "method": "export.audio", "state": "running"},
        "next": "Follow it with jobs.get render:11; never resend it.",
    }
    malformed_done = {"job": {"id": "render:11", "method": "export.audio", "state": "completed"}}
    bad_answers: dict[str, Any] = {
        "transport.set": {"outcome": "applied", "verification": "api_readback"},
        "export.audio": export_running,
        "jobs.get": malformed_done,
    }
    with connect(client=FakeClient(lambda m, p, t: bad_answers[m])) as bw:
        running_exp = bw.batch(
            calls=[
                {"method": "transport.set", "params": {"playing": False}},
                {"method": "export.audio", "params": TOOLS["export.audio"].examples[0]},
            ]
        )
        assert isinstance(running_exp, RunningJob)
        with pytest.raises(UnknownOutcome) as unk:
            bw.wait(running_exp)
        assert unk.value.reason == "transport"
        assert unk.value.result["entries"][0]["outcome"] == "applied"
        assert unk.value.result["entries"][1]["outcome"] == "unknown"


def test_injected_client_enforces_read_only_on_nested_composed_calls():
    project_read_payload = {
        "reads": [
            {
                "method": "tracks.list",
                "result": {"tracks": [{"name": "Lead", "type": "Instrument", "ref": EXAMPLE_TRACK}]},
            },
            {
                "method": "arranger.list",
                "result": {
                    "clips": [
                        {
                            "name": "Intro",
                            "start": 0.0,
                            "length": 4.0,
                            "kind": "instrument",
                            "ref": CLIP_REF,
                        }
                    ],
                    "markers": [],
                    "tempo": 120.0,
                    "timeSignature": "4/4",
                },
            },
            {
                "method": "notes.get",
                "target": CLIP_REF,
                "error": {"code": "refused", "reason": "limit_reached", "message": "Clip exceeds inline note cap."},
            },
        ]
    }

    def handler(method: str, params: dict[str, Any], timeout_ms: int) -> dict[str, Any]:
        if method == "project.read":
            return project_read_payload
        if method == "notes.get":
            return {"notes": [{"beat": 0.0, "pitch": 60, "velocity": 100, "duration": 1.0}]}
        return {"ok": True}

    spy = FakeClient(handler)
    with connect(read_only=True, client=spy) as bw:
        with pytest.raises(BridgeError) as direct_err:
            bw.notes.get(target=CLIP_REF)
        assert (direct_err.value.code, direct_err.value.reason) == ("refused", "read_only")

        with pytest.raises(BridgeError) as nested_err:
            bw.project.analyze(metrics=["density"])
        assert (nested_err.value.code, nested_err.value.reason) == ("refused", "read_only")
    assert [m for m, _, _ in spy.calls] == ["project.read"]

    class CustomBridge(BridgeClient):
        def __init__(self, *, read_only: bool = True) -> None:
            super().__init__(61172, read_only=read_only)
            self.recorded: list[str] = []

        async def call(self, method: str, params: dict[str, Any], timeout_ms: int = 5000) -> dict[str, Any]:
            self.recorded.append(method)
            return handler(method, params, timeout_ms)

    subclass_client = CustomBridge(read_only=True)
    with connect(client=subclass_client) as sub_bw:
        with pytest.raises(BridgeError) as sub_err:
            sub_bw.project.analyze(metrics=["density"])
        assert (sub_err.value.code, sub_err.value.reason) == ("refused", "read_only")
    assert subclass_client.recorded == ["project.read"]

    async def check_async_and_variants() -> None:
        aspy = FakeClient(handler)
        async with AsyncBitwig(read_only=True, client=aspy) as abw:
            with pytest.raises(BridgeError) as async_err:
                await abw.project.analyze(metrics=["density"])
            assert (async_err.value.code, async_err.value.reason) == ("refused", "read_only")
        assert [m for m, _, _ in aspy.calls] == ["project.read"]

        ro_spy = FakeClient(handler, read_only=True)
        env = await invoke("project.analyze", {"metrics": ["density"]}, ro_spy)
        assert isinstance(env, Error)
        assert (env.error["code"], env.error["reason"]) == ("refused", "read_only")
        assert [m for m, _, _ in ro_spy.calls] == ["project.read"]

        rw_bridge = BridgeClient(61172, read_only=False)
        wrapped = _select_bridge(rw_bridge, read_only=True)
        assert isinstance(wrapped, _ReadOnlyClient)
        assert rw_bridge.read_only is False
        assert _select_bridge(wrapped, read_only=True) is wrapped
        assert isinstance(_select_bridge(subclass_client, read_only=True), _ReadOnlyClient)

        ro_bridge = BridgeClient(61172, read_only=True)
        assert _select_bridge(ro_bridge, read_only=True) is ro_bridge

        with pytest.raises(BridgeError) as unk_err:
            await wrapped.call("no.such.method", {}, 1000)
        assert (unk_err.value.code, unk_err.value.reason) == ("refused", "read_only")

    asyncio.run(check_async_and_variants())

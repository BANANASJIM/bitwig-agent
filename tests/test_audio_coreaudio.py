"""Client and wire-level Core Audio behavior without Core Audio, recording or a real host."""

import asyncio
import contextlib
import errno
import io
import os
import plistlib
import signal
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import numpy as np
import pytest
import soundfile as sf
from fakes import FakeBridge, track_ref

from bitwig_agent.audio import coreaudio, live, mac_app, offline
from bitwig_agent.core import composed
from bitwig_agent.errors import BridgeError, HostChanged
from bitwig_agent.protocol import validate_call

HOST = 142
ENGINE = 149
LEAD = "00000000-0000-0000-0000-000000000001"
BASS = "00000000-0000-0000-0000-000000000002"


class Mac(FakeBridge):
    pid = HOST

    async def call(self, method, params, timeout_ms=5000):
        result = await super().call(method, params, timeout_ms)
        if method == "status":
            result["instance"] = {"pid": self.pid}
        return result


class Helper:
    active = False
    error = b""
    failure = b""
    seconds = 1
    path = None

    def __init__(self):
        self.command = []
        self.launches = []
        self.response = io.BytesIO()

    def socket(self, *_):
        control = MagicMock()
        control.__enter__.return_value = control
        control.connect.side_effect = self.connect
        control.sendall.side_effect = self.send
        control.recv.side_effect = lambda size: self.response.read(size or 1)
        return control

    def connect(self, _path):
        if not self.active:
            raise ConnectionRefusedError

    def launch(self, pid, mode, _path, _control):
        self.launches.append((pid, mode))
        self.active = mode == "silent"

    def send(self, data):
        if len(data) == 5:
            assert struct.unpack("=i", data[:4])[0] == HOST
            data = data[4:]
        op = data[:1]
        self.command.append(op)
        if op == self.failure:
            reply = self.error
        elif op == b"S":
            reply = f"tap {HOST} {ENGINE} {int(self.active)}\n".encode()
        elif op == b"A":
            reply = b"active\n"
        elif op == b"R":
            self.active = False
            reply = b"restored\n"
        elif op == b"P":
            assert struct.unpack("=I", data[1:5])[0] == len(data[5:])
            self.path = Path(os.fsdecode(data[5:]))
            reply = b"ready 44100\n"
        elif op == b"G":
            reply = b"recording\n"
        else:
            assert data == b"F"
            sf.write(self.path, np.ones((int(44100 * self.seconds), 2)) * 0.5, 44100, subtype="PCM_32")
            reply = b"done\n"
        self.response = io.BytesIO(reply)


@pytest.fixture
def short_dir():
    with tempfile.TemporaryDirectory(prefix="bwa-") as folder:
        yield Path(folder)


@pytest.fixture
def helper(monkeypatch, short_dir):
    state = Helper()

    monkeypatch.setattr(coreaudio, "socket", SimpleNamespace(socket=state.socket, AF_UNIX=1))
    monkeypatch.setattr(mac_app, "_private", lambda _: short_dir)
    monkeypatch.setattr(mac_app, "launch", state.launch)
    monkeypatch.setattr(live, "platform", "darwin")
    monkeypatch.setitem(sys.modules, "fcntl", SimpleNamespace(flock=lambda *_: None, LOCK_EX=1, LOCK_NB=2))

    async def no_sleep(_seconds):
        return

    monkeypatch.setattr(live, "sleep", no_sleep)
    return state


def call(method, host, **args):
    params, timeout = validate_call(method, args)
    return asyncio.run(composed.run(method, host, params, timeout))


def route(mode):
    return call("audio.route", Mac(), mode=mode)


def take(tmp_path, host=None, **args):
    return call("audio.capture", host or Mac(), seconds=1, outPath=str(tmp_path / "take.wav"), **args)


def test_process_route_round_trip_and_idempotence(helper):
    status = route("status")
    assert status["silent"] is False
    assert "outcome" not in status
    assert route("restore")["outcome"] == "already_matched"
    assert route("silent")["outcome"] == "applied"
    assert route("silent")["outcome"] == "already_matched"
    got = route("status")
    assert got["silent"]
    assert got["enginePid"] == ENGINE
    assert got["hostPid"] == HOST
    assert route("restore")["verification"] == "system_readback"
    assert route("status")["silent"] is False
    assert helper.launches == [(HOST, "silent")]


@pytest.mark.parametrize("mode", ["silent", "restore"])
def test_unconfirmed_route_change_is_unknown(helper, mode):
    helper.active = mode == "restore"
    helper.failure = b"R" if helper.active else b"A"
    helper.error = b""
    with pytest.raises(HostChanged) as changed:
        route(mode)
    assert changed.value.result["outcome"] == "unknown"
    assert "mode=status" in changed.value.result["next"]
    assert helper.command.count(helper.failure) == 1


@pytest.mark.parametrize("pid", [None, 0, True, "142", -1])
def test_refuse_missing_host_identity(helper, pid):
    host = Mac()
    host.pid = pid
    with pytest.raises(BridgeError, match="host process"):
        call("audio.route", host, mode="silent")
    assert not helper.command


@pytest.mark.parametrize(
    ("operation", "error", "reason"),
    [
        (b"S", b"target_error\n", "not_ready"),
        (b"S", b"tap 37 149 1\n", "readback_mismatch"),
        (b"S", b"tap 142 149 0\n", "readback_mismatch"),
        (b"P", b"capture_error\n", "job_failed"),
        (b"P", b"ready bad\n", "readback_mismatch"),
    ],
)
def test_refusal_precedes_writes_and_leaves_file(helper, tmp_path, operation, error, reason):
    helper.active, helper.failure, helper.error = True, operation, error
    old = tmp_path / "take.wav"
    old.write_bytes(b"keep")
    host = Mac(solo={LEAD: False})
    with pytest.raises(BridgeError) as exc:
        take(tmp_path, host, soloTrack=track_ref(LEAD), overwrite=True)
    assert exc.value.error["reason"] == reason
    assert host.calls == [("status", {})]
    assert old.read_bytes() == b"keep"
    assert b"G" not in helper.command


def test_capture_requires_silence_and_reports_audible_opt_in(helper, tmp_path):
    with pytest.raises(BridgeError, match="mode=silent"):
        take(tmp_path)
    assert not helper.launches
    out = take(tmp_path, allowAudible=True, fromStart=False)
    assert out["audible"]
    assert not out["transportStopped"]
    assert helper.launches == [(HOST, "audible")]
    assert helper.command == [b"S", b"P", b"G", b"F"]
    assert out["source"] == {"backend": "coreaudio", "node": f"BitwigAudioEngine:{ENGINE}", "ports": ["left", "right"]}
    assert (out["sampleRate"], out["channels"], out["durationSeconds"]) == (44100, 2, 1)
    assert out["peak"] == 0.5
    assert not helper.path.exists()


def test_capture_reuses_muted_tap_and_restores_solos(helper, tmp_path):
    helper.active = True
    host = Mac(solo={LEAD: False, BASS: True})
    (tmp_path / "take.wav").write_bytes(b"old")
    out = take(tmp_path, host, soloTrack=track_ref(LEAD), overwrite=True, allowAudible=True)
    assert out["outcome"] == "applied"
    assert out["verification"] == "file_readback"
    assert helper.active
    assert not helper.launches
    assert not out["audible"]
    assert host.solo == {LEAD: False, BASS: True}
    assert out["transportStopped"]
    assert len(out["restored"]) == 2


def test_changed_instance_during_permission_prompt_refused(helper, tmp_path):
    host = Mac()
    helper.active = True
    send = helper.send

    def switch(data):
        send(data)
        if data.startswith(b"P"):
            host.pid += 1

    helper.send = switch
    with pytest.raises(BridgeError, match="instance changed"):
        take(tmp_path, host)
    assert host.calls == [("status", {}), ("status", {})]
    assert b"G" not in helper.command


def test_capture_drop_restores_transport_and_solo_without_publishing(helper, tmp_path):
    helper.active, helper.failure, helper.error = True, b"F", b"capture_error\n"
    host = Mac(solo={LEAD: False})
    with pytest.raises(HostChanged) as changed:
        take(tmp_path, host, soloTrack=track_ref(LEAD))
    assert changed.value.result["transportStopped"]
    assert host.solo == {LEAD: False}
    assert not (tmp_path / "take.wav").exists()


def test_short_capture_never_replaces_destination(helper, tmp_path):
    helper.active, helper.seconds = True, 0.3
    with pytest.raises(BridgeError, match="short"):
        take(tmp_path, fromStart=False)
    assert not (tmp_path / "take.wav").exists()


def test_capture_collision_on_publish(helper, tmp_path, monkeypatch):
    helper.active = True
    monkeypatch.setattr(os, "link", MagicMock(side_effect=FileExistsError))
    with pytest.raises(BridgeError) as exc:
        take(tmp_path, fromStart=False)
    assert exc.value.error["reason"] == "target_exists"
    monkeypatch.setattr(os, "link", MagicMock(side_effect=PermissionError(errno.EACCES, "denied")))
    with pytest.raises(BridgeError, match="publish") as err:
        take(tmp_path, fromStart=False)
    assert err.value.error["reason"] == "job_failed"


def test_errors_opening_control_and_busy_helper(helper, tmp_path, monkeypatch):
    fcntl = sys.modules["fcntl"]
    monkeypatch.setattr(fcntl, "flock", MagicMock(side_effect=BlockingIOError))
    with pytest.raises(BridgeError, match="Another"):
        route("restore")
    monkeypatch.setattr(fcntl, "flock", MagicMock(side_effect=OSError))
    with pytest.raises(BridgeError, match="open"):
        route("status")
    with pytest.raises(BridgeError, match="prepare"):
        take(tmp_path)


def test_missing_control_socket_refuses_route_and_capture_before_launch(helper, monkeypatch, tmp_path):
    monkeypatch.delattr(coreaudio.socket, "AF_UNIX")
    for attempt in (lambda: route("silent"), lambda: take(tmp_path, allowAudible=True)):
        with pytest.raises(BridgeError) as error:
            attempt()
        assert error.value.error["reason"] == "unsupported_platform"
    assert not helper.launches
    assert not helper.command


def test_missing_user_id_refuses_private_storage_before_creation(monkeypatch, tmp_path):
    monkeypatch.delattr(os, "getuid", raising=False)
    path = tmp_path / "audio"
    with pytest.raises(BridgeError) as error:
        mac_app._private(path)
    assert error.value.error["reason"] == "unsupported_platform"
    assert not path.exists()


def test_private_storage(monkeypatch):
    path = MagicMock()
    monkeypatch.setattr(os, "getuid", lambda: 100, raising=False)
    path.lstat.return_value = SimpleNamespace(st_uid=100, st_mode=stat.S_IFDIR | 0o700)
    assert mac_app._private(path) == path
    path.lstat.return_value.st_mode |= 0o001
    with pytest.raises(BridgeError, match="private"):
        mac_app._private(path)


def _setup_mac_build(monkeypatch, cache_dir):
    monkeypatch.setattr(mac_app, "_private", lambda _: cache_dir)
    monkeypatch.setattr(mac_app.platform, "mac_ver", lambda: ("15.1",))
    monkeypatch.setitem(sys.modules, "fcntl", SimpleNamespace(flock=lambda *_: None, LOCK_EX=1, LOCK_NB=2))


def test_compile_and_sign_app_once_for_system_permission(tmp_path, short_dir, monkeypatch):
    _setup_mac_build(monkeypatch, tmp_path)
    cmds = []

    def compile_helper(args, **options):
        assert options["check"]
        assert options["timeout"]
        cmds.append(args)
        if args[0] == "/usr/bin/xcrun":
            Path(args[-1]).write_bytes(b"helper")

    monkeypatch.setattr(subprocess, "run", compile_helper)
    app = mac_app._helper()
    assert (app / "Contents/MacOS/BitwigAgentAudio").is_file()
    info = plistlib.loads((app / "Contents/Info.plist").read_bytes())
    assert info["CFBundleIdentifier"] == "dev.bitwigagent.audio"
    assert "NSAudioCaptureUsageDescription" in info
    assert "NSMicrophoneUsageDescription" not in info
    endpoint = short_dir / "control.sock"
    control = MagicMock()
    control.connect.side_effect = [FileNotFoundError, None]
    mac_app.launch(HOST, "silent", endpoint, control)
    assert len(cmds) == 4
    assert cmds[2][0:4] == ["/usr/bin/codesign", "--force", "--sign", "-"]
    assert cmds[3] == ["/usr/bin/open", "-n", "-g", str(app), "--args", str(HOST), "silent", str(endpoint)]


def test_launch_timeout_and_failure_reported(tmp_path, short_dir, monkeypatch):
    monkeypatch.setattr(mac_app, "_helper", lambda: tmp_path / "app")
    endpoint = short_dir / "control.sock"
    control = MagicMock()
    control.connect.side_effect = FileNotFoundError
    monkeypatch.setattr(mac_app, "TIMEOUT", 0)
    monkeypatch.setattr(subprocess, "run", MagicMock())
    with pytest.raises(BridgeError, match="control socket"):
        mac_app.launch(HOST, "silent", endpoint, control)
    monkeypatch.setattr(subprocess, "run", MagicMock(side_effect=subprocess.TimeoutExpired("open", 1)))
    with pytest.raises(BridgeError, match="launch"):
        mac_app.launch(HOST, "silent", endpoint, control)


def test_missing_sdk_and_old_system_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(mac_app.platform, "mac_ver", lambda: ("14.1",))
    with pytest.raises(BridgeError, match=r"14\.2"):
        mac_app._helper()
    _setup_mac_build(monkeypatch, tmp_path)
    monkeypatch.setattr(subprocess, "run", MagicMock(side_effect=subprocess.CalledProcessError(1, "clang")))
    with pytest.raises(BridgeError, match="clang"):
        mac_app._helper()


def test_capture_and_final_stop_failures_preserve_unknown(helper, tmp_path, monkeypatch):
    helper.active, helper.failure, helper.error = True, b"F", b"capture_error\n"
    host = Mac()
    original = host.call

    async def refuse_stop(method, args, timeout_ms):
        if method == "transport.set" and args == {"playing": False} and ("transport.set", args) in host.calls:
            raise coreaudio.bridge_error("deadline", "Stop timed out")
        return await original(method, args, timeout_ms)

    monkeypatch.setattr(host, "call", refuse_stop)
    with pytest.raises(HostChanged) as changed:
        take(tmp_path, host)
    assert changed.value.result["outcome"] == "unknown"
    assert changed.value.result["captureError"]["reason"] == "job_failed"
    assert changed.value.result["message"] == "Stop timed out"


def test_invalid_mac_wav_never_published(helper, tmp_path, monkeypatch):
    helper.active = True
    monkeypatch.setattr(sf, "write", lambda path, *_args, **_kw: path.write_bytes(b"invalid"))
    with pytest.raises(BridgeError, match="decode"):
        take(tmp_path, fromStart=False)
    assert not (tmp_path / "take.wav").exists()


def test_unexpected_mac_silence_flags_permission(helper, tmp_path, monkeypatch):
    helper.active = True
    original = sf.write

    def silent(path, data, *args, **kwargs):
        original(path, np.zeros_like(data), *args, **kwargs)

    monkeypatch.setattr(sf, "write", silent)
    result = take(tmp_path, fromStart=False)
    assert result["silent"]
    assert result["allZero"]
    assert "permission" in result["warnings"][0]


def test_multi_block_capture_readback_matches_left_channel_level(tmp_path):
    path = tmp_path / "take.wav"
    data = np.zeros((100000, 2))
    data[70000:, 0] = 0.6
    data[:, 1] = 0.8
    sf.write(path, data, 44100, subtype="PCM_32")
    analysis = offline.load_analysis()
    stats = analysis.capture_levels(str(path))
    expected = analysis.analyze({"path": str(path), "mode": "level", "windowSeconds": 60, "channel": "left"})
    assert not stats.pop("allZero")
    assert not stats.pop("silent")
    assert {key: expected[key] for key in stats} == stats


def test_mac_readback_requires_nonempty_pcm32(tmp_path):
    analysis = offline.load_analysis()
    path = tmp_path / "take.wav"
    sf.write(path, np.zeros((1000, 2)), 48000)
    with pytest.raises(analysis.WavError, match="32-bit"):
        analysis.capture_levels(str(path))
    sf.write(path, np.zeros((0, 2)), 48000, subtype="PCM_32")
    with pytest.raises(analysis.WavError, match="Incomplete"):
        analysis.capture_levels(str(path))


@pytest.mark.parametrize("update", [{"projectName": "Elsewhere"}, {"projectChangedMsAgo": 4}])
def test_project_switch_in_permission_prompt_refused(update):
    before = {"instance": {"pid": HOST}, "projectName": "Original", "projectChangedMsAgo": 1000}
    coreaudio.check_target(before, {**before, "projectChangedMsAgo": 2000})
    with pytest.raises(BridgeError, match="project changed"):
        coreaudio.check_target(before, {**before, **update})


def test_quiet_input_is_below_threshold_but_not_all_zero(helper, tmp_path, monkeypatch):
    helper.active = True
    original = sf.write

    def quiet(path, data, *args, **kwargs):
        original(path, data * 0.002, *args, **kwargs)

    monkeypatch.setattr(sf, "write", quiet)
    result = take(tmp_path, fromStart=False)
    assert result["silent"]
    assert not result["allZero"]
    assert "warnings" not in result


def test_stalled_prompt_never_queues_restore(helper):
    helper.active, helper.failure, helper.error = True, b"S", b"tap"

    def timeout(command):
        helper.command.append(command[-1:])
        raise TimeoutError

    helper.send = timeout
    with pytest.raises(BridgeError, match="pending system prompt"):
        route("restore")
    assert helper.command == [b"S"]


def test_release_stale_tap_even_after_engine_inactive(helper):
    helper.active, helper.failure, helper.error = True, b"S", b"target_error\n"
    assert not route("restore")["silent"]
    assert helper.command == [b"S", b"R"]


def test_restore_treats_post_target_error_exit_as_released_and_unlinks(helper, short_dir):
    sock_path = short_dir / f"{HOST}.sock"
    sock_path.write_text("", encoding="ascii")
    helper.active, helper.failure, helper.error = True, b"S", b"target_error\n"
    original_send = helper.send

    def send_and_exit(data):
        original_send(data)
        helper.active = False

    helper.send = send_and_exit
    result = route("restore")
    assert result["silent"] is False
    assert result["outcome"] == "applied"
    assert not sock_path.exists()
    assert helper.command == [b"S"]


def test_restore_after_live_inspect_still_fails_if_route_disappears(helper):
    helper.active = True
    original_send = helper.send

    def drop_after_inspect(data):
        original_send(data)
        helper.active = False

    helper.send = drop_after_inspect
    with pytest.raises(BridgeError) as exc:
        route("restore")
    assert exc.value.error["reason"] == "not_ready"
    assert "disappeared" in exc.value.error["message"]


def test_socket_path_length_is_validated_before_launching_helper(tmp_path, monkeypatch):
    monkeypatch.setattr(mac_app, "_helper", MagicMock(side_effect=AssertionError("should not build helper")))
    run_mock = MagicMock()
    monkeypatch.setattr(subprocess, "run", run_mock)
    base = tmp_path / ("a" * 90)
    ok_len = mac_app.MAX_SOCKET_PATH - 1
    exact_ok = Path("/" + "x" * (ok_len - 1))
    assert mac_app.validate_socket_path(exact_ok) == exact_ok
    too_long = base / "142.sock"
    assert len(os.fsencode(too_long)) >= mac_app.MAX_SOCKET_PATH
    with pytest.raises(BridgeError) as exc:
        mac_app.launch(HOST, "silent", too_long, MagicMock())
    assert exc.value.error["reason"] == "not_ready"
    assert not run_mock.called
    monkeypatch.setattr(mac_app, "_private", lambda _: base)
    monkeypatch.setitem(sys.modules, "fcntl", SimpleNamespace(flock=lambda *_: None, LOCK_EX=1, LOCK_NB=2))
    with pytest.raises(BridgeError) as locked_exc, mac_app.locked(HOST):
        pass
    assert locked_exc.value.error["reason"] == "not_ready"


def test_recorder_stop_is_idempotent_on_success_and_failure(helper, tmp_path):
    take_path = tmp_path / "take.wav"
    helper.active = True
    helper.path = take_path
    control = helper.socket()
    recorder = coreaudio.Recorder(control, ENGINE, True, str(take_path), rate=44100, recording=True)
    asyncio.run(recorder.stop())
    asyncio.run(recorder.stop())
    assert recorder.recording is False
    assert helper.command == [b"F"]

    helper.command.clear()
    helper.failure, helper.error = b"F", b"capture_error\n"
    failing = coreaudio.Recorder(helper.socket(), ENGINE, True, str(take_path), rate=44100, recording=True)
    with pytest.raises(BridgeError):
        asyncio.run(failing.stop())
    assert failing.recording is False
    asyncio.run(failing.stop())
    assert helper.command == [b"F"]


def test_coreaudio_helper_retries_eintr_around_poll():
    source = (Path(coreaudio.__file__).with_name("coreaudio.m")).read_text(encoding="utf-8")
    assert "EINTR" in source
    assert "CLOCK_MONOTONIC" in source
    assert "pollWait(&item, seconds * 1000)" in source
    assert "pollWait(&listener, route.tap ? 1000 : 10000)" in source
    # Non-blocking AudioDeviceStart worker, restore-while-preparing, immediate audible unlink, and PID file.
    assert "pthread_create(&thread, NULL, prepareWorker, job)" in source
    assert "pthread_join(thread, NULL)" in source
    assert "if (!persistent)\n                    closeEndpoint(&endpoint);" in source
    assert "writePidFile(endpoint);" in source
    assert "PREPARE_CANCEL_GRACE_MS" in source
    assert 'writeAll(sideFd, "restored\\n", 9);' in source
    assert "_exit(0);" in source
    # Normal 'R' restore keeps endpoint/pid alive until tap destruction succeeds.
    normal_restore = source.split("if (command == 'R' && route->tap) {")[2]
    assert normal_restore.index("AudioHardwareDestroyProcessTap(route->tap)") < normal_restore.index(
        "closeEndpoint(endpoint);"
    )


def test_control_socket_shuts_down_before_closing(monkeypatch):
    events: list[str] = []

    class RecordingSocket:
        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            events.append("close")

        def settimeout(self, _value):
            return None

        def shutdown(self, how):
            events.append(f"shutdown:{how}")

    monkeypatch.setattr(
        coreaudio,
        "socket",
        SimpleNamespace(socket=lambda *_: RecordingSocket(), AF_UNIX=1, SHUT_RDWR=socket.SHUT_RDWR),
    )
    with coreaudio._control_socket():
        pass
    assert events == [f"shutdown:{socket.SHUT_RDWR}", "close"]


def _serve_hang_prepare(peer_sock, entered, events):
    header = peer_sock.recv(5)
    assert len(header) == 5
    assert header[4:] == b"S"
    peer_sock.sendall(f"tap {HOST} {ENGINE} 1\n".encode())
    op_and_len = peer_sock.recv(5)
    assert op_and_len[:1] == b"P"
    length = struct.unpack("=I", op_and_len[1:5])[0]
    got = b""
    while len(got) < length:
        got += peer_sock.recv(length - len(got))
    entered.set()
    peer_sock.settimeout(2.0)
    assert peer_sock.recv(1) == b""
    events.append("peer_eof")


@pytest.mark.skipif(
    not hasattr(socket, "AF_UNIX") or not hasattr(socket, "socketpair"),
    reason="requires AF_UNIX socketpair",
)
def test_tap_cancellation_during_prepare_delivers_eof_and_settles_worker_before_cleanup(tmp_path, monkeypatch):
    client_sock, peer_sock = socket.socketpair(socket.AF_UNIX)
    events: list[str] = []
    entered_prepare_recv = threading.Event()
    worker_exited = threading.Event()
    server_thread = threading.Thread(
        target=_serve_hang_prepare, args=(peer_sock, entered_prepare_recv, events), daemon=True
    )
    server_thread.start()

    @contextlib.contextmanager
    def tracked_lock(_pid):
        events.append("lock_enter")
        try:
            yield tmp_path / f"{HOST}.sock"
        finally:
            assert worker_exited.is_set(), "flock released before prepare worker exited"
            events.append("lock_exit")

    real_prepare = coreaudio.Recorder.prepare

    def tracked_prepare(self, pid):
        try:
            real_prepare(self, pid)
        finally:
            worker_exited.set()
            events.append("worker_exit")

    monkeypatch.setattr(mac_app, "locked", tracked_lock)
    monkeypatch.setattr(mac_app, "connect", lambda _c, _p: True)
    monkeypatch.setattr(coreaudio.Recorder, "prepare", tracked_prepare)
    monkeypatch.setattr(
        coreaudio,
        "socket",
        SimpleNamespace(socket=lambda *_: client_sock, AF_UNIX=socket.AF_UNIX, SHUT_RDWR=socket.SHUT_RDWR),
    )

    async def scenario():
        async def run_tap():
            async with coreaudio.tap(HOST, str(tmp_path / "take.wav"), False):
                pytest.fail("tap should have been cancelled during prepare")

        task = asyncio.create_task(run_tap())
        while not entered_prepare_recv.is_set():
            await asyncio.sleep(0.005)
        await asyncio.sleep(0.02)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    try:
        asyncio.run(scenario())
        server_thread.join(timeout=2.0)
        assert not server_thread.is_alive()
        assert "peer_eof" in events
        assert events.index("worker_exit") < events.index("lock_exit")
    finally:
        client_sock.close()
        peer_sock.close()


def test_helper_build_serializes_with_lock_and_tolerates_enotempty_race(tmp_path, monkeypatch):
    _setup_mac_build(monkeypatch, tmp_path)
    helper_dir = tmp_path / "Bitwig Agent Audio.app"

    # Case 1: another builder finishes before we acquire build.lock -> skip compiling entirely.
    compiled = []
    monkeypatch.setattr(subprocess, "run", lambda args, **_kw: compiled.append(args))

    @contextlib.contextmanager
    def concurrent_winner(_cache, _cancel=None):
        helper_dir.mkdir(exist_ok=True)
        yield

    monkeypatch.setattr(mac_app, "_build_lock", concurrent_winner)
    assert mac_app._helper() == helper_dir
    assert compiled == []

    # Case 2: ENOTEMPTY/EEXIST race on app.replace(helper) succeeds when helper.is_dir() is True.
    helper_dir.rmdir()
    monkeypatch.setattr(mac_app, "_build_lock", lambda _cache, _cancel=None: contextlib.nullcontext())

    def compile_helper(args, **_options):
        if args[0] == "/usr/bin/xcrun":
            Path(args[-1]).write_bytes(b"helper")

    monkeypatch.setattr(subprocess, "run", compile_helper)
    real_replace = Path.replace

    def racing_replace(self, target):
        if target == helper_dir:
            helper_dir.mkdir(exist_ok=True)
            raise OSError(errno.ENOTEMPTY, "Directory not empty")
        return real_replace(self, target)

    monkeypatch.setattr(Path, "replace", racing_replace)
    assert mac_app._helper() == helper_dir

    # Case 3: ENOTEMPTY when helper does NOT exist still fails with unsupported_platform.
    helper_dir.rmdir()

    def failing_replace(self, target):
        if target == helper_dir:
            raise OSError(errno.ENOTEMPTY, "Directory not empty")
        return real_replace(self, target)

    monkeypatch.setattr(Path, "replace", failing_replace)
    with pytest.raises(BridgeError) as exc:
        mac_app._helper()
    assert exc.value.error["reason"] == "unsupported_platform"


def test_launch_cancellation_during_build_or_lock_never_mutates_endpoint(tmp_path, short_dir, monkeypatch):
    _setup_mac_build(monkeypatch, tmp_path)
    sock = short_dir / f"{HOST}.sock"
    pid_file = mac_app.pid_path(sock)
    sock.write_text("keep-sock", encoding="ascii")
    pid_file.write_text("9999\n", encoding="ascii")

    # Case 1: cancelled while waiting for build.lock -> wakes immediately without unlinking or launching.
    cancel_lock = threading.Event()

    def busy_flock(_lock, _flags):
        cancel_lock.set()
        raise BlockingIOError

    monkeypatch.setitem(sys.modules, "fcntl", SimpleNamespace(flock=busy_flock, LOCK_EX=1, LOCK_NB=2))
    opened = []
    monkeypatch.setattr(subprocess, "run", lambda args, **_kw: opened.append(args))
    with pytest.raises(mac_app.LaunchCancelledError):
        mac_app.launch(HOST, "audible", sock, MagicMock(), cancel=cancel_lock)
    assert sock.read_text(encoding="ascii") == "keep-sock"
    assert pid_file.read_text(encoding="ascii") == "9999\n"
    assert opened == []

    # Case 2: cancelled during clang compilation -> never unlinks endpoint or launches /usr/bin/open.
    cancel_build = threading.Event()
    monkeypatch.setitem(sys.modules, "fcntl", SimpleNamespace(flock=lambda *_: None, LOCK_EX=1, LOCK_NB=2))

    def slow_clang(args, **_kw):
        opened.append(args[0])
        if args[0] == "/usr/bin/xcrun":
            Path(args[-1]).write_bytes(b"helper")
            cancel_build.set()

    monkeypatch.setattr(subprocess, "run", slow_clang)
    with pytest.raises(mac_app.LaunchCancelledError):
        mac_app.launch(HOST, "audible", sock, MagicMock(), cancel=cancel_build)
    assert sock.read_text(encoding="ascii") == "keep-sock"
    assert pid_file.read_text(encoding="ascii") == "9999\n"
    assert "/usr/bin/open" not in opened


def test_tap_cancellation_during_launch_settles_without_mutating_endpoint(tmp_path, short_dir, monkeypatch):
    sock = short_dir / f"{HOST}.sock"
    pid_file = mac_app.pid_path(sock)
    sock.write_text("keep-sock", encoding="ascii")
    pid_file.write_text("9999\n", encoding="ascii")
    entered_helper = threading.Event()
    release_helper = threading.Event()
    lock_released = threading.Event()
    opened: list[object] = []

    def blocking_helper(cancel=None):
        entered_helper.set()
        if cancel is not None:
            cancel.wait(2.0)
        release_helper.set()
        return tmp_path / "Bitwig Agent Audio.app"

    @contextlib.contextmanager
    def tracked_lock(_pid):
        try:
            yield sock
        finally:
            lock_released.set()

    monkeypatch.setattr(mac_app, "_helper", blocking_helper)
    monkeypatch.setattr(mac_app, "locked", tracked_lock)
    monkeypatch.setattr(mac_app, "connect", lambda _c, _p: False)
    monkeypatch.setattr(subprocess, "run", lambda args, **_kw: opened.append(args))
    monkeypatch.setattr(
        coreaudio, "socket", SimpleNamespace(socket=lambda *_: MagicMock(), AF_UNIX=1, SHUT_RDWR=socket.SHUT_RDWR)
    )

    async def cancel_launch():
        async def run_tap():
            async with coreaudio.tap(HOST, str(tmp_path / "take.wav"), True):
                pytest.fail("tap should be cancelled during launch")

        task = asyncio.create_task(run_tap())
        while not entered_helper.is_set():
            await asyncio.sleep(0.005)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(cancel_launch())
    assert release_helper.is_set()
    assert lock_released.is_set()
    assert sock.read_text(encoding="ascii") == "keep-sock"
    assert pid_file.read_text(encoding="ascii") == "9999\n"
    assert opened == []


def test_verified_helper_pid_checks_pid_file_and_ps_identity(tmp_path, monkeypatch):
    uid = tmp_path.lstat().st_uid
    monkeypatch.setattr(mac_app, "current_user_id", lambda: uid)
    sock = tmp_path / f"{HOST}.sock"
    pid_file = mac_app.pid_path(sock)
    helper_cmd = (
        f"/Users/me/Library/Caches/bitwig-agent/audio/abc{mac_app.HELPER_EXECUTABLE_SUFFIX} {HOST} silent {sock}"
    )

    # Missing pid file -> None
    assert mac_app.verified_helper_pid(HOST, sock) is None

    # Symlink / non-regular pid file -> rejected (without requiring OS symlink privileges on Windows)
    pid_file.write_text("5555\n", encoding="ascii")
    real_lstat = Path.lstat
    monkeypatch.setattr(
        Path,
        "lstat",
        lambda self: (
            SimpleNamespace(st_mode=stat.S_IFLNK | 0o777, st_uid=uid) if self == pid_file else real_lstat(self)
        ),
    )
    assert mac_app.verified_helper_pid(HOST, sock) is None
    monkeypatch.setattr(Path, "lstat", real_lstat)

    # Invalid pid content -> rejected
    pid_file.write_text("1\n", encoding="ascii")
    assert mac_app.verified_helper_pid(HOST, sock) is None
    pid_file.write_text("not-a-pid\n", encoding="ascii")
    assert mac_app.verified_helper_pid(HOST, sock) is None

    # Valid pid matching /bin/ps entry -> accepted
    pid_file.write_text("5555\n", encoding="ascii")
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *_a, **_kw: SimpleNamespace(stdout=f"  100 /usr/bin/other\n 5555 {helper_cmd}\n".encode()),
    )
    assert mac_app.verified_helper_pid(HOST, sock) == 5555

    # PID reused by unrelated process -> rejected
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *_a, **_kw: SimpleNamespace(stdout=b" 5555 /usr/bin/unrelated 142 silent /tmp/other.sock\n"),
    )
    assert mac_app.verified_helper_pid(HOST, sock) is None

    # /bin/ps failure or missing uid -> None
    monkeypatch.setattr(subprocess, "run", MagicMock(side_effect=OSError("ps failed")))
    assert mac_app.verified_helper_pid(HOST, sock) is None
    monkeypatch.setattr(mac_app, "current_user_id", lambda: None)
    assert mac_app.verified_helper_pid(HOST, sock) is None


def test_terminate_hung_helper_handles_sigterm_sigkill_and_fail_closed(tmp_path, monkeypatch):
    sock = tmp_path / f"{HOST}.sock"
    pid_file = mac_app.pid_path(sock)
    monkeypatch.setattr(mac_app, "TERMINATE_TIMEOUT", 0.0)
    monkeypatch.setattr(mac_app.time, "sleep", lambda _s: None)
    term, kill = int(signal.SIGTERM), mac_app.SIGKILL

    # No verified PID -> NOT_ATTEMPTED
    monkeypatch.setattr(mac_app, "verified_helper_pid", lambda _h, _s: None)
    assert mac_app.terminate_hung_helper(HOST, sock) is mac_app.TerminateStatus.NOT_ATTEMPTED

    # SIGTERM succeeds immediately (os.kill(pid, 0) raises ProcessLookupError) -> TERMINATED
    sock.write_text("", encoding="ascii")
    pid_file.write_text("5555\n", encoding="ascii")
    monkeypatch.setattr(mac_app, "verified_helper_pid", lambda _h, _s: 5555)
    sent: list[tuple[int, int]] = []

    def kill_term(pid, sig):
        sent.append((pid, sig))
        if sig == 0:
            raise ProcessLookupError

    monkeypatch.setattr(os, "kill", kill_term)
    assert mac_app.terminate_hung_helper(HOST, sock) is mac_app.TerminateStatus.TERMINATED
    assert sent == [(5555, term), (5555, 0)]
    assert not sock.exists()
    assert not pid_file.exists()

    # Escalates to SIGKILL after SIGTERM timeout, then confirms exit -> TERMINATED
    sock.write_text("", encoding="ascii")
    pid_file.write_text("5555\n", encoding="ascii")
    sent.clear()
    alive = {"dead": False}

    def kill_escalate(pid, sig):
        sent.append((pid, sig))
        if sig == kill:
            alive["dead"] = True
        elif sig == 0 and alive["dead"]:
            raise ProcessLookupError

    monkeypatch.setattr(os, "kill", kill_escalate)
    assert mac_app.terminate_hung_helper(HOST, sock) is mac_app.TerminateStatus.TERMINATED
    assert sent == [(5555, term), (5555, 0), (5555, kill), (5555, 0)]
    assert not sock.exists()
    assert not pid_file.exists()

    # Refuses SIGKILL and reports UNCONFIRMED (since SIGTERM was sent) if re-verification fails before SIGKILL
    sock.write_text("", encoding="ascii")
    pid_file.write_text("5555\n", encoding="ascii")
    verify_results = iter([5555, None])
    monkeypatch.setattr(mac_app, "verified_helper_pid", lambda _h, _s: next(verify_results))
    sent.clear()
    monkeypatch.setattr(os, "kill", lambda pid, sig: sent.append((pid, sig)))
    assert mac_app.terminate_hung_helper(HOST, sock) is mac_app.TerminateStatus.UNCONFIRMED
    assert sent == [(5555, term), (5555, 0)]
    assert sock.exists()
    assert pid_file.exists()

    # Survives SIGKILL -> UNCONFIRMED; PermissionError on SIGTERM before any signal -> NOT_ATTEMPTED
    monkeypatch.setattr(mac_app, "verified_helper_pid", lambda _h, _s: 5555)
    monkeypatch.setattr(os, "kill", lambda _pid, _sig: None)
    assert mac_app.terminate_hung_helper(HOST, sock) is mac_app.TerminateStatus.UNCONFIRMED
    monkeypatch.setattr(os, "kill", MagicMock(side_effect=PermissionError))
    assert mac_app.terminate_hung_helper(HOST, sock) is mac_app.TerminateStatus.NOT_ATTEMPTED


@pytest.mark.parametrize("hang_on", [b"S", b"R"])
def test_restore_recovers_verified_hung_helper_on_deadline(helper, short_dir, monkeypatch, hang_on):
    helper.active = True
    sock = short_dir / f"{HOST}.sock"
    pid_file = mac_app.pid_path(sock)
    sock.write_text("", encoding="ascii")
    pid_file.write_text("5555\n", encoding="ascii")
    original_send = helper.send

    def hang_send(data):
        if data[-1:] == hang_on:
            helper.command.append(data[-1:])
            raise TimeoutError
        original_send(data)

    helper.send = hang_send
    terminated: list[tuple[int, Path]] = []

    def fake_terminate(host_pid, path):
        terminated.append((host_pid, path))
        helper.active = False
        path.unlink(missing_ok=True)
        mac_app.pid_path(path).unlink(missing_ok=True)
        return mac_app.TerminateStatus.TERMINATED

    monkeypatch.setattr(mac_app, "terminate_hung_helper", fake_terminate)
    result = route("restore")
    assert result["silent"] is False
    assert result["outcome"] == "applied"
    assert terminated == [(HOST, sock)]
    assert not sock.exists()
    assert not pid_file.exists()


def test_restore_reports_unknown_when_signaled_helper_exit_is_unconfirmed(helper, monkeypatch):
    helper.active = True
    helper.send = MagicMock(side_effect=TimeoutError)
    monkeypatch.setattr(mac_app, "terminate_hung_helper", lambda _h, _p: mac_app.TerminateStatus.UNCONFIRMED)
    with pytest.raises(HostChanged) as changed:
        route("restore")
    assert changed.value.result["outcome"] == "unknown"
    assert changed.value.result["reason"] == "deadline"
    assert "audio.route" in changed.value.result["next"]


def test_check_target_rejects_aba_project_switch_across_preparation_time():
    before = {"instance": {"pid": HOST}, "projectName": "Project A", "projectChangedMsAgo": 4000}
    # Same project unchanged after 12s preparation: projectChangedMsAgo grows by ~12000 ms.
    coreaudio.check_target(
        before,
        {**before, "projectChangedMsAgo": 16000},
        before_at=100.0,
        after_at=112.0,
    )
    coreaudio.check_target(
        before,
        {**before, "projectChangedMsAgo": 15800},
        before_at=100.0,
        after_at=112.0,
    )
    # A -> B -> A during 12s preparation (last switch 8s ago): 8000 >= 4000, but origin shifted by 8s.
    with pytest.raises(BridgeError, match="project changed") as exc:
        coreaudio.check_target(
            before,
            {**before, "projectChangedMsAgo": 8000},
            before_at=100.0,
            after_at=112.0,
        )
    assert exc.value.error["reason"] == "not_ready"


def test_prepare_rejects_aba_project_switch_during_long_tap_setup(helper, tmp_path, monkeypatch):
    class SwitchingMac(Mac):
        project_name = "Project A"
        changed_ms_ago = 4000

        async def call(self, method, params, timeout_ms=5000):
            result = await super().call(method, params, timeout_ms)
            if method == "status":
                result["projectName"] = self.project_name
                result["projectChangedMsAgo"] = self.changed_ms_ago
            return result

    clock = [100.0]
    monkeypatch.setattr(coreaudio.time, "monotonic", lambda: clock[0])
    helper.active = True
    host = SwitchingMac()
    original_send = helper.send

    def aba_during_prepare(data):
        original_send(data)
        if data.startswith(b"P"):
            clock[0] += 12.0
            host.changed_ms_ago = 8000  # A -> B -> A; last switch 8s ago

    helper.send = aba_during_prepare
    with pytest.raises(BridgeError, match="project changed") as exc:
        take(tmp_path, host)
    assert exc.value.error["reason"] == "not_ready"
    assert b"G" not in helper.command

    # Positive control: same 12s elapsed with no project switch (4000 + 12000 = 16000) succeeds.
    host.changed_ms_ago = 4000
    clock[0] = 200.0

    def steady_during_prepare(data):
        original_send(data)
        if data.startswith(b"P"):
            clock[0] += 12.0
            host.changed_ms_ago = 16000

    helper.send = steady_during_prepare
    out = take(tmp_path, host, fromStart=False)
    assert out["outcome"] == "applied"


def test_silence_threshold_uses_unrounded_peak_not_rounded_display(helper, tmp_path, monkeypatch):
    analysis = offline.load_analysis()
    helper.active = True
    original = sf.write

    def write_level(amp: float):
        def _write(path, data, *args, **kwargs):
            original(path, np.full_like(data, amp), *args, **kwargs)

        return _write

    # 0.00999 rounds to 0.01 (4dp) but is strictly below SILENT_PEAK (0.01).
    monkeypatch.setattr(sf, "write", write_level(0.00999))
    below = take(tmp_path, fromStart=False, overwrite=True)
    assert below["peak"] == 0.01
    assert below["silent"] is True
    assert analysis.capture_levels(str(tmp_path / "take.wav"))["silent"] is True

    # 0.01001 rounds to 0.01 (4dp) and is above SILENT_PEAK (0.01).
    monkeypatch.setattr(sf, "write", write_level(0.01001))
    above = take(tmp_path, fromStart=False, overwrite=True)
    assert above["peak"] == 0.01
    assert above["silent"] is False
    assert analysis.capture_levels(str(tmp_path / "take.wav"))["silent"] is False

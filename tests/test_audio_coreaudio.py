"""Client and wire-level Core Audio behavior without Core Audio, recording or a real host."""

import asyncio
import io
import os
import plistlib
import stat
import struct
import subprocess
import sys
import tempfile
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
    with pytest.raises(BridgeError, match="publish"):
        take(tmp_path, fromStart=False)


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


def test_compile_and_sign_app_once_for_system_permission(tmp_path, short_dir, monkeypatch):
    monkeypatch.setattr(mac_app, "_private", lambda _: tmp_path)
    monkeypatch.setattr(mac_app.platform, "mac_ver", lambda: ("15.1",))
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
    monkeypatch.setattr(mac_app.platform, "mac_ver", lambda: ("15.1",))
    monkeypatch.setattr(mac_app, "_private", lambda _: tmp_path)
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

"""diagnostics.get against synthetic Bitwig logs (no real log, no Bitwig)."""

import asyncio
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta

import pytest

from bitwig_agent import diagnostics, mac_processes
from bitwig_agent.core import composed
from bitwig_agent.errors import bridge_error
from bitwig_agent.protocol import CLIENT_SIDE, validate_call


def stamp(t):
    return (
        t.strftime("%Y-%m-%d %H:%M:") + f"{t.second}.{t.microsecond // 1000:03d}"
    )  # unpadded seconds as Bitwig writes some


def line(t, component, level, msg):
    return f"[{stamp(t)} {component} {level}] {msg}\n"


class Bridge:
    def __init__(self, instance=None, fail=False):
        self.instance, self.fail = instance, fail

    async def call(self, method, params, timeout_ms=5000):
        assert method == "status"
        if self.fail:
            raise bridge_error("not_ready", "no host")
        return {"instance": self.instance}


@pytest.fixture(autouse=True)
def freeze_now(monkeypatch):
    monkeypatch.setattr(diagnostics, "_now", lambda: NOW)


@pytest.fixture
def log(tmp_path, monkeypatch):
    path = tmp_path / "BitwigStudio.log"
    monkeypatch.setenv("BITWIG_LOG_PATH", str(path))
    monkeypatch.setattr(diagnostics, "process_start", lambda pid: None)
    monkeypatch.setattr(diagnostics, "bitwig_processes", lambda: 1)
    return path


def run(args=None, bridge=None):
    params, timeout = validate_call("diagnostics.get", args or {})
    return asyncio.run(composed.run("diagnostics.get", bridge or Bridge({"pid": 1}), params, timeout))


NOW = datetime.now().replace(microsecond=0)


def header(t):
    return line(t, "float-main-app", "info", "Starting application version 6.1.4 revision abc")


def test_registered():
    assert "diagnostics.get" in CLIENT_SIDE
    for bad in ({"sinceSeconds": 0}, {"sinceSeconds": 5, "sinceMarker": "x"}, {"maxEvents": 0}):
        with pytest.raises(ValueError, match=re.escape("1 validation error for DiagnosticsGetArgs")):
            validate_call("diagnostics.get", bad)


def test_missing_log_is_unsupported(log):
    result = run()
    assert result["supported"] is False
    assert result["searched"] == [str(log)]


def test_classifies_and_dedups(log):
    t = NOW - timedelta(seconds=60)
    log.write_text(
        header(t - timedelta(seconds=5))
        + line(
            t,
            "float-document-master",
            "error",
            "component nitro should be rejected from the network because it doesn't have all required in-port connected",
        )
        + line(
            t,
            "float-document-master",
            "error",
            "component nitro should be rejected from the network because it doesn't have all required in-port connected",
        )
        + line(
            t,
            "float-document-master",
            "error",
            "component flt should be rejected from the network because it doesn't have all required in-port connected",
        )
        + line(t, "float-document-master", "info", "FloatDocument.isEngineReadyChanged(true->false)")
        + line(t, "notifications", "info", "Update Available - v6.1.5: A new release of Bitwig Studio is available.")
        + line(t, "notifications", "info", "Analyzing audio...: ")
        + line(t, "float-extension-host", "error", "Extension 'Bitwig Agent' failed to flush")
        + line(t, "float-main", "error", "java.lang.IllegalStateException: boom")
        + "\tat a.b.C.d(C.java:1)\n\tat a.b.C.e(C.java:2)\n"
        + line(t, "audio", "warn", "Cannot use realtime priority")
        + line(t, "audio", "warn", "something odd")
        + line(t, "audio", "info", "chatter"),
        encoding="utf-8",
    )
    result = run()
    events = result["events"]
    assert [e["category"] for e in events] == [
        "grid_rejected",
        "grid_rejected",
        "engine",
        "dialog",
        "extension",
        "exception",
        "other",
    ]
    assert events[0]["count"] == 2
    assert events[0]["gridComponent"] == "nitro"
    assert events[5]["detailLines"] == 2
    assert "at a.b" not in events[5]["message"]
    assert result["summary"]["counts"]["grid_rejected"] == 3
    assert result["summary"]["gridRejectedComponents"] == ["flt", "nitro"]
    assert result["summary"]["engineReady"] is False
    assert "Dashboard" in result["dialogs"]


def test_only_identical_full_messages_merge_before_display_truncation(log):
    prefix = "x" * 300
    start = NOW - timedelta(seconds=10)
    ready = prefix + " isEngineReadyChanged(false->true)"
    log.write_text(
        header(start)
        + line(start, "audio", "warn", prefix + " one")
        + line(start, "audio", "warn", prefix + " two")
        + line(start, "audio", "info", prefix + " isEngineReadyChanged(true->false)")
        + line(start, "audio", "info", ready)
        + line(NOW, "audio", "info", f"  {ready}  "),
        encoding="utf-8",
    )
    result = run()
    events = result["events"]
    assert [event["message"] for event in events] == [prefix] * 4
    assert [event["count"] for event in events] == [1, 1, 1, 2]
    assert [event["engineReady"] for event in events[-2:]] == [False, True]
    assert events[-1]["lastTime"] == NOW.isoformat(timespec="milliseconds")
    assert result["summary"]["engineReady"] is True
    assert result["summary"]["totalEvents"] == 5


def test_window_and_max_events(log):
    log.write_text(
        header(NOW - timedelta(hours=2))
        + line(NOW - timedelta(hours=1), "x", "error", "old problem")
        + "".join(line(NOW - timedelta(seconds=10 - i), "x", "error", f"problem {i}") for i in range(5)),
        encoding="utf-8",
    )
    assert [e["message"] for e in run()["events"]] == [f"problem {i}" for i in range(5)]
    assert "old problem" in [e["message"] for e in run({"sinceSeconds": 7200})["events"]]
    capped = run({"maxEvents": 2})
    assert [e["message"] for e in capped["events"]] == ["problem 3", "problem 4"]
    assert capped["droppedOlderEvents"] == 3


def test_marker_returns_only_new_events(log):
    log.write_text(header(NOW - timedelta(minutes=1)) + line(NOW, "x", "error", "first"), encoding="utf-8")
    first = run()
    assert [e["message"] for e in first["events"]] == ["first"]
    with log.open("a", encoding="utf-8") as f:
        f.write(line(NOW, "x", "error", "second"))
    second = run({"sinceMarker": first["marker"]})
    assert [e["message"] for e in second["events"]] == ["second"]
    assert second["window"] == {"sinceMarker": True}
    assert run({"sinceMarker": second["marker"]})["events"] == []


def test_stale_marker_falls_back(log):
    log.write_text(header(NOW - timedelta(minutes=1)) + line(NOW, "x", "error", "one"), encoding="utf-8")
    marker = run()["marker"]
    log.write_text(header(NOW - timedelta(seconds=30)) + line(NOW, "x", "error", "fresh start"), encoding="utf-8")
    result = run({"sinceMarker": marker})
    assert [e["message"] for e in result["events"]] == ["fresh start"]
    assert "stale" in result["warnings"][0]
    assert run({"sinceMarker": "garbage!"})["warnings"]


def test_attribution_by_process_start(log, monkeypatch):
    monkeypatch.setattr(diagnostics.sys, "platform", "linux")
    a, b = NOW - timedelta(minutes=30), NOW - timedelta(minutes=10)
    log.write_text(
        header(a)
        + line(a + timedelta(seconds=5), "x", "error", "from A")
        + header(b)
        + line(b + timedelta(seconds=5), "x", "error", "from B"),
        encoding="utf-8",
    )
    monkeypatch.setattr(diagnostics, "process_start", lambda pid: a - timedelta(seconds=2))
    result = run({"sinceSeconds": 7200})
    assert [e["message"] for e in result["events"]] == ["from A"]
    att = result["attribution"]
    assert att["method"] == "pid_start_time"
    assert att["certain"] is False
    assert "later Bitwig start" in att["uncertainty"][0]
    assert run({"sinceMarker": result["marker"]})["events"] == []
    monkeypatch.setattr(diagnostics, "process_start", lambda pid: b - timedelta(seconds=2))
    result = run({"sinceSeconds": 7200})
    assert [e["message"] for e in result["events"]] == ["from B"]
    assert result["attribution"]["certain"] is True


def test_no_instance_is_uncertain_latest_section(log):
    a, b = NOW - timedelta(minutes=30), NOW - timedelta(minutes=10)
    log.write_text(header(a) + line(a, "x", "error", "A") + header(b) + line(b, "x", "error", "B"), encoding="utf-8")
    result = run({"sinceSeconds": 7200}, Bridge(fail=True))
    assert [e["message"] for e in result["events"]] == ["B"]
    att = result["attribution"]
    assert att["method"] == "latest_section"
    assert att["certain"] is False
    assert att["instance"] is None
    assert "status unavailable" in att["uncertainty"][0]


def test_large_log_reads_from_the_end(log, monkeypatch):
    monkeypatch.setattr(diagnostics, "CHUNK", 4096)
    t = NOW - timedelta(seconds=30)
    log.write_text(
        header(NOW - timedelta(days=1))
        + "".join(line(NOW - timedelta(hours=5), "x", "info", "filler" * 20) for _ in range(2000))
        + header(t)
        + line(t, "x", "error", "needle"),
        encoding="utf-8",
    )
    result = run()
    assert [e["message"] for e in result["events"]] == ["needle"]
    assert result["attribution"]["sectionsSeen"] == 1  # stopped at the newest header, did not read the whole file


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="reads /proc")
def test_process_start_of_this_process_is_in_the_past():
    started = diagnostics.process_start(os.getpid())
    assert started is not None
    assert started <= datetime.now()


def test_windows_candidates_check_direct_log_before_log_subfolder(tmp_path, monkeypatch):
    monkeypatch.delenv("BITWIG_LOG_PATH", raising=False)
    monkeypatch.setattr(diagnostics.sys, "platform", "win32")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    direct = tmp_path / "Bitwig Studio/BitwigStudio.log"
    nested = tmp_path / "Bitwig Studio/log/BitwigStudio.log"
    assert diagnostics.candidates() == [direct, nested]
    direct.parent.mkdir(parents=True)
    t = NOW - timedelta(seconds=30)
    direct.write_text(header(t - timedelta(seconds=5)) + line(t, "x", "error", "win-event"), encoding="utf-8")
    result = run()
    assert result["logPath"] == str(direct)
    assert [e["message"] for e in result["events"]] == ["win-event"]
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    assert diagnostics.candidates() == []


MAC_HOST = "/Applications/Bitwig Studio 6.1.10.app/Contents/MacOS/BitwigStudio"
MAC_PAIR = f" 100  1  01:18 {MAC_HOST}\n 101 100 01:17 {MAC_HOST}\n"


@pytest.fixture
def mac_ps(monkeypatch):
    monkeypatch.setattr(diagnostics.sys, "platform", "darwin")
    monkeypatch.setattr(os, "getuid", lambda: 501, raising=False)
    monkeypatch.setattr(mac_processes.time, "time", NOW.timestamp)
    data = [MAC_PAIR]

    def ps(command, *, capture_output, check, timeout):
        assert command == ["/bin/ps", "-U", "501", "-ww", "-o", "pid=,ppid=,etime=,comm="]
        assert capture_output
        assert check
        assert timeout <= 2
        if not data:
            raise subprocess.TimeoutExpired(command, timeout)
        return subprocess.CompletedProcess(command, 0, "".join(data).encode())

    monkeypatch.setattr(mac_processes.subprocess, "run", ps)
    return data


def test_mac_launcher_and_child_count_once(log, mac_ps):
    mac_ps.append(" 102 101 01:12 /Applications/Audio Engine.app/Contents/MacOS/BitwigAudioEngine-ARM64-NEON\n")
    start = NOW - timedelta(seconds=77)
    log.write_text(header(start) + line(start, "x", "error", "matched"), encoding="utf-8")
    response = run(bridge=Bridge({"pid": 101, "parentPid": 100}))
    assert response["attribution"]["certain"] is True
    assert response["attribution"]["method"] == "pid_start_time"
    assert response["events"][0]["message"] == "matched"
    mac_ps.append(MAC_PAIR.replace("100", "200").replace("101", "201").replace("6.1.10", "6.1.7"))
    att = run(bridge=Bridge({"pid": 101, "parentPid": 100}))["attribution"]
    assert att["certain"] is False
    assert att["uncertainty"] == ["2 Bitwig instances running"]


def _write_two_starts_across_chunks(log, first, second):
    log.write_text(
        header(first)
        + line(first, "x", "error", "from A")
        + line(first, "x", "info", "filler" * 100)
        + header(second)
        + line(second, "x", "error", "from B"),
        encoding="utf-8",
    )


def test_mac_close_starts_across_chunks_remain_uncertain(log, mac_ps, monkeypatch):
    monkeypatch.setattr(diagnostics, "CHUNK", 180)
    _write_two_starts_across_chunks(log, NOW - timedelta(seconds=77), NOW - timedelta(seconds=10))
    result = run(bridge=Bridge({"pid": 101, "parentPid": 100}))
    assert [e["message"] for e in result["events"]] == ["from A"]
    att = result["attribution"]
    assert att["method"] == "pid_start_time"
    assert att["certain"] is False
    assert any("multiple Bitwig start headers" in reason for reason in att["uncertainty"])
    delta = run({"sinceMarker": result["marker"]}, Bridge({"pid": 101, "parentPid": 100}))
    assert delta["window"] == {"sinceMarker": True}
    assert delta["events"] == []


@pytest.mark.parametrize(("age", "seconds"), [("05:17", 317), ("01:00:00", 3600), ("3-02:03:04", 266584)])
def test_mac_elapsed_time(mac_ps, age, seconds):
    mac_ps[0] = MAC_PAIR.replace("01:17", age)
    assert mac_processes.snapshot(101, 100) == (datetime.fromtimestamp(NOW.timestamp() - seconds), 1)


@pytest.mark.parametrize(
    "rows",
    [
        [],
        [""],
        [MAC_PAIR.splitlines()[1]],
        [MAC_PAIR.replace("101 100", "101 199")],
        [MAC_PAIR.replace("01:17", "??")],
        [MAC_PAIR.replace("6.1.10", "6.1.7", 1)],
    ],
)
def test_mac_incomplete_identity_uses_uncertain_fallback(log, mac_ps, rows):
    mac_ps[:] = rows
    log.write_text(header(NOW), encoding="utf-8")
    att = run(bridge=Bridge({"pid": 101, "parentPid": 100}))["attribution"]
    assert att["method"] == "latest_section"
    assert att["certain"] is False


def test_mac_no_status_pid_never_invokes_ps(monkeypatch):
    monkeypatch.setattr(mac_processes.subprocess, "run", lambda *a, **kw: pytest.fail("unexpected ps"))
    for pid, parent in ((None, None), (101, None), (True, 100), (101, 101)):
        assert mac_processes.snapshot(pid, parent) == (None, None)


def test_mac_unavailable_user_id_never_invokes_ps(monkeypatch):
    monkeypatch.delattr(os, "getuid", raising=False)
    monkeypatch.setattr(mac_processes.subprocess, "run", lambda *a, **kw: pytest.fail("unexpected ps"))
    assert mac_processes.snapshot(101, 100) == (None, None)


def test_pre_fetched_status_skips_status_rpc(log):
    t = NOW - timedelta(seconds=10)
    log.write_text(header(t - timedelta(seconds=5)) + line(t, "x", "error", "reused"), encoding="utf-8")

    class NoCallBridge:
        async def call(self, *args, **kwargs):
            raise AssertionError("status RPC should not be called when status is provided")

    result = asyncio.run(diagnostics.diagnostics(NoCallBridge(), {}, 5000, status={"instance": {"pid": 42}}))
    assert [e["message"] for e in result["events"]] == ["reused"]
    assert result["attribution"]["instance"] == {"pid": 42}


def test_single_digit_native_timestamps_parse_as_events_not_detail_lines(log):
    t = datetime(2026, 1, 5, 2, 4, 9, 558000)
    parsed = diagnostics.parse_line("[2026-12-12 2:48:9.558 X11Display error] X11 connection lost, error 1")
    assert parsed == (
        datetime(2026, 12, 12, 2, 48, 9, 558000),
        "X11Display",
        "error",
        "X11 connection lost, error 1",
    )
    events = diagnostics.scan(
        "[2026-1-5 2:4:8.100 float-main error] first error\n"
        "[2026-1-5 2:4:9.558 X11Display error] X11 connection lost, error 1\n"
        "[2026-1-5 2:4:9.600 vulkan warn] swapchain recreated\n",
        cutoff=None,
    )
    assert [(e["component"], e["level"], e["message"]) for e in events] == [
        ("float-main", "error", "first error"),
        ("X11Display", "error", "X11 connection lost, error 1"),
        ("vulkan", "warn", "swapchain recreated"),
    ]
    assert "detailLines" not in events[0]
    assert events[1]["time"] == t.isoformat(timespec="milliseconds")


def test_linux_close_starts_across_chunks_choose_matching_section_as_uncertain(log, monkeypatch):
    monkeypatch.setattr(diagnostics.sys, "platform", "linux")
    monkeypatch.setattr(diagnostics, "CHUNK", 180)
    a = NOW - timedelta(seconds=100)
    _write_two_starts_across_chunks(log, a, a + timedelta(seconds=80))
    monkeypatch.setattr(diagnostics, "process_start", lambda pid: a)
    result = run({"sinceSeconds": 600})
    assert [e["message"] for e in result["events"]] == ["from A"]
    att = result["attribution"]
    assert (att["method"], att["certain"]) == ("pid_start_time", False)
    assert any("multiple Bitwig start headers" in reason for reason in att["uncertainty"])
    assert any("later Bitwig start" in reason for reason in att["uncertainty"])


def test_benign_notification_progress_banners_excluded_while_alerts_and_warnings_stay(log):
    t = NOW - timedelta(seconds=30)
    log.write_text(
        header(t - timedelta(seconds=5))
        + line(t, "notifications", "info", "Loading samples...: ")
        + line(t, "notifications", "info", "Opening project Bitwig Agent...: ")
        + line(t, "notifications", "info", "Saving project Bitwig Agent...: ")
        + line(t, "notifications", "info", "Exporting audio...: ")
        + line(t, "notifications", "info", "Saving project failed: disk full")
        + line(t, "notifications", "info", "Scanning plug-ins: java.lang.IllegalStateException")
        + line(t, "notifications", "info", "Saving project...: disk full")
        + line(t, "notifications", "info", "Update Available - v6.1.5: A new release is available.")
        + line(t, "notifications", "warn", "Loading samples...: missing audio file")
        + line(t, "notifications", "error", "Opening project Foo: corrupt file"),
        encoding="utf-8",
    )
    events = run()["events"]
    assert [(e["category"], e["level"], e["message"]) for e in events] == [
        ("dialog", "info", "Saving project failed: disk full"),
        ("dialog", "info", "Scanning plug-ins: java.lang.IllegalStateException"),
        ("dialog", "info", "Saving project...: disk full"),
        ("dialog", "info", "Update Available - v6.1.5: A new release is available."),
        ("dialog", "warn", "Loading samples...: missing audio file"),
        ("dialog", "error", "Opening project Foo: corrupt file"),
    ]


def test_read_back_scans_linearly_and_preserves_headers_split_across_chunks(log, monkeypatch):
    monkeypatch.setattr(diagnostics, "CHUNK", 128)
    old = NOW - timedelta(minutes=20)
    current = NOW - timedelta(seconds=30)
    prefix = line(old - timedelta(hours=1), "x", "info", "ancient " + "z" * 180)
    content = (
        prefix
        + header(old)
        + line(old, "x", "info", "L" * 300)  # single line longer than CHUNK (tests nl < 0 carry)
        + "".join(line(old, "x", "info", f"filler-{i:03d} " + "a" * 40) for i in range(80))
        + header(current)
        + line(current, "x", "error", "current event")
    )
    log.write_text(content, encoding="utf-8")
    size = log.stat().st_size

    scanned_bytes = 0
    seen_chunks = 0

    def spy_done(chunk: bytes) -> bool:
        nonlocal scanned_bytes, seen_chunks
        scanned_bytes += len(chunk)
        seen_chunks += 1
        for match in diagnostics.HEADER.finditer(chunk):
            when = diagnostics.header_time(match.group(0))
            if when is not None and when <= current - diagnostics.START_TOLERANCE:
                return True
        return False

    base, data, capped = diagnostics.read_back(log, size, spy_done)
    assert capped is False
    assert base > 0
    assert header(old).encode("utf-8") in data
    assert b"current event" in data
    assert seen_chunks > 20
    assert scanned_bytes <= size

    monkeypatch.setattr(diagnostics.sys, "platform", "linux")
    monkeypatch.setattr(diagnostics, "process_start", lambda pid: current)
    result = run({"sinceSeconds": 600})
    assert [e["message"] for e in result["events"]] == ["current event"]
    assert result["attribution"]["certain"] is True

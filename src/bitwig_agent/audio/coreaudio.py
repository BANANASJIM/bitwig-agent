"""One private Core Audio process tap per Bitwig Studio instance."""

from __future__ import annotations

import contextlib
import inspect
import os
import socket
import struct
import tempfile
import threading
import time
from collections.abc import AsyncIterator, Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Any, TypeVar

from bitwig_agent.audio import checks, mac_app
from bitwig_agent.errors import BridgeError, HostChanged, bridge_error, unknown_result
from bitwig_agent.protocol.base import Outcome, Verification

MAX_RESPONSE = 128
PREPARE_TIMEOUT = 120
TAP_FIELDS = 3
PROJECT_CHANGE_TOLERANCE_S = 0.5
RESTORE = "Inspect audio.route mode=status on this Bitwig instance before making another change."
_SHUT_RDWR = socket.SHUT_RDWR
_T = TypeVar("_T")


def host_pid(status: dict[str, Any]) -> int:
    instance = status.get("instance")
    pid = instance.get("pid") if isinstance(instance, dict) else None
    if type(pid) is not int or not 1 < pid <= 2**31 - 1:
        raise bridge_error("not_ready", "Bitwig status did not identify the host process.")
    return pid


def check_target(
    before: dict[str, Any],
    after: dict[str, Any],
    *,
    before_at: float | None = None,
    after_at: float | None = None,
    tolerance_s: float = PROJECT_CHANGE_TOLERANCE_S,
) -> None:
    if host_pid(before) != host_pid(after):
        raise bridge_error("not_ready", "The Bitwig instance changed while setting up audio.")
    old, new = before.get("projectChangedMsAgo"), after.get("projectChangedMsAgo")
    changed = before.get("projectName") != after.get("projectName")
    if (
        not changed
        and isinstance(old, int)
        and not isinstance(old, bool)
        and isinstance(new, int)
        and not isinstance(new, bool)
    ):
        if new < old:
            changed = True
        elif before_at is not None and after_at is not None:
            before_changed = before_at - old / 1000.0
            after_changed = after_at - new / 1000.0
            changed = abs(after_changed - before_changed) > tolerance_s
    if changed:
        raise bridge_error("not_ready", "The Bitwig project changed while setting up audio.")


async def _observe_ready(bridge: Any, timeout_ms: int) -> tuple[dict[str, Any], float, float]:
    started = time.monotonic()
    status = await checks.require_ready(bridge, timeout_ms)
    ended = time.monotonic()
    return status, (started + ended) / 2.0, (ended - started) / 2.0


def _shutdown_socket(control: socket.socket) -> None:
    with contextlib.suppress(OSError):
        control.shutdown(getattr(socket, "SHUT_RDWR", _SHUT_RDWR))


def _close_control(control: socket.socket) -> None:
    _shutdown_socket(control)
    control.close()


@contextlib.contextmanager
def _control_socket() -> Iterator[socket.socket]:
    if not hasattr(socket, "AF_UNIX"):
        raise bridge_error("unsupported_platform", "Core Audio needs Unix domain sockets to control the helper.")
    with socket.socket(socket.AF_UNIX) as control:
        control.settimeout(mac_app.TIMEOUT)
        try:
            yield control
        finally:
            _shutdown_socket(control)


async def _run_control(
    control: socket.socket,
    fn: Callable[..., _T],
    *args: Any,
    cancel: threading.Event | None = None,
) -> _T:
    def on_cancel() -> None:
        if cancel is not None:
            cancel.set()
        _shutdown_socket(control)

    return await checks.run_cancellable(fn, *args, on_cancel=on_cancel, settle_timeout=mac_app.TIMEOUT + 1.0)


def _launch_helper(pid: int, mode: str, path: Path, control: socket.socket, cancel: threading.Event | None) -> None:
    if cancel is not None and "cancel" in inspect.signature(mac_app.launch).parameters:
        mac_app.launch(pid, mode, path, control, cancel=cancel)
    else:
        mac_app.launch(pid, mode, path, control)


def _exchange(control: socket.socket, command: bytes, expected: str) -> list[str]:
    try:
        control.sendall(command)
        response = bytearray()
        while len(response) < MAX_RESPONSE:
            part = control.recv(1)
            if part == b"\n":
                break
            if not part:
                raise ConnectionError
            response.extend(part)
        else:
            raise ConnectionError
    except TimeoutError as exc:
        raise bridge_error(
            "deadline",
            f"Timed out waiting for Core Audio to confirm {expected}. Check for a pending system prompt.",
            mac_app.PERMISSION,
        ) from exc
    except OSError as exc:
        raise bridge_error("job_failed", "The Core Audio helper stopped responding.", mac_app.PERMISSION) from exc
    fields = response.decode("ascii", errors="replace").split()
    if fields[:1] == ["target_error"]:
        raise bridge_error(
            "not_ready",
            "Could not verify a private tap on exactly one active Bitwig audio engine with one stereo output.",
            mac_app.PERMISSION,
        )
    if fields[:1] != [expected]:
        raise bridge_error("job_failed", f"Core Audio did not confirm {expected}.", mac_app.PERMISSION)
    return fields[1:]


def _inspect(control: socket.socket, pid: int, muted: bool) -> int:
    fields = _exchange(control, struct.pack("=i", pid) + b"S", "tap")
    if len(fields) != TAP_FIELDS or fields[0] != str(pid) or not fields[1].isdigit() or fields[2] != str(int(muted)):
        raise bridge_error("readback_mismatch", "The tap's host or mute state changed.", RESTORE)
    return int(fields[1])


def _change(control: socket.socket, pid: int, mute: bool) -> None:
    try:
        if mute:
            _exchange(control, b"A", "active")
        else:
            _exchange(control, struct.pack("=i", pid) + b"R", "restored")
    except BridgeError as exc:
        raise HostChanged(unknown_result(exc.error["reason"], exc.error["message"], RESTORE)) from exc


def _unlink_route_files(path: Path) -> None:
    for item in (path, mac_app.pid_path(path)):
        with contextlib.suppress(OSError):
            item.unlink(missing_ok=True)


def _recover_hung(control: socket.socket, pid: int, path: Path, reason: object, message: str) -> bool:
    if reason != "deadline":
        return False
    _close_control(control)
    status = mac_app.terminate_hung_helper(pid, path)
    if status == mac_app.TerminateStatus.TERMINATED:
        return True
    if status == mac_app.TerminateStatus.UNCONFIRMED:
        raise HostChanged(
            unknown_result(
                "deadline",
                f"Signaled hung Core Audio helper for host {pid} after {message}, but could not confirm exit.",
                RESTORE,
            )
        )
    return False


def _restore(control: socket.socket, pid: int, path: Path) -> None:
    stale = False
    try:
        _inspect(control, pid, True)
    except BridgeError as exc:
        if _recover_hung(control, pid, path, exc.error["reason"], exc.error["message"]):
            return
        if exc.error["reason"] != "not_ready":
            raise
        stale = True
    _close_control(control)
    with _control_socket() as release:
        if mac_app.connect(release, path):
            try:
                _change(release, pid, False)
            except HostChanged as exc:
                if _recover_hung(release, pid, path, exc.result.get("reason"), str(exc.result.get("message", ""))):
                    return
                raise
        elif not stale:
            raise bridge_error("not_ready", "The Core Audio route disappeared before restore.", RESTORE)
    _unlink_route_files(path)


def _route(pid: int, mode: str, cancel: threading.Event | None = None) -> dict[str, Any]:
    with mac_app.locked(pid) as path, _control_socket() as control:
        active = mac_app.connect(control, path)
        changed = False
        if not active and mode == "silent":
            _launch_helper(pid, mode, path, control, cancel)
            active = changed = True
        result: dict[str, Any] = {"mode": mode, "hostPid": pid, "backend": "coreaudio", "links": []}
        if active and mode == "restore":
            _restore(control, pid, path)
            changed, active = True, False
        if active:
            engine = _inspect(control, pid, True)
            result.update(
                enginePid=engine, links=[{"from": f"BitwigAudioEngine:{engine}", "to": "Core Audio muted tap"}]
            )
            if changed:
                _change(control, pid, True)
        result["silent"] = active
        if mode != "status":
            result.update(
                outcome=Outcome.APPLIED if changed else Outcome.ALREADY_MATCHED,
                verification=Verification.SYSTEM_READBACK,
            )
        return result


async def route(bridge: Any, args: dict[str, Any], timeout_ms: int) -> dict[str, Any]:
    pid = host_pid(await bridge.call("status", {}, timeout_ms))
    cancel = threading.Event()
    try:
        return await checks.run_cancellable(
            _route, pid, args["mode"], cancel, on_cancel=cancel.set, settle_timeout=mac_app.TIMEOUT + 1.0
        )
    except OSError as exc:
        raise bridge_error("job_failed", f"Cannot open the Core Audio helper: {exc}") from exc


@dataclass
class Recorder:
    control: socket.socket
    engine: int
    muted: bool
    path: str
    rate: int = 0
    recording: bool = False

    @property
    def audible(self) -> bool:
        return not self.muted

    @property
    def source(self) -> dict[str, Any]:
        return {"node": f"BitwigAudioEngine:{self.engine}", "ports": ["left", "right"], "backend": "coreaudio"}

    def prepare(self, pid: int) -> None:
        self.engine = _inspect(self.control, pid, self.muted)
        path = os.fsencode(self.path)
        self.control.settimeout(PREPARE_TIMEOUT)
        fields = _exchange(self.control, b"P" + struct.pack("=I", len(path)) + path, "ready")
        if len(fields) != 1 or not fields[0].isdigit():
            raise bridge_error("readback_mismatch", "Core Audio did not confirm the recording sample rate.")
        self.rate = int(fields[0])
        self.control.settimeout(mac_app.TIMEOUT)

    async def start(self) -> None:
        await _run_control(self.control, _exchange, self.control, b"G", "recording")
        self.recording = True

    async def stop(self) -> None:
        if self.recording:
            try:
                await _run_control(self.control, _exchange, self.control, b"F", "done")
            finally:
                self.recording = False

    async def readback(self, args: dict[str, Any], analysis: ModuleType) -> dict[str, Any]:
        stats = await checks.readback_levels(self.path, analysis)
        await checks.publish_capture_async(self.path, args, stats, rate=self.rate, label="Core Audio")
        return stats


@contextlib.asynccontextmanager
async def prepare(
    bridge: Any, args: dict[str, Any], timeout_ms: int, before: dict[str, Any] | None
) -> AsyncIterator[Recorder]:
    status, status_at, status_err = await _observe_ready(bridge, timeout_ms)
    if before is not None:
        check_target(before, status)
    async with tap(host_pid(status), args["outPath"], args.get("allowAudible", False)) as recorder:
        after, after_at, after_err = await _observe_ready(bridge, timeout_ms)
        check_target(
            status,
            after,
            before_at=status_at,
            after_at=after_at,
            tolerance_s=PROJECT_CHANGE_TOLERANCE_S + status_err + after_err,
        )
        yield recorder


@contextlib.asynccontextmanager
async def tap(pid: int, path: str, allow_audible: bool) -> AsyncIterator[Recorder]:
    with contextlib.ExitStack() as stack:
        try:
            endpoint = stack.enter_context(mac_app.locked(pid))
            control = stack.enter_context(_control_socket())
            muted = await _run_control(control, mac_app.connect, control, endpoint)
            if not muted:
                if not allow_audible:
                    raise bridge_error("not_isolated", "Run audio.route mode=silent first or pass allowAudible:true.")
                launch_cancel = threading.Event()
                await _run_control(
                    control, _launch_helper, pid, "audible", endpoint, control, launch_cancel, cancel=launch_cancel
                )
            directory = stack.enter_context(tempfile.TemporaryDirectory(dir=Path(path).parent))
            stack.callback(_shutdown_socket, control)
            recorder = Recorder(control, 0, muted, str(Path(directory) / "take.wav"))
            await _run_control(control, recorder.prepare, pid)
        except OSError as exc:
            raise bridge_error("job_failed", f"Cannot prepare the Core Audio capture: {exc}") from exc
        yield recorder

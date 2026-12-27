"""One private Core Audio process tap per Bitwig Studio instance."""

from __future__ import annotations

import asyncio
import contextlib
import os
import socket
import struct
import tempfile
import threading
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
RESTORE = "Inspect audio.route mode=status on this Bitwig instance before making another change."
_SHUT_RDWR = socket.SHUT_RDWR
_T = TypeVar("_T")


def host_pid(status: dict[str, Any]) -> int:
    instance = status.get("instance")
    pid = instance.get("pid") if isinstance(instance, dict) else None
    if type(pid) is not int or not 1 < pid <= 2**31 - 1:
        raise bridge_error("not_ready", "Bitwig status did not identify the host process.")
    return pid


def check_target(before: dict[str, Any], after: dict[str, Any]) -> None:
    if host_pid(before) != host_pid(after):
        raise bridge_error("not_ready", "The Bitwig instance changed while setting up audio.")
    old, new = before.get("projectChangedMsAgo"), after.get("projectChangedMsAgo")
    if before.get("projectName") != after.get("projectName") or (
        isinstance(old, int) and isinstance(new, int) and new < old
    ):
        raise bridge_error("not_ready", "The Bitwig project changed while setting up audio.")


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


async def _run_control(control: socket.socket, fn: Callable[..., _T], *args: Any) -> _T:
    loop = asyncio.get_running_loop()
    settled = asyncio.Event()
    lock = threading.Lock()
    started = False
    cancelled = False

    def run() -> _T:
        nonlocal started
        with lock:
            if cancelled:
                with contextlib.suppress(RuntimeError):
                    loop.call_soon_threadsafe(settled.set)
                raise asyncio.CancelledError
            started = True
        try:
            return fn(*args)
        finally:
            with contextlib.suppress(RuntimeError):
                loop.call_soon_threadsafe(settled.set)

    try:
        return await loop.run_in_executor(None, run)
    except asyncio.CancelledError:
        _shutdown_socket(control)
        with lock:
            cancelled = True
            should_wait = started
        if should_wait:
            with contextlib.suppress(TimeoutError, asyncio.CancelledError):
                await asyncio.wait_for(settled.wait(), timeout=mac_app.TIMEOUT)
        raise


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


def _recover_hung(control: socket.socket, pid: int, path: Path, reason: object) -> bool:
    if reason != "deadline":
        return False
    _close_control(control)
    return mac_app.terminate_hung_helper(pid, path)


def _restore(control: socket.socket, pid: int, path: Path) -> None:
    stale = False
    try:
        _inspect(control, pid, True)
    except BridgeError as exc:
        if _recover_hung(control, pid, path, exc.error["reason"]):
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
                if _recover_hung(release, pid, path, exc.result.get("reason")):
                    return
                raise
        elif not stale:
            raise bridge_error("not_ready", "The Core Audio route disappeared before restore.", RESTORE)
    _unlink_route_files(path)


def _route(pid: int, mode: str) -> dict[str, Any]:
    with mac_app.locked(pid) as path, _control_socket() as control:
        active = mac_app.connect(control, path)
        changed = False
        if not active and mode == "silent":
            mac_app.launch(pid, mode, path, control)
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
    try:
        return await asyncio.to_thread(_route, pid, args["mode"])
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
        checks.publish_capture(self.path, args, stats, rate=self.rate, label="Core Audio")
        return stats


@contextlib.asynccontextmanager
async def prepare(
    bridge: Any, args: dict[str, Any], timeout_ms: int, before: dict[str, Any] | None
) -> AsyncIterator[Recorder]:
    status = await checks.require_ready(bridge, timeout_ms)
    if before is not None:
        check_target(before, status)
    async with tap(host_pid(status), args["outPath"], args.get("allowAudible", False)) as recorder:
        check_target(status, await checks.require_ready(bridge, timeout_ms))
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
                await _run_control(control, mac_app.launch, pid, "audible", endpoint, control)
            directory = stack.enter_context(tempfile.TemporaryDirectory(dir=Path(path).parent))
            stack.callback(_shutdown_socket, control)
            recorder = Recorder(control, 0, muted, str(Path(directory) / "take.wav"))
            await _run_control(control, recorder.prepare, pid)
        except OSError as exc:
            raise bridge_error("job_failed", f"Cannot prepare the Core Audio capture: {exc}") from exc
        yield recorder

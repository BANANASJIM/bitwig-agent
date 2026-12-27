"""Shared checks for recording, probing and rendering audio."""

from __future__ import annotations

import asyncio
import contextlib
import errno
import os
import shutil
import threading
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import Any, TypeVar

from bitwig_agent.core.jobs import is_running
from bitwig_agent.errors import BridgeError, HostChanged, bridge_error, unknown_result
from bitwig_agent.protocol.base import SUCCEEDED

RENDER_HOLDS = ("render.job", "render.abandoned")
STEREO = 2
MIN_DURATION_RATIO = 0.95
_COPY_CHUNK = 1024 * 1024
_T = TypeVar("_T")


class _CopyCancelled(Exception):
    pass


async def run_cancellable(
    fn: Callable[..., _T],
    *args: Any,
    on_cancel: Callable[[], None] | None = None,
    settle_timeout: float | None = None,
) -> _T:
    """Run fn in a worker thread; on cancellation invoke on_cancel and wait for the worker to settle."""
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
        with lock:
            cancelled = True
            should_wait = started
        if on_cancel is not None:
            on_cancel()
        if should_wait:
            with contextlib.suppress(TimeoutError, asyncio.CancelledError):
                if settle_timeout is None:
                    await settled.wait()
                else:
                    await asyncio.wait_for(settled.wait(), timeout=settle_timeout)
        raise


def require_success(method: str, result: dict[str, Any]) -> dict[str, Any]:
    """A host write that ended anything but a success stops the composed call with that result."""
    if is_running(result):
        raise HostChanged({**result, "message": f"{method} is still running"})
    outcome = result.get("outcome")
    if outcome not in SUCCEEDED:
        raise HostChanged(
            {**result, "outcome": outcome or "unknown", "message": result.get("message", f"{method} ended {outcome}")}
        )
    return result


def failure(exc: BridgeError | HostChanged) -> dict[str, Any]:
    """The unknown result for a cleanup step that failed after the main flow was done."""
    if isinstance(exc, HostChanged):
        return exc.result
    return unknown_result(exc.error["reason"], exc.error["message"])


async def require_ready(bridge: Any, timeout_ms: int, action: str = "capture") -> dict[str, Any]:
    """Fail fast when status observes a render running or the audio engine inactive: a capture would be corrupted or
    only record silence."""
    status: dict[str, Any] = await bridge.call("status", {}, min(timeout_ms, 5000))
    rendering = next((h for h in status.get("holds", ()) if h["id"] in RENDER_HOLDS), None)
    if rendering is not None:
        raise bridge_error(
            "busy",
            f"{rendering['description']} No {action} was started.",
            f"Follow the job with jobs.get, then {action} again.",
        )
    if status.get("engineActive") is False:
        raise bridge_error(
            "engine_inactive",
            "The audio engine is not active for this project (status.engineActive=false), so playback would be silent. "
            "Run project.activateEngine, confirm engineActive=true, then retry. Nothing changed.",
        )
    return status


_LINK_UNSUPPORTED = frozenset(
    code
    for name in ("EPERM", "ENOTSUP", "EOPNOTSUPP", "EXDEV", "EMLINK", "EINVAL")
    if (code := getattr(errno, name, None)) is not None
)


def _copy_exclusive(staged: Path, path: Path, *, cancel: threading.Event | None = None) -> None:
    if cancel is not None and cancel.is_set():
        raise _CopyCancelled
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o666)
    try:
        with os.fdopen(fd, "wb") as dst, staged.open("rb") as src:
            if cancel is None:
                shutil.copyfileobj(src, dst)
            else:
                while chunk := src.read(_COPY_CHUNK):
                    if cancel.is_set():
                        raise _CopyCancelled
                    dst.write(chunk)
    except BaseException:
        path.unlink(missing_ok=True)
        raise


def place_file(staged: Path, path: Path, overwrite: bool, *, cancel: threading.Event | None = None) -> None:
    """Move a staged file to path: replacing it with overwrite, else only if nothing appeared there meanwhile."""
    if cancel is not None and cancel.is_set():
        raise _CopyCancelled
    if overwrite:
        staged.replace(path)
        return
    try:
        try:
            os.link(staged, path)
        except OSError as exc:
            if exc.errno not in _LINK_UNSUPPORTED:
                raise
            _copy_exclusive(staged, path, cancel=cancel)
    except FileExistsError as exc:
        raise bridge_error("target_exists", f"{path} exists; pass overwrite: true to replace it") from exc
    finally:
        staged.unlink(missing_ok=True)


def check_capture_target(path: str, overwrite: bool) -> None:
    if os.path.isdir(path):
        raise bridge_error("invalid_params", f"{path} is a directory")
    if os.path.lexists(path) and not overwrite:
        raise bridge_error("target_exists", f"{path} exists; pass overwrite:true to replace it")
    if not os.path.isdir(os.path.dirname(path)):
        raise bridge_error("invalid_params", f"Directory does not exist: {os.path.dirname(path)}")


async def readback_levels(path: str, analysis: ModuleType, *, allow_streamed: bool = False) -> dict[str, Any]:
    try:
        stats: dict[str, Any] = await asyncio.to_thread(analysis.capture_levels, path, allow_streamed=allow_streamed)
    except analysis.WavError as exc:
        raise bridge_error("readback_mismatch", str(exc)) from exc
    return stats


def _validate_capture_stats(args: dict[str, Any], stats: dict[str, Any], *, rate: int, label: str) -> None:
    if (
        stats["sampleRate"] != rate
        or stats["channels"] != STEREO
        or stats["durationSeconds"] < args["seconds"] * MIN_DURATION_RATIO
    ):
        raise bridge_error("readback_mismatch", f"The {label} file is short or its format changed.")


def _place_capture(src: str, args: dict[str, Any], *, cancel: threading.Event | None = None) -> None:
    try:
        place_file(Path(src), Path(args["outPath"]), bool(args.get("overwrite")), cancel=cancel)
    except OSError as exc:
        raise bridge_error("job_failed", f"Cannot publish the capture: {exc}") from exc


def publish_capture(src: str, args: dict[str, Any], stats: dict[str, Any], *, rate: int, label: str) -> None:
    _validate_capture_stats(args, stats, rate=rate, label=label)
    _place_capture(src, args)


async def publish_capture_async(
    src: str, args: dict[str, Any], stats: dict[str, Any], *, rate: int, label: str
) -> None:
    cancel = threading.Event()
    _validate_capture_stats(args, stats, rate=rate, label=label)
    await run_cancellable(lambda: _place_capture(src, args, cancel=cancel), on_cancel=cancel.set)

"""Shared checks for recording, probing and rendering audio."""

from __future__ import annotations

import asyncio
import os
from types import ModuleType
from typing import Any

from bitwig_agent.core.jobs import is_running
from bitwig_agent.errors import BridgeError, HostChanged, bridge_error, unknown_result
from bitwig_agent.protocol.base import SUCCEEDED

RENDER_HOLDS = ("render.job", "render.abandoned")
STEREO = 2
MIN_DURATION_RATIO = 0.95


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


def check_capture_target(path: str, overwrite: bool) -> None:
    if os.path.exists(path) and not overwrite:
        raise bridge_error("target_exists", f"{path} exists; pass overwrite:true to replace it")
    if not os.path.isdir(os.path.dirname(path)):
        raise bridge_error("invalid_params", f"Directory does not exist: {os.path.dirname(path)}")


async def readback_levels(path: str, analysis: ModuleType, *, allow_streamed: bool = False) -> dict[str, Any]:
    try:
        stats: dict[str, Any] = await asyncio.to_thread(analysis.capture_levels, path, allow_streamed=allow_streamed)
    except analysis.WavError as exc:
        raise bridge_error("readback_mismatch", str(exc)) from exc
    return stats


def publish_capture(src: str, args: dict[str, Any], stats: dict[str, Any], *, rate: int, label: str) -> None:
    if (
        stats["sampleRate"] != rate
        or stats["channels"] != STEREO
        or stats["durationSeconds"] < args["seconds"] * MIN_DURATION_RATIO
    ):
        raise bridge_error("readback_mismatch", f"The {label} file is short or its format changed.")
    try:
        if args.get("overwrite"):
            os.replace(src, args["outPath"])
        else:
            os.link(src, args["outPath"])
    except OSError as exc:
        raise bridge_error("job_failed", f"Cannot publish the capture: {exc}") from exc

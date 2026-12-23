import asyncio
import time
from collections.abc import Callable, Mapping
from typing import Any

from bitwig_agent.client import HostClient
from bitwig_agent.protocol.limits import LONG_TIMEOUT_MS, MIN_TIMEOUT_MS, RENDER_TIMEOUT_MS

POLL_SECONDS = 1.0
FOLLOW_TIMEOUT_SECONDS = RENDER_TIMEOUT_MS / 1000
sleep = asyncio.sleep
clock = time.monotonic

RESUME_FIELDS: dict[str, tuple[str, ...]] = {
    "project.analyzeTree": ("cacheDir", "limit", "offset", "nodeLimit", "nodeOffset", "timeoutMs"),
    "presets.audition": ("directory", "limit", "offset", "reveal", "timeoutMs"),
}
RESUME_DIRECTORY_KEYS: dict[str, str] = {
    "project.analyzeTree": "cacheDir",
    "presets.audition": "directory",
}


def resume_method(result: Mapping[str, Any], method: str | None = None) -> str | None:
    run_id = result.get("runId")
    if not isinstance(run_id, str) or not run_id:
        return None
    if method in RESUME_FIELDS:
        return method
    next_hint = result.get("next")
    if isinstance(next_hint, str):
        for candidate in RESUME_FIELDS:
            if next_hint.startswith(f"{candidate} run="):
                return candidate
    return None


def resume_args(
    method: str,
    result: Mapping[str, Any],
    params: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    args: dict[str, Any] = {"run": result["runId"]}
    if params:
        for key in RESUME_FIELDS[method]:
            if key in params:
                args[key] = params[key]
    dir_key = RESUME_DIRECTORY_KEYS.get(method)
    next_hint = result.get("next")
    if dir_key and dir_key not in args and isinstance(next_hint, str):
        _, sep, value = next_hint.partition(f" {dir_key}=")
        if sep and value:
            args[dir_key] = value
    return args


def is_running(result: dict[str, Any]) -> bool:
    job = result.get("job")
    return isinstance(job, dict) and job.get("state") == "running"


def is_acknowledged(result: dict[str, Any]) -> bool:
    return bool(result["job"].get("acknowledged"))


async def _poll(
    client: HostClient, job_id: Any, until: float, stop: Callable[[dict[str, Any]], bool]
) -> dict[str, Any]:
    """Read the job until it ends, `stop` accepts a row, or the absolute deadline passes."""
    while True:
        budget_ms = max(MIN_TIMEOUT_MS, min(LONG_TIMEOUT_MS, int((until - clock()) * 1000)))
        row = await client.call("jobs.get", {"id": job_id}, budget_ms)
        remaining = until - clock()
        if not is_running(row) or stop(row) or remaining <= 0:
            return row
        await sleep(min(POLL_SECONDS, remaining))


async def get(client: HostClient, args: dict[str, Any], timeout_ms: int) -> dict[str, Any]:
    return await _poll(client, args["id"], clock() + timeout_ms / 1000, lambda _: False)


async def follow(client: HostClient, result: dict[str, Any], timeout_ms: int = RENDER_TIMEOUT_MS) -> dict[str, Any]:
    """Follow a running handle until it ends or is acknowledged; an acknowledged job is given up, not waited for."""
    until = clock() + timeout_ms / 1000
    if not is_running(result) or is_acknowledged(result) or until <= clock():
        return result
    return await _poll(client, result["job"]["id"], until, is_acknowledged)

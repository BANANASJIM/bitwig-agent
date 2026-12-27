import asyncio
import re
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
BATCH_STOP_METHOD = re.compile(r"^Call \d+ \(([^)]+)\) stopped:")


def running_batch_index(result: Mapping[str, Any]) -> int | None:
    """Index of the running entry in a batch running handle, or None for a non-batch handle."""
    entries = result.get("entries")
    if not isinstance(entries, list):
        return None
    for index, item in enumerate(entries):
        if isinstance(item, Mapping) and is_running(item):
            return index
    return None


def _entry_resume_method(entry: Mapping[str, Any], method: str | None = None) -> str | None:
    run_id = entry.get("runId")
    if not isinstance(run_id, str) or not run_id:
        return None
    if method in RESUME_FIELDS:
        return method
    next_hint = entry.get("next")
    if isinstance(next_hint, str):
        for candidate in RESUME_FIELDS:
            if next_hint.startswith(f"{candidate} run="):
                return candidate
    return None


def _batch_stop_method_hint(result: Mapping[str, Any]) -> str | None:
    next_hint = result.get("next")
    if isinstance(next_hint, str):
        matched = BATCH_STOP_METHOD.match(next_hint)
        if matched:
            return matched.group(1)
    return None


def batch_entry_method(
    result: Mapping[str, Any],
    stop: int,
    params: Mapping[str, Any] | None = None,
) -> str:
    """Method name of the stopped running call inside a batch handle."""
    calls = params.get("calls") if isinstance(params, Mapping) else None
    if isinstance(calls, list) and stop < len(calls) and isinstance(calls[stop], Mapping):
        called = calls[stop].get("method")
        if isinstance(called, str) and called:
            return called
    entry = result["entries"][stop]
    resumed = _entry_resume_method(entry)
    if resumed is not None:
        return resumed
    hinted = _batch_stop_method_hint(result)
    if hinted is not None:
        return hinted
    job = entry.get("job")
    if isinstance(job, Mapping):
        job_method = job.get("method")
        if isinstance(job_method, str) and job_method:
            return job_method
    return "call"


def batch_entry_params(
    stop: int,
    params: Mapping[str, Any] | None = None,
) -> Mapping[str, Any] | None:
    """Original params of the stopped running call inside a batch, if preserved."""
    calls = params.get("calls") if isinstance(params, Mapping) else None
    if isinstance(calls, list) and stop < len(calls) and isinstance(calls[stop], Mapping):
        entry_params = calls[stop].get("params")
        if isinstance(entry_params, Mapping):
            return entry_params
    return None


def resume_method(result: Mapping[str, Any], method: str | None = None) -> str | None:
    stop = running_batch_index(result)
    if stop is not None:
        entry = result["entries"][stop]
        candidate = _entry_resume_method(entry, method if method in RESUME_FIELDS else None)
        if candidate is not None:
            return candidate
        hinted = _batch_stop_method_hint(result)
        return _entry_resume_method(entry, hinted) if hinted in RESUME_FIELDS else None
    return _entry_resume_method(result, method)


def resume_args(
    method: str,
    result: Mapping[str, Any],
    params: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    stop = running_batch_index(result)
    if stop is not None:
        result = result["entries"][stop]
        entry_params = batch_entry_params(stop, params)
        if entry_params is not None:
            params = entry_params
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


def is_running(result: Mapping[str, Any]) -> bool:
    job = result.get("job")
    return isinstance(job, Mapping) and job.get("state") == "running"


def is_acknowledged(result: Mapping[str, Any]) -> bool:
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
        if int((until - clock()) * 1000) <= 0:
            return row


async def get(client: HostClient, args: dict[str, Any], timeout_ms: int) -> dict[str, Any]:
    return await _poll(client, args["id"], clock() + timeout_ms / 1000, lambda _: False)


async def follow(client: HostClient, result: dict[str, Any], timeout_ms: int = RENDER_TIMEOUT_MS) -> dict[str, Any]:
    """Follow a running handle until it ends or is acknowledged; an acknowledged job is given up, not waited for."""
    until = clock() + timeout_ms / 1000
    if not is_running(result) or is_acknowledged(result) or until <= clock():
        return result
    return await _poll(client, result["job"]["id"], until, is_acknowledged)

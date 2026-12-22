import asyncio
import time
from collections.abc import Callable
from typing import Any

from bitwig_agent.protocol.limits import LONG_TIMEOUT_MS, RENDER_TIMEOUT_MS

POLL_SECONDS = 1.0
FOLLOW_TIMEOUT_SECONDS = RENDER_TIMEOUT_MS / 1000
sleep = asyncio.sleep
clock = time.monotonic


def is_running(result: dict[str, Any]) -> bool:
    job = result.get("job")
    return isinstance(job, dict) and job.get("state") == "running"


def is_acknowledged(result: dict[str, Any]) -> bool:
    return bool(result["job"].get("acknowledged"))


async def _poll(client: Any, job_id: Any, until: float, stop: Callable[[dict[str, Any]], bool]) -> dict[str, Any]:
    """Read the job until it ends, `stop` accepts a row, or the absolute deadline passes."""
    while True:
        row: dict[str, Any] = await client.call("jobs.get", {"id": job_id}, LONG_TIMEOUT_MS)
        remaining = until - clock()
        if not is_running(row) or stop(row) or remaining <= 0:
            return row
        await sleep(min(POLL_SECONDS, remaining))


async def get(client: Any, args: dict[str, Any], timeout_ms: int) -> dict[str, Any]:
    return await _poll(client, args["id"], clock() + timeout_ms / 1000, lambda _: False)


async def follow(client: Any, result: dict[str, Any], timeout_ms: int = RENDER_TIMEOUT_MS) -> dict[str, Any]:
    """Follow a running handle until it ends or is acknowledged; an acknowledged job is given up, not waited for."""
    until = clock() + timeout_ms / 1000
    if not is_running(result) or is_acknowledged(result) or until <= clock():
        return result
    return await _poll(client, result["job"]["id"], until, is_acknowledged)

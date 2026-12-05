import asyncio
import time
from typing import Any

from bitwig_agent.protocol.limits import LONG_TIMEOUT_MS, RENDER_TIMEOUT_MS

POLL_SECONDS = 1.0
sleep = asyncio.sleep
clock = time.monotonic


def is_running(result: dict[str, Any]) -> bool:
    job = result.get("job")
    return isinstance(job, dict) and job.get("state") == "running"


async def get(client: Any, args: dict[str, Any], timeout_ms: int) -> dict[str, Any]:
    until = clock() + timeout_ms / 1000
    while True:
        row: dict[str, Any] = await client.call("jobs.get", {"id": args["id"]}, LONG_TIMEOUT_MS)
        remaining = until - clock()
        if not is_running(row) or remaining <= 0:
            return row
        await sleep(min(POLL_SECONDS, remaining))


async def follow(client: Any, result: dict[str, Any], timeout_ms: int = RENDER_TIMEOUT_MS) -> dict[str, Any]:
    until = clock() + timeout_ms / 1000
    while is_running(result) and not result["job"].get("acknowledged"):
        remaining = until - clock()
        if remaining <= 0:
            break
        result = await get(client, {"id": result["job"]["id"]}, int(remaining * 1000))
    return result

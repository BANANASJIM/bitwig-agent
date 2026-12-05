from __future__ import annotations

from pathlib import PurePath
from typing import Any

from bitwig_agent.grid.bundled import device_parameters


async def catalog(client: Any, args: dict[str, Any], timeout_ms: int) -> dict[str, Any]:
    wanted = args.pop("parameters", False)
    result: dict[str, Any] = await client.call("devices.catalog", args, timeout_ms)
    if not wanted:
        return result
    status = await client.call("status", {"detail": "full"}, timeout_ms)
    known = device_parameters(status["grid"].get("hostVersion"))
    for row in result["devices"]:
        measured = known.get(PurePath(row.get("insert", {}).get("path", "")).name)
        if measured is not None:
            row["parameters"] = measured["names"]
    return result

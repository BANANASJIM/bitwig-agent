import argparse
import asyncio
import json
import sys
from pathlib import Path, PurePath
from typing import Any

from bitwig_agent.client import BridgeClient

READS = 5
SETTLE_SECONDS = 0.5


async def read_parameters(client: BridgeClient, ref: dict[str, Any]) -> dict[str, list[str]]:
    parameters = (await client.call("parameters.list", {"target": ref}))["parameters"]
    rows = [row for row in parameters if "ref" in row]
    return {
        "names": list(dict.fromkeys(str(row["name"]) for row in rows)),
        "ids": list(dict.fromkeys(str(row["ref"]["id"]) for row in rows)),
    }


async def stable_parameters(client: BridgeClient, ref: dict[str, Any], name: str) -> dict[str, list[str]]:
    previous = await read_parameters(client, ref)
    for _ in range(READS):
        await asyncio.sleep(SETTLE_SECONDS)
        current = await read_parameters(client, ref)
        if current == previous:
            return current
        previous = current
    raise SystemExit(f"{name}: parameters.list did not settle in {READS} reads")


async def measure(port: int, track_name: str) -> tuple[str, dict[str, dict[str, list[str]]]]:
    client = BridgeClient(port)
    version = (await client.call("status", {"detail": "full"}))["grid"]["hostVersion"]
    track = next(t["ref"] for t in (await client.call("tracks.list", {}))["tracks"] if t["ref"]["name"] == track_name)
    if (await client.call("devices.list", {"target": track}))["window"]["total"]:
        raise SystemExit(f"track {track_name} is not empty")
    rows = (await client.call("devices.catalog", {}))["devices"]
    files = sorted(
        {row["insert"]["path"] for row in rows if row.get("insert", {}).get("kind") == "file"},
        key=lambda p: PurePath(p).name,
    )
    found: dict[str, dict[str, list[str]]] = {}
    for path in files:
        name = PurePath(path).name
        if not name.endswith(".bwdevice"):
            continue
        if name in found:
            raise SystemExit(f"two catalog files are named {name}")
        inserted = await client.call("devices.insert", {"to": track, "insert": {"kind": "file", "path": path}})
        if inserted["outcome"] != "applied":
            raise SystemExit(f"{name}: devices.insert {inserted}")
        found[name] = await stable_parameters(client, inserted["ref"], name)
        deleted = await client.call("devices.delete", {"target": inserted["ref"]})
        if deleted["outcome"] != "applied":
            raise SystemExit(f"{name}: devices.delete {deleted}")
        print(name, len(found[name]["names"]), flush=True)
    return version, found


DESCRIPTION = """Measure the parameter names and ids of Bitwig's factory devices on a native host (data for devices.catalog).

Usage: python scripts/device_parameters.py --port PORT --track NAME --out src/bitwig_agent/data/device_parameters.json

Run it on a disposable project with an empty track NAME: each factory device is inserted into that track,
read with parameters.list until two reads agree, and deleted again. The measured version joins an existing table when its devices are identical, else a new table is added. It stops at the first call that is not applied (never retries).
"""


def main() -> int:
    parser = argparse.ArgumentParser(description=DESCRIPTION, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--track", required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    version, found = asyncio.run(measure(args.port, args.track))
    tables = json.loads(args.out.read_text(encoding="utf-8"))["tables"] if args.out.exists() else []
    for table in tables:
        table["versions"] = [v for v in table["versions"] if v != version]
    tables = [table for table in tables if table["versions"]]
    for table in tables:
        if table["devices"] == found:
            table["versions"].append(version)
            break
    else:
        tables.append({"versions": [version], "devices": found})
    args.out.write_text(json.dumps({"tables": tables}, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())

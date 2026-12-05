import argparse
import asyncio
import json
import sys
from pathlib import Path, PurePath

from bitwig_agent.client import BridgeClient


async def measure(port: int, track_name: str) -> tuple[str, dict[str, dict[str, list[str]]]]:
    client = BridgeClient(port)
    version = (await client.call("status", {"detail": "full"}))["grid"]["hostVersion"]
    track = next(t["ref"] for t in (await client.call("tracks.list", {}))["tracks"] if t["ref"]["name"] == track_name)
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
        parameters = (await client.call("parameters.list", {"target": inserted["ref"]}))["parameters"]
        rows_with_ref = [row for row in parameters if "ref" in row]
        found[name] = {
            "names": list(dict.fromkeys(str(row["name"]) for row in rows_with_ref)),
            "ids": list(dict.fromkeys(str(row["ref"]["id"]) for row in rows_with_ref)),
        }
        deleted = await client.call("devices.delete", {"target": inserted["ref"]})
        if deleted["outcome"] != "applied":
            raise SystemExit(f"{name}: devices.delete {deleted}")
        print(name, len(found[name]["names"]), flush=True)
    return version, found


DESCRIPTION = """Measure the parameter names and ids of Bitwig's factory devices on a native host (data for devices.catalog).

Usage: python scripts/device_parameters.py --port PORT --track NAME --out src/bitwig_agent/data/device_parameters_<version>.json

Run it on a disposable project with an empty track NAME: each factory device is inserted into that track,
read with parameters.list and deleted again. It stops at the first call that is not applied (never retries).
"""


def main() -> int:
    parser = argparse.ArgumentParser(description=DESCRIPTION, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--track", required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    version, found = asyncio.run(measure(args.port, args.track))
    if args.out.name != f"device_parameters_{version.replace('.', '_')}.json":
        raise SystemExit(f"{args.out.name} is not the file of host {version}")
    args.out.write_text(json.dumps(found, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())

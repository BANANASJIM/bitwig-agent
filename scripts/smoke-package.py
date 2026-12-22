#!/usr/bin/env python3
"""Smoke an installed package's offline CLI and real MCP discovery, not Bitwig.

Run with the consumer environment's Python, preferably with -I. All entry points
run outside the checkout; no extension download, installation, or host calls.
"""

import argparse
import asyncio
import json
import subprocess
import sys
import tempfile
from importlib import resources
from importlib.metadata import version
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

import bitwig_agent
from bitwig_agent.grid.bundled import bundled_schema, host_version
from bitwig_agent.protocol.shared import shared


def check_python_api() -> None:
    pkg = resources.files("bitwig_agent")
    if not pkg.joinpath("py.typed").is_file() or not pkg.joinpath("frontends/_namespaces.pyi").is_file():
        raise RuntimeError("Missing packaged typing files py.typed or frontends/_namespaces.pyi")
    with bitwig_agent.connect(read_only=True) as bw:
        if "tracks.list" not in bw.help()["tools"]:
            raise RuntimeError("Python API help() missing tracks.list")
        checked = bw.validate_batch([{"method": "transport.set", "params": {"tempo": 120.0}}])
        if checked != {"valid": True, "calls": 1}:
            raise RuntimeError(f"Unexpected validate_batch result: {checked}")
        try:
            bw.transport.set(tempo=120.0)
        except bitwig_agent.BridgeError as exc:
            if (exc.code, exc.reason) != ("refused", "read_only"):
                raise RuntimeError(f"Unexpected read-only error: {exc.error}") from exc
        else:
            raise RuntimeError("read_only=True failed to refuse transport.set")


def check_macos_assets() -> None:
    tables = [host["names"] for host in shared("host") if host.get("platform") == "macos"]
    if not tables:
        return
    source = resources.files("bitwig_agent").joinpath("audio/coreaudio.m")
    if not source.is_file() or not source.read_bytes().strip():
        raise RuntimeError("Missing or empty macOS capture source audio/coreaudio.m")
    for name in tables:
        table = shared(name)
        if not table.get("classes") or not table.get("members"):
            raise RuntimeError(f"Incomplete macOS name table shared/{name}.json")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--expected-version", help="Require this installed release version")
    args = parser.parse_args()
    installed_version = version("bitwig-agent")
    if args.expected_version is not None and installed_version != args.expected_version:
        raise RuntimeError(f"Expected {args.expected_version}, installed {installed_version}")
    if bundled_schema()["hostVersion"] != host_version() or not shared("display")["units"]:
        raise RuntimeError("Bundled shared data does not match the host target")
    check_macos_assets()
    check_python_api()
    executables = Path(sys.executable).parent
    installer = executables / "bitwig-agent-install"

    with tempfile.TemporaryDirectory() as cwd:
        subprocess.run([str(executables / "bitwig-agent"), "--help"], cwd=cwd, check=True, timeout=30)
        subprocess.run([str(installer), "--version"], cwd=cwd, check=True, timeout=30)
        config = json.loads(
            subprocess.check_output([str(installer), "--mcp-config"], cwd=cwd, text=True, encoding="utf-8", timeout=30)
        )["mcpServers"]["bitwig-agent"]

        async def check() -> None:
            async with (
                stdio_client(StdioServerParameters(**config, cwd=cwd)) as streams,
                ClientSession(*streams) as session,
            ):
                initialized = await session.initialize()
                if initialized.server_info.version != installed_version:
                    raise RuntimeError(f"MCP version mismatch: {initialized.server_info.version}")
                tools = await session.list_tools()
                names = {tool.name for tool in tools.tools}
                if not {"tracks_list", "notes_set"} <= names:
                    raise RuntimeError(f"Missing expected MCP tools: {names}")
                print(
                    f"{initialized.server_info.name} {installed_version}: "
                    f"{len(names)} tools via installed configuration; "
                    f"MCP SDK {version('mcp')}; no native-host calls"
                )

        asyncio.run(asyncio.wait_for(check(), timeout=30))


if __name__ == "__main__":
    main()

import asyncio
import dataclasses
import json
import os
import sys
from pathlib import Path

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from reference_libraries import reference

from bitwig_agent.analysis_tree import pool
from bitwig_agent.core import jobs
from bitwig_agent.core.invoke import invoke
from bitwig_agent.frontends.mcp import envelope_result
from bitwig_agent.protocol import TOOLS


@pytest.fixture(autouse=True)
def hermetic_environment(tmp_path_factory, monkeypatch, request):
    if request.node.get_closest_marker("local_resource"):
        return
    for name in [n for n in os.environ if n.startswith(("BITWIG_", "BWA_"))]:
        monkeypatch.delenv(name)
    home = tmp_path_factory.mktemp("home")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    for name, sub in (("XDG_CACHE_HOME", ".cache"), ("XDG_CONFIG_HOME", ".config"), ("XDG_DATA_HOME", ".local/share")):
        monkeypatch.setenv(name, str(home / sub))
    monkeypatch.setenv("BITWIG_INSTALLATION_ROOT", str(home / "no-bitwig-install"))


@pytest.fixture
def install_root():
    return Path(os.environ["BITWIG_INSTALLATION_ROOT"])


@pytest.fixture
def anyio_backend():
    return "asyncio"


class MockHost:
    def __init__(self):
        self.requests = []
        self.connections = 0
        self.port = 0
        self.reply = lambda request: {"id": request["id"], "result": {"status": "observed"}}
        self.delay = 0
        self.tasks = set()

    async def handle(self, reader, writer):
        task = asyncio.current_task()
        self.tasks.add(task)
        self.connections += 1
        try:
            request = json.loads(await reader.readline())
            self.requests.append(request)
            await asyncio.sleep(self.delay)
            response = self.reply(request)
            if response is not None:
                writer.write(response if isinstance(response, bytes) else (json.dumps(response) + "\n").encode())
                await writer.drain()
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except (ConnectionError, OSError):
                pass  # A deliberately malformed/oversized fixture may be disconnected.
            finally:
                self.tasks.discard(task)


@pytest.fixture
async def host():
    host = MockHost()
    server = await asyncio.start_server(host.handle, "127.0.0.1", 0)
    host.port = server.sockets[0].getsockname()[1]
    try:
        async with server:
            yield host
    finally:
        pending = list(host.tasks)
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)


@pytest.fixture
def all_methods(monkeypatch):
    """Expose every method in this process, for tests of the building blocks the surface hides."""
    for name, spec in list(TOOLS.items()):
        monkeypatch.setitem(TOOLS, name, dataclasses.replace(spec, expose=True))


@pytest.fixture
async def mcp_session(host):
    params = StdioServerParameters(
        command=sys.executable,
        args=["-c", "from bitwig_agent.frontends.mcp import main; main()"],
        env=dict(os.environ, BITWIG_AGENT_PORT=str(host.port)),
    )
    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
        initialized = await session.initialize()
        assert initialized.server_info.name == "Bitwig Agent"
        yield session


class CoreCaller:
    """Calls a method below the MCP adapter and shapes the answer as the adapter would."""

    async def call_tool(self, name, arguments):
        return envelope_result(await invoke(name, arguments))


@pytest.fixture
async def core(host, all_methods, monkeypatch):
    monkeypatch.setenv("BITWIG_AGENT_PORT", str(host.port))
    return CoreCaller()


@pytest.fixture
def in_process_pool(monkeypatch):
    async def completed(fn, tasks):
        for key, args in tasks.items():
            yield key, fn(*args)

    monkeypatch.setattr(pool, "completed", completed)


@pytest.fixture
def clock(monkeypatch):
    now = [0.0]

    async def sleep(seconds):
        now[0] += seconds

    monkeypatch.setattr(jobs, "sleep", sleep)
    monkeypatch.setattr(jobs, "clock", lambda: now[0])
    return now


@pytest.fixture
def music21():
    return reference("music21")

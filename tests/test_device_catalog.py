import asyncio
from typing import Any

from bitwig_agent import device_catalog
from bitwig_agent.core.invoke import Error, invoke
from bitwig_agent.grid.bundled import device_parameters
from bitwig_agent.protocol import validate_call
from bitwig_agent.protocol.shared import shared

ROWS: list[dict[str, Any]] = [
    {"name": "Filter+", "insert": {"kind": "file", "path": "/root/Library/devices/Synthetic.bwdevice"}},
    {"name": "Unmeasured", "insert": {"kind": "file", "path": "/root/Library/devices/Other.bwdevice"}},
    {"name": "Synth", "insert": {"kind": "vst3", "id": "0123456789abcdef0123456789abcdef"}},
]
MEASURED = {"Synthetic.bwdevice": {"names": ["Cutoff", "Resonance"], "ids": ["CUTOFF", "RESONANCE"]}}


class Host:
    def __init__(self):
        self.calls = []

    async def call(self, method, params, timeout_ms=5000):
        validate_call(method, {**params, "timeoutMs": timeout_ms}, host=True)
        self.calls.append(method)
        if method == "status":
            return {"grid": {"hostVersion": "6.1.10"}}
        return {"devices": [{**row, "insert": {**row["insert"]}} for row in ROWS]}


def catalog(host, args):
    envelope = asyncio.run(invoke("devices.catalog", args, host))
    assert not isinstance(envelope, Error), envelope
    return envelope.result


def test_parameters_true_adds_the_measured_names_of_factory_rows_only(monkeypatch):
    monkeypatch.setattr("bitwig_agent.device_catalog.device_parameters", lambda version: MEASURED)
    host = Host()
    rows = catalog(host, {"query": "x", "parameters": True})["devices"]
    assert rows[0]["parameters"] == ["Cutoff", "Resonance"]
    assert "parameters" not in rows[1]
    assert "parameters" not in rows[2]
    assert host.calls == ["devices.catalog", "status"]


def test_without_parameters_the_host_rows_are_returned_untouched():
    host = Host()
    rows = catalog(host, {"query": "x"})["devices"]
    assert all("parameters" not in row for row in rows)
    assert host.calls == ["devices.catalog"]


def test_the_shipped_measurements_list_names_and_ids_per_factory_device_file():
    measured = device_parameters("6.1.10")
    assert measured
    for file, entry in measured.items():
        assert file.endswith(".bwdevice")
        assert entry.keys() == {"names", "ids"}


def test_a_version_without_a_table_is_named_in_the_result(monkeypatch):
    monkeypatch.setattr("bitwig_agent.device_catalog.device_parameters", lambda version: {})
    result = catalog(Host(), {"parameters": True})
    assert result["parametersUnavailable"] == "6.1.10"
    assert all("parameters" not in row for row in result["devices"])


def test_every_supported_host_has_a_measured_table():
    for host in shared("host"):
        assert device_parameters(host["version"]), host["version"]


def test_catalog_does_not_mutate_caller_args(monkeypatch):
    monkeypatch.setattr("bitwig_agent.device_catalog.device_parameters", lambda version: MEASURED)
    args = {"query": "x", "parameters": True}
    before = dict(args)
    asyncio.run(device_catalog.catalog(Host(), args, 5000))
    assert args == before

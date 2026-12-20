"""Wire-level host outcomes must settle a write before the next batch entry can run."""

import json

import pytest

from bitwig_agent.client import BridgeClient
from bitwig_agent.frontends import cli
from bitwig_agent.protocol import TOOLS

pytestmark = pytest.mark.anyio

TEMPO = {"method": "transport.set", "params": {"tempo": 123}}
PLAY = {"method": "transport.set", "params": {"playing": True}}


@pytest.mark.parametrize(
    "reply",
    [
        {},
        {"outcome": None},
        {"outcome": "ok"},
        {"outcome": False},
        {"outcome": {}},
        {"outcome": []},
        {"job": {"state": "running", "id": "render:1", "method": "transport.set"}},
    ],
)
async def test_incomplete_host_write_is_unknown_and_never_retried(host, reply):
    host.reply = lambda request: {"id": request["id"], "result": reply}
    result = await BridgeClient(host.port).call("transport.set", {"tempo": 123})
    assert (result["outcome"], result["reason"], result["next"]) == ("unknown", "transport", "transport.get")
    assert "not retried" in result["message"]
    assert len(host.requests) == host.connections == 1


def assert_interrupted(host, rows):
    assert [r["params"] for r in host.requests] == [TEMPO["params"]]
    assert rows[0]["outcome"] == "unknown"
    assert rows[0]["next"] == "transport.get"
    assert rows[1] == {"outcome": "not_applied", "reason": "not_reached"}


@pytest.mark.parametrize("reply", [{}, {"outcome": "done"}, {"outcome": ["applied"]}])
async def test_unsettled_tempo_stops_cli_before_play(host, monkeypatch, reply):
    monkeypatch.setenv("BITWIG_AGENT_PORT", str(host.port))
    host.reply = lambda request: {"id": request["id"], "result": reply}
    lines = "\n".join(map(json.dumps, [TEMPO, PLAY]))
    out = await cli.execute(["batch"], stdin=lambda: lines)
    assert out.code == 3
    assert out.stderr == ""
    assert_interrupted(host, [json.loads(line) for line in out.stdout.splitlines()])


@pytest.mark.parametrize("reply", [{}, {"outcome": "done"}, {"outcome": ["applied"]}])
async def test_unsettled_tempo_stops_mcp_before_play(host, mcp_session, reply):
    host.reply = lambda request: {"id": request["id"], "result": reply}
    response = await mcp_session.call_tool("batch", {"calls": [TEMPO, PLAY]})
    assert response.is_error
    result = response.structured_content
    assert result["outcome"] == "unknown"
    assert "Never resend" in result["next"]
    assert_interrupted(host, result["entries"])


@pytest.mark.parametrize("method", ["export.audio", "tracks.bounce", "project.saveAs", "project.save"])
async def test_active_job_defers_the_outcome_until_completion(host, method):
    job = {"state": "running", "id": "job:abc:1", "method": method}
    host.reply = lambda request: {"id": request["id"], "result": {"job": job}}
    client = BridgeClient(host.port)
    params = TOOLS[method].host_examples[0]
    assert await client.call(method, params) == {"job": job}
    host.reply = lambda request: {"id": request["id"], "result": {"job": job, "outcome": "sent"}}
    assert (await client.call(method, params))["outcome"] == "unknown"
    job["state"] = "completed"
    host.reply = lambda request: {"id": request["id"], "result": {"job": job}}
    assert (await client.call(method, params))["outcome"] == "unknown"


@pytest.mark.parametrize("bad", [{"method": "project.save"}, {"id": ""}, {"id": None}])
async def test_job_must_identify_the_dispatched_write(host, bad):
    job = {"state": "running", "id": "render:abc:1", "method": "export.audio", **bad}
    host.reply = lambda request: {"id": request["id"], "result": {"job": job}}
    result = await BridgeClient(host.port).call("export.audio", TOOLS["export.audio"].host_examples[0])
    assert result["outcome"] == "unknown"


@pytest.mark.parametrize(
    ("method", "reply"),
    [
        ("transport.get", {"playing": False}),
        ("notes.get", {"notes": [], "count": 0, "complete": True}),
        ("ack", {"outcome": "applied", "released": True}),
        ("transport.set", {"outcome": "sent"}),
        ("transport.set", {"outcome": "already_matched"}),
        ("transport.set", {"outcome": "not_applied", "reason": "busy"}),
        ("transport.set", {"outcome": "unknown", "reason": "deadline", "next": "Inspect playback."}),
    ],
)
async def test_settled_results_and_reads_pass_through(host, method, reply):
    host.reply = lambda request: {"id": request["id"], "result": reply}
    assert await BridgeClient(host.port).call(method, TOOLS[method].host_examples[0]) == reply

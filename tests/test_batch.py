"""batch, the core composed method: N calls in, N entries out, in order, under the batch rule (PROTOCOL.md "Batches")."""

import asyncio
import itertools
import json
from typing import Any

import pytest
from composed_support import ANSWERS, FILTER, NEW_DEVICE, WRITE, BatchHost, ConfiguredHost
from mcp.types import CallToolRequestParams

from bitwig_agent import client as bridge_client
from bitwig_agent.core import batch
from bitwig_agent.core.invoke import Error, invoke
from bitwig_agent.errors import bridge_error
from bitwig_agent.frontends import cli, mcp
from bitwig_agent.protocol import TOOLS, validate_call
from bitwig_agent.protocol.base import SUCCEEDED, Outcome, leaf_rule_holds, shared_verification, worst
from bitwig_agent.protocol.tracks import EXAMPLE_TRACK

NOT_REACHED = {"outcome": "not_applied", "reason": "not_reached"}
STOPS = {"not_applied", "unknown", "error"}


def batch_call(host, args):
    """The batch method through the single call path, on the fake host."""
    return asyncio.run(invoke("batch", args, host))


async def run(script, calls=None):
    host, emitted = BatchHost(script), list[Any]()
    envelope = await batch.run(calls or [WRITE] * len(script), host, emitted.append)
    return host, emitted, envelope


def every_script(kinds, longest):
    return [script for n in range(1, longest + 1) for script in itertools.product(kinds, repeat=n)]


def test_n_calls_give_n_entries_in_order_and_nothing_runs_after_the_stop():
    """Every script of up to four answers: the property holds exhaustively, not just on sampled scripts."""

    async def check_all():
        for script in every_script(list(ANSWERS), 4):
            host, emitted, envelope = await run(script)
            result = envelope.result
            stop = next((i for i, kind in enumerate(script) if kind in STOPS), None)
            ran = len(script) if stop is None else stop + 1
            entries = result["entries"]
            assert len(entries) == len(emitted) == len(script), script
            assert len(host.calls) == ran, script  # nothing after the stop ran; sent, like any success, never stops
            for turn, kind in enumerate(script[:ran]):
                if kind == "error":
                    assert (entries[turn]["outcome"], entries[turn]["error"]["code"]) == ("not_applied", "unsafe_state")
                else:
                    assert entries[turn]["turn"] == turn, script  # input order
            assert entries[ran:] == [NOT_REACHED] * (len(script) - ran), script
            outcome = worst(entry["outcome"] for entry in entries)
            assert result["outcome"] == outcome
            shared = shared_verification(entries) if outcome is Outcome.APPLIED else None
            assert result.get("verification") == (shared and shared.value), script
            assert ("next" in result) == ("reason" in result) == (stop is not None), script
            assert envelope.failed == (outcome not in SUCCEEDED)
            assert leaf_rule_holds(result), script

    asyncio.run(check_all())


INVALID: dict[str, dict[str, Any]] = {
    "unknown": {"method": "tracks.sett", "params": {}},
    "read": {"method": "tracks.list"},
    "ack": {"method": "ack", "params": {"id": "routing.quarantine"}},
    "nested": {"method": "batch", "params": {"calls": [WRITE]}},
    "hidden": {"method": "grid.parameters.set", "params": {}},
    "params": {"method": "transport.set", "params": {"tempo": 19}},
}


def test_one_refused_call_refuses_the_batch_with_one_entry_per_call_and_runs_nothing():
    async def check_all():
        for script in every_script(["ok", *INVALID], 3):
            if "ok" in script and len(set(script)) == 1:
                continue
            calls = [WRITE if kind == "ok" else INVALID[kind] for kind in script]
            host, emitted, envelope = await run(["native"] * len(script), calls)
            assert isinstance(envelope, Error), script
            assert (host.calls, emitted) == ([], [])
            entries = envelope.error["entries"]
            assert len(entries) == len(script)
            for kind, entry in zip(script, entries, strict=True):
                assert (entry == NOT_REACHED) == (kind == "ok"), script
            first = next(i for i, kind in enumerate(script) if kind != "ok")
            assert envelope.error["code"] == "invalid_params"
            assert f"Call {first + 1} ({calls[first]['method']})" in envelope.error["message"]

    asyncio.run(check_all())


@pytest.mark.parametrize(
    ("call", "fragment"),
    [
        (INVALID["read"], "tracks.list is a read"),
        (INVALID["ack"], "ack cannot be batched"),
        (INVALID["nested"], "batch cannot contain batch"),
        (INVALID["unknown"], "Unknown method: tracks.sett"),
    ],
)
def test_reads_ack_and_batch_itself_cannot_be_batched(call, fragment):
    envelope = batch_call(BatchHost([]), {"calls": [WRITE, call]})
    assert isinstance(envelope, Error)
    assert fragment in envelope.error["entries"][1]["message"]
    assert envelope.error["entries"][0] == NOT_REACHED


def test_the_next_hint_names_what_is_done_and_what_is_left():
    def hint(script):
        return asyncio.run(run(script))[2].result["next"]

    assert hint(["native", "not_applied", "native", "native"]) == (
        "Call 2 (transport.set) stopped: Inspect this entry and the current state before any further write. Calls 3-4 were not run."
    )
    assert hint(["unknown", "native"]) == (
        "Call 1 (transport.set) stopped: Inspect with transport.get. Never resend it. Call 2 was not run."
    )
    assert "Inspect this entry" in hint(["error"])


def test_an_unknown_call_without_its_own_next_is_inspected_and_never_resent():
    result = batch.report([WRITE, WRITE, WRITE], [batch.call_path.Result({"outcome": "unknown", "reason": "deadline"})])
    assert result["next"] == (
        "Call 1 (transport.set) stopped: Inspect this entry and the current state before any further write. Never resend it. "
        "Calls 2-3 were not run."
    )


@pytest.mark.anyio
@pytest.mark.parametrize("failure", [ValueError, RuntimeError, KeyError, OSError])
async def test_internal_failure_during_a_write_stops_cli_and_mcp_without_replay(monkeypatch, failure):
    insert = {"method": "tracks.insert", "params": {"type": "instrument", "name": "Sketch"}}
    calls = [WRITE, insert, WRITE]
    host = ConfiguredHost(**{"transport.set": ANSWERS["native"], "tracks.insert": failure("broken handler")})
    monkeypatch.setattr(batch.call_path, "BridgeClient", lambda port: host)

    out = await cli.execute(["batch"], stdin=lambda: "\n".join(map(json.dumps, calls)))
    assert (out.code, out.stderr) == (3, "")
    rows = [json.loads(line) for line in out.stdout.splitlines()]
    assert rows[0] == ANSWERS["native"]
    assert rows[2] == NOT_REACHED
    assert (rows[1]["outcome"], rows[1]["reason"], rows[1]["next"]) == ("unknown", "internal", "tracks.list")
    assert "broken handler" in rows[1]["message"]
    assert "alternatives" not in rows[1]
    assert [name for name, _ in host.calls] == ["transport.set", "tracks.insert"]

    host.calls.clear()
    context: Any = None
    response = await mcp.call_tool(context, CallToolRequestParams(name="batch", arguments={"calls": calls}))
    assert response.is_error
    result = response.structured_content
    assert result["entries"] == rows
    assert (result["outcome"], result["reason"]) == ("unknown", "internal")
    assert "Never resend" in result["next"]
    assert "send it again" not in result["next"]
    assert "tracks.list" in result["next"]
    assert "Call 3 was not run" in result["next"]
    assert [name for name, _ in host.calls] == ["transport.set", "tracks.insert"]


def test_a_stopping_error_with_its_own_next_gives_it_in_the_hint():
    stale = batch.call_path.Error(bridge_error("target_changed", "Stale ref.", "tracks.list").error)
    result = batch.report([WRITE, WRITE], [stale])
    assert result["next"] == "Call 1 (transport.set) stopped: tracks.list Call 2 was not run."


def test_a_stopping_insert_that_already_created_its_device_is_never_resent():
    refused = bridge_error("unsupported_unit", "Cutoff shows a text display.")
    host = ConfiguredHost(**{"parameters.set": [refused]})
    insert = {"to": EXAMPLE_TRACK, "insert": FILTER, "params": {"Cutoff": {"display": "LP"}}}
    calls = [{"method": "devices.insert", "params": insert}, WRITE, WRITE]
    envelope = batch_call(host, {"calls": calls})
    assert not isinstance(envelope, Error)
    hint = envelope.result["next"]
    assert hint.startswith("Call 1 (devices.insert) stopped: devices.insert applied")
    assert "do not repeat devices.insert" in hint
    assert "send it again" not in hint
    assert hint.endswith("Calls 2-3 were not run.")
    assert envelope.result["entries"][0]["ref"] == NEW_DEVICE
    assert [method for method, _ in host.calls] == ["status", "devices.insert", "parameters.list", "parameters.set"]


def test_mcp_refuses_a_timeout_inside_a_call_and_takes_malformed_calls_to_validation():
    refused = batch.refuse_call_timeouts({"calls": [WRITE, {"method": "tracks.set", "params": {"timeoutMs": 1000}}]})
    assert refused is not None
    assert refused.error["code"] == "invalid_params"
    assert "Call 2 (tracks.set): timeoutMs is not accepted" in refused.error["message"]
    assert refused.error["entries"][0] == NOT_REACHED
    assert refused.error["entries"][1]["reason"] == "invalid_params"
    for args in ({"calls": [WRITE]}, {"calls": "x"}, {"calls": [1, {"params": 2}]}, {}):
        assert batch.refuse_call_timeouts(args) is None


def test_a_batch_of_dry_runs_carries_no_outcome():
    report = batch.report([WRITE], [batch.call_path.Result({"dryRun": True})])
    assert report == {"entries": [{"dryRun": True}]}


def test_the_batch_tool_example_validates_and_composes_calls_the_client_runs():
    spec = TOOLS["batch"]
    assert not spec.host
    assert not spec.read_only
    for example in spec.examples:
        validate_call("batch", example)
    host = BatchHost(["native", "native"])
    envelope = batch_call(host, spec.examples[0])
    assert not isinstance(envelope, Error)
    assert envelope.result["outcome"] == "applied"
    assert envelope.result["verification"] == "native_readback"
    assert host.calls == ["tracks.set", "transport.set"]


def test_a_batch_is_one_to_a_thousand_and_twenty_four_calls():
    with pytest.raises(ValueError, match="calls"):
        validate_call("batch", {"calls": []})
    with pytest.raises(ValueError, match="calls"):
        validate_call("batch", {"calls": [WRITE] * 1025})
    target = {"method": "tracks.set", "params": {"target": EXAMPLE_TRACK, "mute": True}}
    assert validate_call("batch", {"calls": [target] * 1024})[0]["calls"][0] == target


@pytest.mark.anyio
async def test_mcp_batch_tool_runs_writes_in_order_and_returns_one_entry_each(mcp_session, host):
    replies = iter(
        [
            {"outcome": "applied", "verification": "api_readback"},
            {"outcome": "sent"},
            {"outcome": "unknown", "reason": "not_observed"},
        ]
    )
    host.reply = lambda request: {"id": request["id"], "result": next(replies)}
    calls = [{"method": "tracks.set", "params": {"target": EXAMPLE_TRACK, "mute": True}}, WRITE, WRITE, WRITE]
    response = await mcp_session.call_tool("batch", {"calls": calls})
    result = response.structured_content
    assert response.is_error is True
    assert [e["outcome"] for e in result["entries"]] == ["applied", "sent", "unknown", "not_applied"]
    assert result["entries"][3] == NOT_REACHED
    assert (result["outcome"], result["reason"]) == ("unknown", "not_observed")
    assert [r["method"] for r in host.requests] == ["tracks.set", "transport.set", "transport.set"]

    timed = await mcp_session.call_tool("batch", {"calls": [{**WRITE, "params": {"playing": False, "timeoutMs": 900}}]})
    assert timed.is_error is True
    assert timed.structured_content["code"] == "invalid_params"
    assert "timeoutMs" in timed.structured_content["message"]
    assert [e.get("outcome") or e.get("code") for e in timed.structured_content["entries"]] == ["invalid_params"]

    refused = await mcp_session.call_tool("batch", {"calls": [WRITE, {"method": "tracks.list"}]})
    assert refused.is_error is True
    assert [e.get("code") for e in refused.structured_content["entries"]] == [None, "invalid_params"]
    assert len(host.requests) == 3

    listed = {tool.name: tool for tool in (await mcp_session.list_tools()).tools}
    assert listed["batch"].input_schema["required"] == ["calls"]


SECOND_TRACK = {"kind": "track", "id": "22222222-2222-2222-2222-222222222222", "name": "Bass"}
SLOT_TARGET = {
    "kind": "slot",
    "track": EXAMPLE_TRACK,
    "scene": {"kind": "scene", "index": 0, "name": "Scene 1"},
}


def arranger_insert(track, start, length, name):
    return {
        "method": "clips.insert",
        "params": {"to": {"track": track, "start": start}, "length": length, "name": name},
    }


def test_batch_reports_all_overlapping_arranger_clips_without_running():
    calls = [
        arranger_insert(EXAMPLE_TRACK, 0, 8, "Verse A"),
        arranger_insert(EXAMPLE_TRACK, 4, 8, "Verse B"),
        arranger_insert(EXAMPLE_TRACK, 12, 4, "Chorus"),
        arranger_insert(SECOND_TRACK, 0, 8, "Bass A"),
        arranger_insert(SECOND_TRACK, 2, 4, "Bass B"),
        arranger_insert(EXAMPLE_TRACK, 6, 4, "Bridge"),
    ]
    host = BatchHost(["native"] * len(calls))
    envelope = batch_call(host, {"calls": calls})
    assert isinstance(envelope, Error)
    assert host.calls == []
    assert (envelope.error["code"], envelope.error["reason"]) == ("conflict", "overlap")
    entries = envelope.error["entries"]
    assert [entries[0], entries[2], entries[3]] == [NOT_REACHED] * 3
    assert (entries[1]["code"], entries[1]["reason"]) == ("conflict", "overlap")
    assert all(part in entries[1]["message"] for part in ("Verse B", "Lead", "4..12", "call 1 ('Verse A', beats 0..8)"))
    assert all(part in entries[4]["message"] for part in ("Bass B", "Bass", "call 4 ('Bass A', beats 0..8)"))
    assert all(
        part in entries[5]["message"] for part in ("call 1 ('Verse A', beats 0..8)", "call 2 ('Verse B', beats 4..12)")
    )
    assert all(
        part in envelope.error["message"]
        for part in (
            "3 of 6 calls refused, nothing ran.",
            "Call 2 (clips.insert):",
            "Call 5 (clips.insert):",
            "Call 6 (clips.insert):",
        )
    )


def test_batch_allows_adjacent_clips_different_tracks_and_launcher_slots():
    calls = [
        arranger_insert(EXAMPLE_TRACK, 0, 4, "Part 1"),
        arranger_insert(EXAMPLE_TRACK, 4, 4, "Part 2"),
        arranger_insert(SECOND_TRACK, 0.1, 0.7, "Frac 1"),
        arranger_insert(SECOND_TRACK, 0.7999999999999999, 1, "Frac 2"),
        {"method": "clips.insert", "params": {"to": SLOT_TARGET, "loop": {"length": 4}, "name": "Loop"}},
    ]
    host = BatchHost(["native"] * len(calls))
    envelope = batch_call(host, {"calls": calls})
    assert not isinstance(envelope, Error)
    assert envelope.result["outcome"] == "applied"
    assert host.calls == ["clips.insert"] * 5


def test_batch_combines_schema_and_overlap_refusals_under_invalid_params():
    mixed = [
        INVALID["params"],
        arranger_insert(SECOND_TRACK, 16, 8, "Intro"),
        arranger_insert(SECOND_TRACK, 20, 4, "Fill"),
    ]
    envelope = batch_call(BatchHost([]), {"calls": mixed})
    assert isinstance(envelope, Error)
    assert (envelope.error["code"], envelope.error["reason"]) == ("invalid_params", "invalid_params")
    assert envelope.error["entries"][0]["code"] == "invalid_params"
    assert envelope.error["entries"][1] == NOT_REACHED
    assert envelope.error["entries"][2]["reason"] == "overlap"
    assert "2 of 3 calls refused, nothing ran." in envelope.error["message"]


@pytest.mark.anyio
async def test_refuse_call_timeouts_handles_missing_and_invalid_methods():
    refused = batch.refuse_call_timeouts(
        {"calls": [{"params": {"timeoutMs": 1000}}, {"method": 123, "params": {"timeoutMs": 500}}]}
    )
    assert refused is not None
    assert refused.error["code"] == "invalid_params"
    assert "Call 1 (<missing>): timeoutMs is not accepted" in refused.error["message"]
    assert "Call 2 (<missing>): timeoutMs is not accepted" in refused.error["message"]

    non_mapping = batch.refused([123], [batch.call_path.invalid_params_error("bad")])
    assert "Call 1 (<invalid>): bad" in non_mapping.error["message"]

    context: Any = None
    response = await mcp.call_tool(
        context,
        CallToolRequestParams(name="batch", arguments={"calls": [{"params": {"timeoutMs": 1000}}]}),
    )
    assert response.is_error is True
    assert response.structured_content is not None
    assert response.structured_content["code"] == "invalid_params"
    assert "<missing>" in response.structured_content["message"]


class _TimedHost:
    def __init__(self, step_seconds: float = 0.0, clock: list[float] | None = None) -> None:
        self.step_seconds = step_seconds
        self.clock = clock
        self.calls: list[tuple[str, int]] = []

    async def call(self, method: str, params: dict[str, Any], timeout_ms: int = 5000) -> dict[str, Any]:
        self.calls.append((method, timeout_ms))
        if self.clock is not None:
            self.clock[0] += self.step_seconds
        return dict(ANSWERS["native"])


@pytest.mark.anyio
async def test_batch_enforces_timeout_ms_and_marks_remaining_entries_not_reached(monkeypatch):
    now = [0.0]
    monkeypatch.setattr(batch.time, "monotonic", lambda: now[0])

    slow: Any = _TimedHost(0.3, now)
    expired = await invoke("batch", {"calls": [WRITE, WRITE, WRITE], "timeoutMs": 200}, slow)
    assert not isinstance(expired, Error)
    assert slow.calls == [("transport.set", 200)]
    assert expired.result["outcome"] == "not_applied"
    assert expired.result["reason"] == "not_reached"
    assert expired.result["entries"] == [ANSWERS["native"], NOT_REACHED, NOT_REACHED]

    now[0] = 0.0
    fast: Any = _TimedHost(0.1, now)
    short_write = {"method": "transport.set", "params": {"playing": False, "timeoutMs": 150}}
    completed = await invoke("batch", {"calls": [WRITE, short_write], "timeoutMs": 1000}, fast)
    assert not isinstance(completed, Error)
    assert fast.calls == [("transport.set", 1000), ("transport.set", 150)]
    assert completed.result["outcome"] == "applied"
    assert completed.result["entries"] == [ANSWERS["native"], ANSWERS["native"]]

    now[0] = 0.0
    sub_min: Any = _TimedHost(0.15, now)
    tight = await invoke("batch", {"calls": [WRITE, WRITE], "timeoutMs": 200}, sub_min)
    assert not isinstance(tight, Error)
    assert sub_min.calls == [("transport.set", 200)]
    assert tight.result["outcome"] == "not_applied"
    assert tight.result["reason"] == "not_reached"
    assert tight.result["entries"] == [ANSWERS["native"], NOT_REACHED]

    now[0] = 0.0
    file_host: Any = _TimedHost(0.1, now)
    file_insert = {"method": "tracks.insert", "params": {"file": "/samples/lead.wav"}}
    bounded_file = await invoke("batch", {"calls": [file_insert], "timeoutMs": 10000}, file_host)
    assert not isinstance(bounded_file, Error)
    assert file_host.calls == [("tracks.insert", 10000)]
    assert bounded_file.result["outcome"] == "applied"


@pytest.mark.anyio
async def test_batch_min_timeout_100ms_runs_first_call_under_real_clock_and_ceils_remaining(monkeypatch):
    real_host: Any = _TimedHost()
    real_out = await invoke("batch", {"calls": [WRITE], "timeoutMs": 100}, real_host)
    assert not isinstance(real_out, Error)
    assert real_host.calls == [("transport.set", 100)]
    assert real_out.result["outcome"] == "applied"

    clock = [12345.6789]
    hash_cost = [0.0]

    async def fake_view_hash(_expected: str, _client: Any) -> None:
        clock[0] += hash_cost[0]

    monkeypatch.setattr(batch.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(batch, "_check_view_hash", fake_view_hash)

    # First call gets options.timeout_ms=100; after 0.8ms ceil(99.2)==100 runs call 2; after 1.6ms ceil(98.4)==99 skips call 3.
    step_host: Any = _TimedHost(0.0008, clock)
    step_out = await invoke("batch", {"calls": [WRITE, WRITE, WRITE], "timeoutMs": 100}, step_host)
    assert not isinstance(step_out, Error)
    assert step_host.calls == [("transport.set", 100), ("transport.set", 100)]
    assert step_out.result["entries"] == [ANSWERS["native"], ANSWERS["native"], NOT_REACHED]

    clock[0], hash_cost[0] = 1000.0, 0.0002
    fast_hash_host: Any = _TimedHost(0.0, clock)
    fast_out = await invoke("batch", {"calls": [WRITE], "timeoutMs": 100, "expectViewHash": "abc"}, fast_hash_host)
    assert not isinstance(fast_out, Error)
    assert fast_hash_host.calls == [("transport.set", 100)]
    assert fast_out.result["outcome"] == "applied"

    clock[0], hash_cost[0] = 1000.0, 0.05
    slow_hash_host: Any = _TimedHost(0.0, clock)
    slow_out = await invoke("batch", {"calls": [WRITE], "timeoutMs": 100, "expectViewHash": "abc"}, slow_hash_host)
    assert not isinstance(slow_out, Error)
    assert slow_hash_host.calls == []
    assert slow_out.result["entries"] == [NOT_REACHED]


def test_batch_preflight_refuses_oversized_request_before_dispatching_earlier_writes(monkeypatch):
    automation_target = {"kind": "parameter", "owner": {"kind": "transport"}, "id": "tempo"}
    points_params: dict[str, Any] = {
        "target": automation_target,
        "points": [{"beat": float(i), "value": {"display": "1" * 240}} for i in range(60)],
    }
    points_call: dict[str, Any] = {"method": "automation.points.set", "params": points_params}
    validated_params, validated_timeout = validate_call("automation.points.set", points_params)
    _, framed = bridge_client._encode_request("automation.points.set", validated_params, validated_timeout)
    exact_size = len(framed)

    monkeypatch.setattr(bridge_client, "MAX_MESSAGE_BYTES", exact_size)
    ok_host = BatchHost(["native", "native"])
    ok_env = batch_call(ok_host, {"calls": [WRITE, points_call]})
    assert not isinstance(ok_env, Error)
    assert ok_env.result["outcome"] == "applied"
    assert ok_host.calls == ["transport.set", "automation.points.set"]

    monkeypatch.setattr(bridge_client, "MAX_MESSAGE_BYTES", exact_size - 1)
    refused_val = batch.validate_batch([WRITE, points_call])
    assert isinstance(refused_val, Error)
    assert refused_val.error["code"] == "invalid_params"
    assert refused_val.error["entries"][0] == NOT_REACHED
    assert refused_val.error["entries"][1]["code"] == "invalid_params"
    assert "too large" in refused_val.error["entries"][1]["message"]

    blocked_host = BatchHost(["native", "native"])
    refused_env = batch_call(blocked_host, {"calls": [WRITE, points_call]})
    assert isinstance(refused_env, Error)
    assert blocked_host.calls == []
    assert refused_env.error["entries"][0] == NOT_REACHED
    assert "Call 2 (automation.points.set):" in refused_env.error["message"]


def test_batch_preflight_refuses_real_16_mib_automation_points_set():
    automation_target = {"kind": "parameter", "owner": {"kind": "transport"}, "id": "tempo"}
    oversized = {
        "method": "automation.points.set",
        "params": {
            "target": automation_target,
            "points": [{"beat": i * 0.25, "value": {"display": "1" * 240}} for i in range(65_000)],
        },
    }
    host = BatchHost(["native", "native"])
    envelope = batch_call(host, {"calls": [WRITE, oversized]})
    assert isinstance(envelope, Error)
    assert host.calls == []
    assert envelope.error["code"] == "invalid_params"
    assert envelope.error["entries"][0] == NOT_REACHED
    assert "16 MiB" in envelope.error["entries"][1]["message"]


def test_batch_preflight_converts_json_serialization_value_error_to_invalid_params():
    launcher_clip = {
        "kind": "clip",
        "track": EXAMPLE_TRACK,
        "slot": {"scene": {"kind": "scene", "index": 0, "name": "Scene 1"}},
        "name": "Intro",
    }
    unserializable = {
        "method": "clips.set",
        "params": {
            "target": launcher_clip,
            "name": "New",
            "expect": {"nextActionLoopCount": 10**5000},
        },
    }
    refused_val = batch.validate_batch([WRITE, unserializable])
    assert isinstance(refused_val, Error)
    assert refused_val.error["code"] == "invalid_params"
    assert refused_val.error["entries"][0] == NOT_REACHED
    assert refused_val.error["entries"][1]["code"] == "invalid_params"
    assert "digits" in refused_val.error["entries"][1]["message"]

    host = BatchHost(["native", "native"])
    envelope = batch_call(host, {"calls": [WRITE, unserializable]})
    assert isinstance(envelope, Error)
    assert host.calls == []
    assert envelope.error["code"] == "invalid_params"
    assert envelope.error["entries"][0] == NOT_REACHED
    assert "Call 2 (clips.set):" in envelope.error["message"]

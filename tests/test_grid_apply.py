"""grid.apply against a fake Grid host that mirrors the guarded grid.* contracts (CAS, batch statuses)."""

import copy
import json
import math
import re
from datetime import datetime
from typing import Any

import pytest
from fakes import DEVICE, SPEC, TRACK, FakeGrid, apply_grid, assert_display_rejected, parse_arguments
from pydantic import ValidationError

from bitwig_agent.errors import BridgeError, bridge_error, unknown_result
from bitwig_agent.grid import apply as grid_apply
from bitwig_agent.grid import bundled, display, execute, layout, problems, raw_scales, values
from bitwig_agent.protocol import TOOLS, validate_call
from bitwig_agent.protocol.base import leaf_rule_holds
from bitwig_agent.protocol.grid import DEVICE as EXAMPLE_DEVICE
from bitwig_agent.protocol.recipes import BASS_MODULES, BASS_SPEC, BASS_TWEAK
from bitwig_agent.protocol.shared import shared
from bitwig_agent.protocol.topics import TOPICS


def test_fresh_build_then_idempotent_reapply_writes_nothing():
    host = FakeGrid()
    host.shift = 1  # native reflow: every insert lands one column right, forcing moves
    result = apply_grid(host, SPEC)
    assert result["outcome"] == "applied"
    assert result["verification"] == "native_readback"
    assert leaf_rule_holds(result)
    assert result["applied"] == {
        "inserted": 5,
        "replaced": 0,
        "renamed": 5,
        "moved": 5,
        "paramsWritten": 5,
        "connections": 3,
        "disconnected": 0,
        "deleted": 0,
    }
    assert set(result["moduleIds"]) == {m["name"] for m in SPEC["modules"]}
    assert [(m["x"], m["y"]) for m in (host.named(s["name"]) for s in SPEC["modules"])] == [
        (s["x"], s["y"]) for s in SPEC["modules"]
    ]
    assert host.param("H: env", "ATTACK") == 0.5
    assert host.param("H: acc", "STEPS") == 4
    assert host.param("H: acc", "MODE") == next(
        o["value"] for o in host.catalog["Accents"]["parameters"][3]["options"] if o["label"] == "Trigger"
    )
    assert host.source("H: add", "IN") == ("H: mul", "OUT")
    assert host.source("H: lp", "IN") == ("H: acc", "OUT")
    inserts = [c for m, c in host.calls if m == "grid.modules.insert"]
    assert len(inserts) == 1
    assert all("typeId" in e and "typeName" not in e for e in inserts[0]["modules"])
    host.calls.clear()
    again = apply_grid(host, SPEC)
    assert again["outcome"] == "already_matched"
    assert "verification" not in again
    assert host.writes() == []
    assert again["applied"] == dict.fromkeys(again["applied"], 0)
    assert again["alreadyMatched"] == {"modules": 5, "positions": 5, "params": 5, "connections": 3}


def test_insert_batches_of_sixteen():
    spec = {"target": DEVICE, "modules": [{"name": f"M{i}", "type": "Add", "x": i * 3, "y": 0} for i in range(20)]}
    host = FakeGrid()
    assert apply_grid(host, spec)["applied"]["inserted"] == 20
    assert [len(c["modules"]) for m, c in host.calls if m == "grid.modules.insert"] == [16, 4]


def test_topology_writes_get_the_long_timeout():
    host = FakeGrid()
    host.shift = 1
    apply_grid(host, SPEC)
    by_method: dict[str, set[int]] = {}
    for method, timeout in host.timeouts:
        by_method.setdefault(method, set()).add(timeout)
    for method in (
        "grid.modules.insert",
        "grid.modules.set",
        "grid.modules.move",
        "grid.connections.set",
        "grid.parameters.set",
    ):
        assert by_method[method] == {60000}, method
    assert by_method["grid.get"] == {5000}


def test_insert_batches_shrink_when_entries_are_slow(monkeypatch):
    host = FakeGrid()
    monkeypatch.setattr(execute, "monotonic", lambda: host.now)
    host.insert_seconds = 2.0  # 16 entries x 2 s = 32 s > 25% of the 60 s timeout
    spec = {"target": DEVICE, "modules": [{"name": f"M{i}", "type": "Add", "x": i * 3, "y": 0} for i in range(30)]}
    assert apply_grid(host, spec)["applied"]["inserted"] == 30
    assert [len(c["modules"]) for m, c in host.calls if m == "grid.modules.insert"] == [16, 7, 7]


def test_insert_batches_start_halved_on_a_large_graph():
    host = FakeGrid()
    for i in range(execute.LARGE_GRAPH_MODULES):
        host.add("Add", f"other {i}", x=i * 3, y=40)
    spec = {"target": DEVICE, "modules": [{"name": f"M{i}", "type": "Add", "x": i * 3, "y": 0} for i in range(20)]}
    assert apply_grid(host, spec)["applied"]["inserted"] == 20
    assert [len(c["modules"]) for m, c in host.calls if m == "grid.modules.insert"] == [8, 12]


def test_next_insert_batch_uses_slowest_entry_and_host_time_stops():
    applied = [{"outcome": "applied"}] * 4
    assert execute.next_insert_batch(16, 0.04, {"modules": applied}) == 16
    assert execute.next_insert_batch(16, 0.04, {"modules": applied, "slowestEntryMs": 5000}) == 3
    cut = {
        "modules": applied
        + [{"outcome": "not_applied", "reason": "deadline"}]
        + [{"outcome": "not_applied", "reason": "not_reached"}] * 3
    }
    assert execute.next_insert_batch(8, 0.04, cut) == 4


def test_param_change_only():
    host = FakeGrid()
    apply_grid(host, SPEC)
    host.calls.clear()
    spec = copy.deepcopy(SPEC)
    spec["modules"][2]["params"]["ATTACK"] = 0.75
    result = apply_grid(host, spec)
    assert host.writes() == ["grid.parameters.set"]
    assert result["applied"]["paramsWritten"] == 1
    assert result["alreadyMatched"]["params"] == 4
    assert host.param("H: env", "ATTACK") == 0.75
    sent = next(c for m, c in host.calls if m == "grid.parameters.set")["writes"][0]
    assert sent["expectedKind"] == "float"
    assert sent["expectedValue"] == 0.5
    assert sent["value"] == 0.75


def test_connection_change_only():
    host = FakeGrid()
    apply_grid(host, SPEC)
    host.calls.clear()
    spec = copy.deepcopy(SPEC)
    spec["connections"][0] = {"from": "H: mul.OUT", "to": "H: add.IN2"}
    result = apply_grid(host, spec)
    assert host.writes() == ["grid.connections.set"]
    assert result["applied"]["connections"] == 1
    assert result["alreadyMatched"]["connections"] == 2
    assert host.source("H: add", "IN2") == ("H: mul", "OUT")
    assert host.source("H: add", "IN") == ("H: mul", "OUT")
    # replacing a cable sends the live source as the CAS
    host.calls.clear()
    apply_grid(host, {**spec, "connections": [{"from": "H: env.OUT", "to": "H: add.IN"}]})
    sent = next(c for m, c in host.calls if m == "grid.connections.set")["connections"][0]
    assert sent["expectedSource"] is not None
    assert host.source("H: add", "IN") == ("H: env", "OUT")
    assert host.source("H: add", "IN2") == ("H: mul", "OUT")  # unlisted input left alone without prune


def test_dry_run_plans_without_writing():
    host = FakeGrid()
    result = apply_grid(host, SPEC, dryRun=True)
    assert result["dryRun"] is True
    assert host.writes() == []
    assert result["planned"]["inserted"] == 5
    assert result["planned"]["connections"] == 3
    assert result["planned"]["paramsWritten"] == 5
    assert len(result["plan"]["inserts"]) == 5
    assert result["plan"]["connections"][0] == {
        "from": "H: mul.OUT",
        "to": "H: add.IN",
        "previous": None,
    }
    host2 = FakeGrid()
    apply_grid(host2, SPEC)
    host2.calls.clear()
    spec = copy.deepcopy(SPEC)
    spec["modules"][2]["params"]["ATTACK"] = 1.0
    spec["modules"][0]["x"] = 40
    plan = apply_grid(host2, spec, dryRun=True)
    assert host2.writes() == []
    assert plan["planned"]["paramsWritten"] == 1
    assert plan["planned"]["moved"] == 1
    assert plan["planned"]["inserted"] == 0
    assert plan["plan"]["moves"][0]["name"] == "H: mul"


def test_validation_failure_writes_nothing_and_suggests():
    host = FakeGrid()
    spec = copy.deepcopy(SPEC)
    spec["modules"][0]["type"] = "Multiplyy"
    spec["modules"][2]["params"] = {"ATAK": 1, "GATE": 1, "SUSTAIN": 7.0}
    spec["connections"] = [{"from": "H: add.OUTT", "to": "H: env.IN"}, {"from": "H: nope.OUT", "to": "H: env.GATE_IN"}]
    with pytest.raises(BridgeError) as err:
        apply_grid(host, spec)
    error = err.value.error
    assert error["reason"] == "invalid_params"
    assert "outcome" not in error
    text = " ".join(error["details"]["problems"])
    for needle in (
        "Multiplyy",
        "Multiply'",
        "ATAK",
        "ATTACK",
        "boolean parameter needs",
        "outside 0.0..1.0",
        "OUTT",
        "'OUT'",
        "nope",
    ):
        assert needle in text
    assert host.writes() == []


def test_existing_module_of_wrong_type_is_rejected_before_any_write():
    host = FakeGrid()
    host.add("Add", "H: mul")
    with pytest.raises(BridgeError) as err:
        apply_grid(host, SPEC)
    assert "H: mul" in err.value.error["message"]
    assert host.writes() == []


def test_stop_on_unknown_never_retries_and_reports():
    host = FakeGrid()
    raw = {
        "outcome": "unknown",
        "writes": [{"parameterId": "ATTACK", "outcome": "unknown", "reason": "readback_mismatch"}],
    }
    host.fail["grid.parameters.set"] = raw
    result = apply_grid(host, SPEC)
    assert result["outcome"] == "unknown"
    assert result["failure"] == {"phase": "params", "method": "params", "response": raw}
    assert result["notReached"]["phasesNotStarted"] == ["connections"]
    assert "ack <id>" in result["next"]
    assert result["applied"]["inserted"] == 5
    assert result["applied"]["connections"] == 0
    assert [m for m, _ in host.calls].count("grid.parameters.set") == 1
    assert "grid.connections.set" not in [m for m, _ in host.calls]


def test_stop_on_partial_and_on_host_error():
    host = FakeGrid()
    host.fail["grid.connections.set"] = {
        "outcome": "not_applied",
        "connections": [
            {"outcome": "applied"},
            {"outcome": "not_applied", "reason": "readback_mismatch"},
            {"outcome": "not_applied", "reason": "not_reached"},
        ],
    }
    result = apply_grid(host, SPEC)
    assert result["outcome"] == "not_applied"
    assert "reason" not in result
    assert result["failure"]["response"]["outcome"] == "not_applied"
    assert result["applied"]["paramsWritten"] == 5

    host = FakeGrid()
    host.fail["grid.modules.set"] = bridge_error("target_changed", "no")
    result = apply_grid(host, SPEC)
    assert result["outcome"] == "not_applied"  # inserts already landed
    assert result["reason"] == "target_changed"
    assert result["failure"]["response"]["error"]["code"] == "stale"
    assert result["notReached"]["phasesNotStarted"] == ["move", "params", "connections"]
    assert [m for m, _ in host.calls].count("grid.modules.set") == 1

    host = FakeGrid()
    host.fail["grid.modules.insert"] = unknown_result("deadline", "m")
    result = apply_grid(host, SPEC)
    assert (result["outcome"], result["reason"]) == ("unknown", "deadline")


def test_read_error_before_any_write_is_a_plain_error():
    host = FakeGrid()
    host.fail["grid.get"] = bridge_error("target_changed", "wrong device")
    with pytest.raises(BridgeError) as err:
        apply_grid(host, SPEC)
    assert err.value.error["reason"] == "target_changed"
    assert host.writes() == []


def populated_namespace_host():
    host = FakeGrid()
    apply_grid(host, SPEC)
    old = host.add("Add", "H: old", 20, 8)
    keep = host.add("Add", "X: keep", 20, 12)
    host.add("Add", "", 20, 16)  # unnamed
    host.conns[(host.named("H: add")["instanceId"], "IN2")] = (keep, "OUT")  # unlisted input of a spec module
    host.conns[(old, "IN")] = (host.named("H: mul")["instanceId"], "OUT")
    host.calls.clear()
    return host


def test_prune_deletes_only_inside_namespace_and_disconnects_unlisted_inputs():
    host = populated_namespace_host()
    result = apply_grid(host, SPEC, prune=True)
    assert result["applied"]["deleted"] == 1
    assert result["applied"]["disconnected"] == 1
    names = sorted(m["customName"] for m in host.mods.values())
    assert "H: old" not in names
    assert "X: keep" in names
    assert names.count("") == 1
    assert host.source("H: add", "IN2") is None
    deleted = [c for m, c in host.calls if m == "grid.modules.delete"]
    assert len(deleted) == 1


def test_without_prune_nothing_extra_is_touched():
    host = populated_namespace_host()
    result = apply_grid(host, SPEC)
    assert result["outcome"] == "already_matched"
    assert host.writes() == []
    plan = apply_grid(host, SPEC, prune=True, dryRun=True)
    assert plan["plan"]["deletes"] == ["H: old"]
    assert host.writes() == []
    assert apply_grid(host, SPEC, prune=True, namespace="Z: ", dryRun=True)["plan"]["deletes"] == []


def test_other_host_version_uses_live_catalog_and_checks_ports_after_insert():
    host = FakeGrid(version="9.9.9")
    assert apply_grid(host, SPEC)["outcome"] == "applied"
    assert any(m == "grid.catalog" for m, _ in host.calls)
    assert host.source("H: lp", "IN") == ("H: acc", "OUT")
    host = FakeGrid(version="9.9.9")
    bad = copy.deepcopy(SPEC)
    bad["connections"][0]["to"] = "H: add.NOPE"
    result = apply_grid(host, bad)
    assert result["outcome"] == "not_applied"
    assert result["failure"]["phase"] == "connections"
    assert "NOPE" in result["failure"]["response"]["error"]["message"]
    with pytest.raises(BridgeError):
        apply_grid(
            FakeGrid(version="9.9.9"),
            {**SPEC, "modules": [{"name": "A", "type": "Nonsuch", "x": 0, "y": 0}], "connections": []},
        )


def test_schema_and_cli_surface(tmp_path):
    with pytest.raises(ValueError, match=re.escape("1 validation error for GridApplyArgs")):
        validate_call("grid.apply", {**SPEC, "modules": SPEC["modules"] + [SPEC["modules"][0]]})
    with pytest.raises(ValueError, match=re.escape("1 validation error for GridApplyArgs")):
        validate_call("grid.apply", {**SPEC, "modules": [{"name": "A", "x": 0, "y": 0}], "connections": []})
    with pytest.raises(ValueError, match=re.escape("1 validation error for GridApplyArgs")):
        validate_call("grid.apply", {**SPEC, "connections": SPEC["connections"] + [SPEC["connections"][0]]})
    path = tmp_path / "patch.json"
    path.write_text(json.dumps(SPEC), encoding="utf-8")
    params, _ = parse_arguments("grid.apply", [f"@{path}", "--dryRun"])
    assert params["dryRun"] is True
    assert params["connections"][0]["from"] == "H: mul.OUT"
    params, _ = parse_arguments("grid.apply", ["-"], stdin=json.dumps(SPEC))
    assert params["modules"][0]["name"] == "H: mul"
    with pytest.raises(ValueError, match=re.escape("Given both as flag and in ARGS: namespace")):
        parse_arguments("grid.apply", [f"@{path}", "--namespace=Q"])


def test_display_comparison_uses_live_precision():
    assert display.display_matches("1.2 kHz", "1.20 kHz", "hertz")
    assert display.display_matches("1200 Hz", "1.20 kHz", "hertz")
    assert not display.display_matches("1.2 kHz", "1.19 kHz", "hertz")
    assert not display.display_matches("50 %", None, "percent")


def test_partial_insert_batch_still_names_what_landed_and_reapply_converges():
    spec = {
        "target": DEVICE,
        "namespace": "G: ",
        "modules": [{"name": f"G: m{i}", "type": "Add", "x": i * 3, "y": 0} for i in range(20)],
    }
    host = FakeGrid()
    host.insert_caps = [16, 2]
    host.cut_reason = "host_refused"
    result = apply_grid(host, spec)
    assert result["outcome"] == "not_applied"
    assert result["applied"]["inserted"] == 18
    assert result["applied"]["renamed"] == 18
    assert sorted(m["customName"] for m in host.mods.values() if m["customName"]) == sorted(
        f"G: m{i}" for i in range(18)
    )
    assert not [m for m in host.mods.values() if not m["customName"]]
    assert "unnamedModules" not in result
    assert result["notReached"]["inserted"] == 2
    again = apply_grid(host, spec, prune=True)
    assert again["outcome"] == "applied"
    assert again["applied"]["inserted"] == 2
    assert again["applied"]["deleted"] == 0
    assert len(host.mods) == 20


def test_unsettled_insert_reports_unnamed_modules():
    host = FakeGrid()
    host.fail["grid.modules.insert"] = {
        "outcome": "unknown",
        "modules": [
            {"outcome": "applied", "moduleId": host.add("Add", "", 50, 50)},
            {"outcome": "unknown", "reason": "deadline"},
        ],
    }
    result = apply_grid(
        host,
        {
            "target": DEVICE,
            "modules": [{"name": "A", "type": "Add", "x": 0, "y": 0}, {"name": "B", "type": "Add", "x": 3, "y": 0}],
        },
    )
    assert result["outcome"] == "unknown"
    assert list(result["unnamedModules"].values()) == ["A"]
    assert "grid.modules.set" not in [m for m, _ in host.calls]


@pytest.mark.parametrize(
    "params",
    [
        {"ATTACK": {"display": "10 hz"}},  # wrong unit for seconds
        {"ATTACK": {"display": "10 s"}},  # raw 2.154 outside 0..2
        {"ATTACK": {"display": "-1 ms"}},
        {"SUSTAIN": {"display": "banana"}},
        {"SUSTAIN": {"display": "500 %"}},  # raw outside range
    ],
)
def test_unwritable_display_is_rejected_offline(params):
    host = FakeGrid()
    with pytest.raises(BridgeError) as err:
        apply_grid(
            host, {"target": DEVICE, "modules": [{"name": "E", "type": "ADSR", "x": 0, "y": 0, "params": params}]}
        )
    assert err.value.error["reason"] == "invalid_params"
    assert host.writes() == []


def test_zero_default_display_is_rejected_offline_but_raw_value_works():
    host = FakeGrid()
    bad: dict[str, Any] = {
        "target": DEVICE,
        "modules": [{"name": "B", "type": "Bias", "x": 0, "y": 0, "params": {"VALUE": {"display": "50 %"}}}],
    }
    with pytest.raises(BridgeError) as err:
        apply_grid(host, bad)
    assert "zero" in err.value.error["message"]
    assert host.writes() == []
    bad["modules"][0]["params"] = {"VALUE": 0.5}
    assert apply_grid(host, bad)["applied"]["paramsWritten"] == 1


def parsed_quantity(unit, text):
    result = display.parse_quantity(unit, text)
    assert result is not None
    return result


def test_display_parser_accepts_sign_unicode_minus_and_leading_dot():
    q = parsed_quantity
    assert q("decibel", "+6.2 dB")[0] == 6.2
    assert q("decibel", "\u22126 dB")[0] == -6
    assert q("percent", ".5 %")[0] == 0.5
    assert q("hertz", "1.2 kHz")[0] == 1200
    assert display.display_matches("+6.2 dB", "6.20 dB", "decibel")


def test_overlapping_spec_layout_is_rejected_offline():
    host = FakeGrid()
    with pytest.raises(BridgeError) as err:
        apply_grid(
            host,
            {
                "target": DEVICE,
                "modules": [
                    {"name": "A", "type": "ADSR", "x": 0, "y": 0},
                    {"name": "B", "type": "Add", "x": 1, "y": 1},
                ],
            },
        )
    assert "overlap" in err.value.error["message"]
    assert host.writes() == []
    host.add("Add", "other", 0, 0)
    with pytest.raises(BridgeError) as err:
        apply_grid(host, {"target": DEVICE, "modules": [{"name": "A", "type": "Add", "x": 0, "y": 0}]})
    assert "other" in err.value.error["message"]
    assert host.writes() == []


def test_swap_is_ordered_through_a_free_anchor_and_terminates():
    host = FakeGrid()
    spec: dict[str, Any] = {
        "target": DEVICE,
        "modules": [
            {"name": "A", "type": "Add", "x": 0, "y": 0},
            {"name": "B", "type": "Add", "x": 3, "y": 0},
            {"name": "C", "type": "Add", "x": 6, "y": 0},
        ],
    }
    apply_grid(host, spec)
    swapped = {
        "target": DEVICE,
        "modules": [{**spec["modules"][0], "x": 3}, {**spec["modules"][1], "x": 0}, spec["modules"][2]],
    }
    result = apply_grid(host, swapped)  # the fake host rejects any move onto an occupied anchor
    assert result["outcome"] == "applied"
    assert result["applied"]["moved"] == 3
    assert (host.named("A")["x"], host.named("B")["x"], host.named("C")["x"]) == (3, 0, 6)
    chain = {
        "target": DEVICE,
        "modules": [{**spec["modules"][2], "x": 9}, {**spec["modules"][1], "x": 6}, {**spec["modules"][0], "x": 3}],
    }
    assert apply_grid(host, chain)["applied"]["moved"] == 2  # A already sits at 3; C and B vacate first, no parking


def test_already_matched_writes_are_reported_unchanged():
    host = FakeGrid()
    apply_grid(host, SPEC)
    host.calls.clear()
    spec = copy.deepcopy(SPEC)
    spec["modules"][2]["params"]["ATTACK"] = 0.9
    host.fail["grid.parameters.set"] = {
        "outcome": "already_matched",
        "writes": [{"parameterId": "ATTACK", "outcome": "already_matched"}],
    }
    result = apply_grid(host, spec)
    assert result["outcome"] == "already_matched"
    assert result["applied"]["paramsWritten"] == 0


def test_null_names_fail_closed_and_unexpected_errors_keep_the_report():
    host = FakeGrid()
    apply_grid(host, SPEC)
    host.calls.clear()
    real = host.row
    host.row = lambda m, params, full=False: {**real(m, params, full), "customName": None}  # type: ignore[method-assign]
    with pytest.raises(BridgeError) as err:
        apply_grid(host, SPEC)
    assert err.value.error["reason"] == "invalid_params"
    assert host.writes() == []
    host = FakeGrid()
    host.fail["grid.connections.set"] = {"outcome": "applied", "connections": [None]}
    result = apply_grid(host, SPEC)
    assert (result["outcome"], result["reason"]) == ("unknown", "internal")
    assert result["failure"]["method"] == "internal"
    assert result["applied"]["inserted"] == 5


def test_park_spot_is_always_free_and_converges():
    host = FakeGrid()
    host.add("Add", "P", 10, 0)
    host.add("Phasor", "A", 0, 0)  # 3x1
    host.add("Add", "B", 4, 0)
    spec = {
        "target": DEVICE,
        "modules": [
            {"name": "P", "type": "Add", "x": 2, "y": 0},
            {"name": "A", "type": "Phasor", "x": 4, "y": 0},
            {"name": "B", "type": "Add", "x": 0, "y": 0},
        ],
    }
    result = apply_grid(host, spec)  # the fake host rejects any move onto an occupied anchor
    assert result["outcome"] == "applied"
    assert result["applied"]["moved"] <= 6
    assert [(host.named(n)["x"], host.named(n)["y"]) for n in "PAB"] == [(2, 0), (4, 0), (0, 0)]
    host.calls.clear()
    assert apply_grid(host, spec)["outcome"] == "already_matched"
    assert host.writes() == []


def test_order_moves_is_bounded_on_impossible_layouts():
    size = {"A": (3, 1), "B": (3, 1)}
    plan = layout.order_moves({"A": (0, 0), "B": (3, 0)}, {"A": (3, 0), "B": (0, 0)}, size, [])
    assert len(plan) <= 4
    with pytest.raises(problems.SpecError):  # the target is blocked by an unmovable module
        layout.order_moves({"A": (0, 0)}, {"A": (5, 0)}, {"A": (1, 1)}, [(5, 0, 1, 1)])


def test_host_capabilities_bound_the_spec_and_block_quarantined_topology():
    spec = {"target": DEVICE, "modules": [{"name": f"M{i}", "type": "Add", "x": i * 3, "y": 0} for i in range(4)]}
    host = FakeGrid()
    host.caps_extra = {"moduleInsert": {"available": True, "maximumModules": 3}, "moduleMove": {"maximumModules": 5}}
    with pytest.raises(BridgeError) as err:
        apply_grid(host, spec)
    assert "host limit is 3" in err.value.error["message"]
    assert host.writes() == []
    quarantined = {"origin": "native_failure", "trackId": TRACK, "device": TRACK + "/1"}
    host.caps_extra = {"topologyQuarantine": {"state": "quarantined", "devices": [quarantined]}}
    with pytest.raises(BridgeError) as err:
        apply_grid(host, spec)
    assert "ack grid:<device>" in err.value.error["message"]
    assert host.writes() == []
    assert apply_grid(host, spec, dryRun=True)["dryRun"] is True
    other = {**quarantined, "trackId": "22222222-2222-2222-2222-222222222222"}
    host.caps_extra = {"topologyQuarantine": {"state": "quarantined", "devices": [other]}}
    assert apply_grid(host, spec)["outcome"] == "applied"
    host = FakeGrid()
    host.caps_extra = {"topologyAdmissionBlocked": True}
    with pytest.raises(BridgeError) as err:
        apply_grid(host, spec)
    assert "pending" in err.value.error["message"]
    host.caps_extra = {"moduleInsert": {"available": False}}
    with pytest.raises(BridgeError):
        apply_grid(host, spec)


def test_deadline_cut_batches_continue_with_the_remaining_modules():
    spec = {"target": DEVICE, "modules": [{"name": f"D{i}", "type": "Add", "x": i * 3, "y": 0} for i in range(20)]}
    host = FakeGrid()
    host.insert_caps = [5, 3]
    result = apply_grid(host, spec)
    assert result["outcome"] == "applied"
    assert result["applied"]["inserted"] == 20
    assert result["applied"]["renamed"] == 20
    assert [len(c["modules"]) for m, c in host.calls if m == "grid.modules.insert"] == [16, 8, 4, 8]
    assert not [m for m in host.mods.values() if not m["customName"]]


def test_unchanged_spec_reads_only_what_it_needs():
    host = FakeGrid()
    apply_grid(host, SPEC)
    host.calls.clear()
    assert apply_grid(host, SPEC)["outcome"] == "already_matched"
    names = [m for m, _ in host.calls]
    assert names.count("grid.get") == 2  # structure once, parameters once; no post-insert or post-param re-read
    assert host.writes() == []


def test_display_grammar_matches_the_host_trim_and_ascii_digits():
    q = display.parse_quantity
    assert q("decibel", "\u00a06 dB") is None
    assert q("decibel", "٣ dB") is None
    assert parsed_quantity("decibel", " 6 dB\t")[0] == 6


def test_string_panel_params_are_written_with_cas_and_idempotent():
    host = FakeGrid()
    text = "line 1\nline 2 \u00e9\U0001f600"
    spec: dict[str, Any] = {
        "target": DEVICE,
        "modules": [{"name": "C", "type": "Comment", "x": 0, "y": 0, "params": {"TEXT": text}}],
    }
    assert apply_grid(host, spec)["applied"]["paramsWritten"] == 1
    assert host.param("C", "TEXT") == text
    host.calls.clear()
    assert apply_grid(host, spec)["outcome"] == "already_matched"
    assert host.writes() == []
    apply_grid(host, {**spec, "modules": [{**spec["modules"][0], "params": {"TEXT": ""}}]})
    sent = next(c for m, c in host.calls if m == "grid.parameters.set")["writes"][0]
    assert sent["expectedKind"] == "string"
    assert sent["expectedValue"] == text
    assert sent["value"] == ""
    assert host.param("C", "TEXT") == ""


def test_string_param_validation():
    host = FakeGrid()
    mod = {"name": "C", "type": "Comment", "x": 0, "y": 0}
    for bad in (5, "x" * 1025, "\U0001f600" * 513):
        with pytest.raises(BridgeError) as err:
            apply_grid(host, {"target": DEVICE, "modules": [{**mod, "params": {"TEXT": bad}}]})
        assert err.value.error["reason"] == "invalid_params"
    apply_grid(host, {"target": DEVICE, "modules": [{**mod, "params": {"TEXT": "\U0001f600" * 512}}]}, dryRun=True)
    with pytest.raises(BridgeError):
        apply_grid(
            host, {"target": DEVICE, "modules": [{"name": "A", "type": "Add", "x": 0, "y": 0, "params": {"X": "s"}}]}
        )
    assert host.writes() == []


def test_empty_modules_prunes_namespace_only():
    host = populated_namespace_host()
    before = {m["customName"] for m in host.mods.values()}
    result = apply_grid(host, {"target": DEVICE, "namespace": "H: ", "prune": True, "modules": []})
    assert result["outcome"] == "applied"
    assert result["applied"]["deleted"] == 6
    left = {m["customName"] for m in host.mods.values()}
    assert left == {"X: keep", ""}
    assert before - left == {n for n in before if n.startswith("H: ")}
    assert (
        apply_grid(host, {"target": DEVICE, "namespace": "H: ", "prune": True, "modules": []})["outcome"]
        == "already_matched"
    )


@pytest.mark.parametrize("extra", [{}, {"prune": True}, {"namespace": "H: "}])
def test_empty_modules_needs_prune_and_namespace(extra):
    host = FakeGrid()
    with pytest.raises(ValueError, match="modules may be empty"):
        apply_grid(host, {"target": DEVICE, "modules": [], **extra})
    assert host.writes() == []


def replace_host():
    host = FakeGrid()
    host.add("Add", "R: a", 0, 0)
    host.add("Add", "R: src", 6, 0)
    host.conns[(host.named("R: a")["instanceId"], "IN")] = (host.named("R: src")["instanceId"], "OUT")
    return host


REPLACE_SPEC: dict[str, Any] = {
    "target": DEVICE,
    "modules": [
        {"name": "R: a", "type": "Multiply", "x": 0, "y": 0},
        {"name": "R: src", "type": "Add", "x": 6, "y": 0},
    ],
    "connections": [{"from": "R: src.OUT", "to": "R: a.IN"}],
}


def test_replace_default_refuses_and_opt_in_swaps_type_in_place_keeping_cords():
    host = replace_host()
    with pytest.raises(BridgeError) as err:
        apply_grid(host, REPLACE_SPEC)
    assert "exists as" in err.value.error["message"]
    assert host.writes() == []
    spec = copy.deepcopy(REPLACE_SPEC)
    other = host.add("Add", "Z: out", 30, 0)
    host.conns[(other, "IN")] = (host.named("R: a")["instanceId"], "OUT")
    plan = apply_grid(host, spec, replace=True, dryRun=True)
    assert plan["plan"]["replaces"] == ["R: a"]
    assert host.writes() == []
    assert "droppedConnections" not in plan["plan"]  # Multiply has OUT too: Replace Module keeps the cord
    result = apply_grid(host, spec, replace=True)
    assert result["outcome"] == "applied"
    assert (result["applied"]["replaced"], result["applied"]["deleted"], result["applied"]["inserted"]) == (1, 0, 0)
    assert host.named("R: a")["typeName"] == "Multiply"
    assert host.source("R: a", "IN") == ("R: src", "OUT")
    assert host.source("Z: out", "IN") == ("R: a", "OUT")
    assert {
        "op": "replace",
        "name": "R: a",
        "connectionsKept": 2,
        "connectionsDropped": 0,
        "sameModule": False,
    } in result["steps"]
    host.calls.clear()
    assert apply_grid(host, spec, replace=True)["outcome"] == "already_matched"
    assert host.writes() == []


def test_replace_reports_cords_on_ports_the_new_type_lacks():
    host = replace_host()
    host.conns[(host.named("R: a")["instanceId"], "IN2")] = (host.named("R: src")["instanceId"], "OUT")
    spec = copy.deepcopy(REPLACE_SPEC)
    spec["modules"][0]["type"] = "Amplify"  # IN and OUT, no IN2
    plan = apply_grid(host, spec, replace=True, dryRun=True)
    assert plan["plan"]["droppedConnections"] == ["R: src.OUT -> R: a.IN2"]
    assert any(w.startswith("replace may drop 1 cable(s)") for w in plan["warnings"])
    result = apply_grid(host, spec, replace=True)
    assert {
        "op": "replace",
        "name": "R: a",
        "connectionsKept": 1,
        "connectionsDropped": 1,
        "sameModule": False,
    } in result["steps"]
    assert host.source("R: a", "IN") == ("R: src", "OUT")


def test_replace_dropped_cables_uses_generated_label_for_unnamed_modules(monkeypatch):
    host = FakeGrid()
    target_id = host.add("Add", "R: a", 0, 0)
    unnamed_id = host.add("Add", "", 6, 0)
    host.conns[(target_id, "IN2")] = (unnamed_id, "OUT")
    real_row = host.row

    def row_with_diff_name(m, params, full=False):
        row = real_row(m, params, full)
        if m["instanceId"] == unnamed_id:
            row["name"] = "Add"
            row["ref"] = {**row["ref"], "name": "Add_6_0"}
        return row

    monkeypatch.setattr(host, "row", row_with_diff_name)
    undeclared_spec: dict[str, Any] = {
        "target": DEVICE,
        "modules": [{"name": "R: a", "type": "Amplify", "x": 0, "y": 0}],
        "connections": [],
    }
    plan = apply_grid(host, undeclared_spec, replace=True, dryRun=True)
    assert plan["plan"]["droppedConnections"] == ["Add_6_0.OUT -> R: a.IN2"]
    assert any("Add_6_0.OUT -> R: a.IN2" in w for w in plan["warnings"])

    live_host = FakeGrid(version="9.9.9")
    live_target = live_host.add("Add", "R: a", 0, 0)
    live_unnamed = live_host.add("Add", "", 6, 0)
    live_host.conns[(live_target, "IN2")] = (live_unnamed, "OUT")
    live_real_row = live_host.row

    def live_row_with_diff_name(m, params, full=False):
        row = live_real_row(m, params, full)
        if m["instanceId"] == live_unnamed:
            row["name"] = "Add"
            row["ref"] = {**row["ref"], "name": "Add_6_0"}
        return row

    monkeypatch.setattr(live_host, "row", live_row_with_diff_name)
    redeclared_spec: dict[str, Any] = {
        "target": DEVICE,
        "external": ["Add_6_0"],
        "modules": [{"name": "R: a", "type": "Multiply", "x": 0, "y": 0}],
        "connections": [{"from": "Add_6_0.OUT", "to": "R: a.IN2"}],
    }
    redeclared_plan = apply_grid(live_host, redeclared_spec, replace=True, dryRun=True)
    assert "droppedConnections" not in redeclared_plan["plan"]
    assert not any("replace may drop" in w for w in redeclared_plan.get("warnings", ()))


SAMPLE = {"file": "/samples/Kit.multisample"}


def test_a_sample_or_wavetable_is_loaded_when_its_module_is_inserted():
    host = FakeGrid()
    spec = {
        "target": DEVICE,
        "modules": [
            {"name": "S", "type": "Sampler", "x": 0, "y": 0, "sample": SAMPLE},
            {"name": "W", "type": "Wavetable", "x": 0, "y": 4, "wavetable": {"file": "/tables/Four.wt"}},
        ],
    }
    result = apply_grid(host, spec)
    inserted = next(p for m, p in host.calls if m == "grid.modules.insert")["modules"]
    assert [e.get("file") for e in inserted] == ["/samples/Kit.multisample", "/tables/Four.wt"]
    step = next(s for s in result["steps"] if s["op"] == "insert")
    assert step["files"] == {"S": "/samples/Kit.multisample", "W": "/tables/Four.wt"}
    assert step["fileContentReadBack"] is False


def test_a_file_needs_the_module_type_that_holds_it_and_loads_as_it():
    spec = {"target": DEVICE, "modules": [{"name": "S", "type": "Sine", "x": 0, "y": 0, "sample": SAMPLE}]}
    assert "sample needs type Sampler" in error_text(FakeGrid(), spec)
    table = {"name": "W", "type": "Wavetable", "x": 0, "y": 0, "wavetable": SAMPLE}
    assert "loads as a Sampler, not a Wavetable" in error_text(FakeGrid(), {"target": DEVICE, "modules": [table]})


def test_an_existing_module_keeps_its_file_unless_replace_reloads_it():
    host = FakeGrid()
    host.add("Sampler", "S", 0, 0)
    host.add("Add", "src", 10, 0)
    host.conns[(host.named("S")["instanceId"], "PITCH_IN")] = (host.named("src")["instanceId"], "OUT")
    spec = {
        "target": DEVICE,
        "modules": [
            {"name": "S", "type": "Sampler", "x": 0, "y": 0, "sample": SAMPLE},
            {"name": "src", "type": "Add", "x": 10, "y": 0},
        ],
        "connections": [{"from": "src.OUT", "to": "S.PITCH_IN"}],
    }
    kept = apply_grid(host, spec)
    assert kept["outcome"] == "already_matched"
    assert any("S: kept its loaded file" in w for w in kept["warnings"])
    assert host.writes() == []
    reloaded = apply_grid(host, spec, replace=True)
    call = next(p for m, p in host.calls if m == "grid.modules.replace")
    assert (call["typeId"], call["file"]) == (host.named("S")["typeId"], "/samples/Kit.multisample")
    assert reloaded["applied"]["replaced"] == 1
    step = next(s for s in reloaded["steps"] if s["op"] == "replace")
    assert (step["sameModule"], step["file"], step["fileContentReadBack"]) == (True, "/samples/Kit.multisample", False)
    assert host.source("S", "PITCH_IN") == ("src", "OUT")  # declared cords hold whatever the copy kept


def test_pre_moves_finish_before_a_wider_replacement_could_push_them():
    host = FakeGrid()
    host.add("Add", "A", 0, 0)  # 1 wide, replaced by 3-wide Accents
    host.add("Add", "B", 2, 0)  # moves to (4, 0): Accents at (0, 0) would cover (2, 0)
    spec = {
        "target": DEVICE,
        "modules": [
            {"name": "A", "type": "Accents", "x": 0, "y": 0, "replace": True},
            {"name": "B", "type": "Add", "x": 4, "y": 0},
        ],
    }
    result = apply_grid(host, spec)
    assert result["outcome"] == "applied"
    ops = [s["op"] for s in result["steps"]]
    assert ops.index("move") < ops.index("replace")
    assert (host.named("B")["x"], host.named("A")["typeName"]) == (4, "Accents")


def test_pre_moves_avoid_the_replaced_module_at_its_new_footprint():
    host = FakeGrid()
    host.add("Add", "A", 0, 0)
    host.add("Add", "B", 6, 0)  # wants (1, 0): free now, but inside 3-wide Accents at (0, 0)
    spec = {
        "target": DEVICE,
        "modules": [
            {"name": "A", "type": "Accents", "x": 10, "y": 4, "replace": True},
            {"name": "B", "type": "Add", "x": 1, "y": 0},
        ],
    }
    result = apply_grid(host, spec)
    assert result["outcome"] == "applied"
    assert (host.named("A")["x"], host.named("A")["y"], host.named("B")["x"]) == (10, 4, 1)


def _chain(new_type, d_wants):
    host = FakeGrid()
    host.add("Add", "A", 0, 0)
    host.add("Add", "D", 6, 0)
    host.add("Add", "X", 8, 0)
    spec = {
        "target": DEVICE,
        "modules": [
            {"name": "A", "type": new_type, "x": 10, "y": 4, "replace": True},
            {"name": "D", "type": "Add", "x": d_wants[0], "y": d_wants[1]},
            {"name": "X", "type": "Add", "x": 6, "y": 0},  # D's current cell: waits with D
        ],
    }
    return host, spec


@pytest.mark.parametrize(("new_type", "d_wants"), [("Accents", (1, 0)), ("Multiply", (0, 0))])
def test_a_module_waiting_for_a_replacement_holds_back_whatever_wants_its_cell(new_type, d_wants):
    host, spec = _chain(new_type, d_wants)  # P4 (3 wide) and P4b (same size)
    result = apply_grid(host, spec)
    assert result["outcome"] == "applied"
    assert [(host.named(n)["x"], host.named(n)["y"]) for n in "ADX"] == [(10, 4), d_wants, (6, 0)]
    ops = [s["op"] for s in result["steps"]]
    assert "move" not in ops[: ops.index("replace")]  # nothing pre-moved: D and X both wait for the settle moves


def test_a_pre_move_into_the_replaced_modules_old_cell_waits_for_the_replacement():
    host = FakeGrid()
    host.add("Add", "A", 0, 0)
    host.add("Add", "B", 6, 0)  # wants (0, 0), where A still stands until it is replaced and moved away
    spec = {
        "target": DEVICE,
        "modules": [
            {"name": "A", "type": "Multiply", "x": 10, "y": 4, "replace": True},
            {"name": "B", "type": "Add", "x": 0, "y": 0},
        ],
    }
    result = apply_grid(host, spec)
    assert result["outcome"] == "applied"
    assert [(host.named(n)["x"], host.named(n)["y"]) for n in "AB"] == [(10, 4), (0, 0)]


def test_a_stopped_replace_leaves_insert_and_the_later_phases_not_started():
    host = replace_host()
    host.fail["grid.modules.replace"] = {"outcome": "not_applied", "reason": "busy", "message": "busy"}
    result = apply_grid(host, REPLACE_SPEC, replace=True)
    assert result["failure"]["phase"] == "replace"
    assert result["notReached"]["phasesNotStarted"] == ["insert", "rename", "move", "params", "connections"]


def test_stop_during_name_existing_or_post_replace_rename_reports_all_unstarted_phases():
    # _name_existing fails before premove/replace/insert start (unnamed live module matched by generated name & moved)
    host = FakeGrid()
    host.add("Add", "", 0, 0)
    host.fail["grid.modules.set"] = bridge_error("target_changed", "rename failed")
    spec_existing = {
        "target": DEVICE,
        "modules": [
            {"name": "_Add_0_0", "type": "Add", "x": 3, "y": 0},
            {"name": "New", "type": "Multiply", "x": 6, "y": 0},
        ],
    }
    res1 = apply_grid(host, spec_existing)
    assert res1["failure"]["phase"] == "rename"
    assert res1["notReached"]["phasesNotStarted"] == [
        "premove",
        "replace",
        "insert",
        "move",
        "params",
        "connections",
    ]

    # post-replace _rename fails before insert starts
    rhost = replace_host()
    rhost.fail["grid.modules.set"] = bridge_error("target_changed", "post-replace rename failed")
    spec_replace = {
        "target": DEVICE,
        "modules": [
            *REPLACE_SPEC["modules"],
            {"name": "R: added", "type": "Add", "x": 16, "y": 0},
        ],
    }
    res2 = apply_grid(rhost, spec_replace, replace=True)
    assert res2["failure"]["phase"] == "rename"
    assert res2["notReached"]["phasesNotStarted"] == ["insert", "move", "params", "connections"]


def test_a_replace_only_spec_still_moves_the_new_module_to_its_spec_position():
    host = replace_host()
    spec = copy.deepcopy(REPLACE_SPEC)
    spec["modules"][0]["x"] = 20  # the replacement lands at the old (0, 0)
    result = apply_grid(host, spec, replace=True)
    assert {"op": "move", "name": "R: a", "to": [20, 0]} in result["steps"]
    assert (host.named("R: a")["x"], host.named("R: a")["typeName"]) == (20, "Multiply")


def test_a_replace_only_dry_run_is_structural_for_the_transport_preflight():
    host = replace_host()
    host.transport = {"playing": True}
    spec = {"target": DEVICE, "modules": [{"name": "R: a", "type": "Multiply", "x": 0, "y": 0}]}  # nothing else to do
    plan = apply_grid(host, spec, replace=True, dryRun=True)
    assert plan["plan"]["replaces"] == ["R: a"]
    assert [f["reason"] for f in plan["wouldFail"]] == ["unsafe_state"]


def test_a_reload_dry_run_says_its_cords_survival_is_observed_not_guaranteed():
    host = FakeGrid()
    host.add("Sampler", "S", 0, 0)
    spec = {"target": DEVICE, "modules": [{"name": "S", "type": "Sampler", "x": 0, "y": 0, "sample": SAMPLE}]}
    plan = apply_grid(host, spec, replace=True, dryRun=True)
    assert any("reload in place of S" in w and "observed" in w and "not guaranteed" in w for w in plan["warnings"])


def test_replace_per_module_only_affects_that_module():
    host = replace_host()
    host.add("Add", "R: other", 12, 0)
    spec = copy.deepcopy(REPLACE_SPEC)
    spec["modules"][0]["replace"] = True
    spec["modules"].append({"name": "R: other", "type": "Multiply", "x": 12, "y": 0})
    with pytest.raises(BridgeError) as err:
        apply_grid(host, spec)
    assert "R: other" in err.value.error["message"]
    assert "'R: a' exists" not in err.value.error["message"]
    assert host.writes() == []
    spec["modules"][1]["replace"] = False
    spec["modules"][2]["replace"] = True
    assert apply_grid(host, spec)["applied"]["replaced"] == 2


def test_notes_and_pitch_mod_warning():
    spec = {
        "target": DEVICE,
        "modules": [
            {"name": "o", "type": "Sine", "x": 0, "y": 0},
            {"name": "o2", "type": "Sine", "x": 6, "y": 0, "params": {"PITCH_MOD": 0.5}},
            {"name": "n", "type": "Add", "x": 12, "y": 0},
        ],
        "connections": [{"from": "n.OUT", "to": "o.PITCH_IN"}, {"from": "n.OUT", "to": "o2.PITCH_IN"}],
    }
    host = FakeGrid()
    result = apply_grid(host, spec, dryRun=True)
    assert [w for w in result["warnings"] if "PITCH_MOD" in w] == [
        "o: PITCH_IN is connected but PITCH_MOD is 0, so it has no effect (raw 1.0 = 120 semitones)"
    ]
    result = apply_grid(host, spec)
    assert [w for w in result["warnings"] if "PITCH_MOD" in w] == [
        "o: PITCH_IN is connected but PITCH_MOD is 0, so it has no effect (raw 1.0 = 120 semitones)"
    ]
    assert any(n.startswith("Sine: PITCH_IN is scaled by PITCH_MOD") for n in result["notes"])
    assert not any(n.startswith("Chance:") for n in result["notes"])
    assert any("voice lifetime" in n for n in result["notes"])
    assert len(result["notes"]) < 8


@pytest.mark.parametrize("version", list(dict.fromkeys(host["version"] for host in shared("host"))))
def test_notes_file_is_value_free_and_covers_catalog_types(version):
    notes = bundled.measured_notes(version)
    assert notes["hostVersion"] == version
    assert set(notes["modules"]) <= set(bundled.bundled_schema(version)["modules"])


def test_grid_data_follows_the_connected_host_and_offline_the_newest():
    newest = shared("host")[-1]["version"]
    assert bundled.bundled_schema()["hostVersion"] == newest
    assert bundled.bundled_schema("0.0.0")["hostVersion"] == newest
    assert bundled.measured_notes("6.1.4")["hostVersion"] == "6.1.4"


# --- seconds display writes ----------------------------------------------------------------------------------
def seconds_spec(params_env, params_gate=None):
    return {
        "target": DEVICE,
        "modules": [
            {"name": "E", "type": "ADSR", "x": 0, "y": 0, "params": params_env},
            {"name": "G", "type": "Gate Length", "x": 0, "y": 8, "params": params_gate or {}},
        ],
    }


def test_seconds_display_writes_converted_raw_and_is_idempotent():
    host = FakeGrid()
    spec = seconds_spec(
        {"ATTACK": {"display": "3 ms"}, "DECAY": {"display": "0.5 s"}}, {"LENGTH": {"display": "120 ms"}}
    )
    result = apply_grid(host, spec)
    assert result["applied"]["paramsWritten"] == 3
    writes = [w for m, c in host.calls if m == "grid.parameters.set" for w in c["writes"]]
    assert all("display" not in w and "shown" not in w for w in writes)  # the host only sees raw values
    assert host.param("E", "ATTACK") == pytest.approx(0.003 ** (1 / 3))
    assert host.param("E", "DECAY") == pytest.approx(0.5 ** (1 / 3))
    assert host.param("G", "LENGTH") == pytest.approx(math.log10(0.12))
    host.calls.clear()
    again = apply_grid(host, spec)
    assert again["outcome"] == "already_matched"
    assert host.writes() == []
    assert again["alreadyMatched"]["params"] == 3
    host.named("E")["params"]["ATTACK"].update(
        value=0.144, display="2.99 ms"
    )  # native pair one step off: 3 ms is a change
    assert apply_grid(host, spec)["applied"]["paramsWritten"] == 1


def test_seconds_dry_run_shows_the_converted_raw_value():
    result = apply_grid(FakeGrid(), seconds_spec({"ATTACK": {"display": "8 ms"}}), dryRun=True)
    entry = next(p for p in result["plan"]["params"] if p["parameterId"] == "ATTACK")
    assert entry["rawValue"] == pytest.approx(0.2)
    assert entry["to"] == {"display": "8 ms"}


@pytest.mark.parametrize(
    ("module", "param", "text"),
    [
        ("ADSR", "ATTACK", "1 kb"),
    ],
)
def test_unverified_seconds_display_is_rejected_offline(module, param, text):
    assert_display_rejected(module, param, text)


def test_seconds_table_matches_bundled_schema_and_nothing_else_fits():
    schema = bundled.bundled_schema()["modules"]
    seen = set()
    for name, info in schema.items():
        for p in info["parameters"]:
            if p.get("numericUnit") != "seconds":
                continue
            key = (name, p["parameterId"])
            shown = parsed_quantity("seconds", p["defaultDisplay"])
            fits = [
                k
                for k, (_, from_raw) in display.SECONDS_SCALES.items()
                if abs(from_raw(p["default"]) - shown[0]) <= shown[1] * 1.000001
            ]
            basis = display.DisplayBasis("seconds", p["default"], p["defaultDisplay"], p["minimum"], p["maximum"])
            args = (key[1], p["defaultDisplay"], basis, name)
            if key in display.SECONDS_PARAMS:
                mapping, raw, default_display = display.SECONDS_PARAMS[key]
                seen.add(key)
                assert fits == [mapping]
                assert default_display == p["defaultDisplay"]
                assert abs(raw - p["default"]) < 1e-4
                assert display.check_display(*args) == pytest.approx(p["default"], abs=0.01)
            elif key in raw_scales.RAW_SCALES:  # linear seconds: covered by test_raw_scales
                continue
            else:  # not writable by display: no mapping fits, or the only fit is the ambiguous raw 1.0
                assert fits == [] or p["default"] == 1.0, key
                with pytest.raises(problems.SpecError):
                    display.check_display(*args)
    assert seen == set(display.SECONDS_PARAMS)
    assert {"AD", "ADSR", "Logic Delay", "Gate Length"} <= {n for n, _ in seen}


def test_seconds_live_schema_converts_against_the_live_pair():
    host = FakeGrid(version="9.9.9")
    spec = seconds_spec({"ATTACK": {"display": "3 ms"}})
    result = apply_grid(host, spec)
    assert result["outcome"] == "applied"
    assert host.param("E", "ATTACK") == pytest.approx(0.003 ** (1 / 3))
    host.calls.clear()
    assert apply_grid(host, spec)["outcome"] == "already_matched"
    assert host.writes() == []


def test_conflicting_live_numeric_domain_rejects_bundled_display_conversion():
    from bitwig_agent.grid import params as grid_params  # noqa: PLC0415
    from bitwig_agent.grid.spec import TypeCatalog, parse_spec  # noqa: PLC0415

    schema = bundled.bundled_schema()
    spec = parse_spec(seconds_spec({"ATTACK": {"display": "125 ms"}}), TypeCatalog.bundled(schema))
    resolved = spec.resolved["E"]
    assert resolved.params["ATTACK"].checked == {"value": pytest.approx(0.5), "shown": "125 ms"}

    def live_row(domain, value, shown):
        return {
            "instanceId": "m-1",
            "parameters": [
                {
                    "supported": True,
                    "parameterId": "ATTACK",
                    "kind": "float",
                    "numericUnit": "seconds",
                    "numericDomain": domain,
                    "minimum": 0.0,
                    "maximum": 2.0,
                    "value": value,
                    "display": shown,
                }
            ],
        }

    # Conflicting live numericDomain (LINEAR vs bundled CUBE_ROOT) fails closed instead of sending bundled raw 0.5.
    with pytest.raises(problems.SpecError, match="conflicting"):
        grid_params.plan_params("E", resolved, live_row("LINEAR", 0.25, "250 ms"))

    # Even when live raw equals bundled raw (0.5 LINEAR = 500 ms != 125 ms), must reject rather than already_matched.
    with pytest.raises(problems.SpecError, match="conflicting"):
        grid_params.plan_params("E", resolved, live_row("LINEAR", 0.5, "500 ms"))

    # Even when bundled info omits numericDomain, conflicting live_raw vs bundled raw fails closed in _recheck_display.
    no_domain_info = copy.deepcopy(resolved.info)
    assert no_domain_info is not None
    for p in no_domain_info["parameters"]:
        p.pop("numericDomain", None)
    resolved_no_domain = copy.copy(resolved)
    resolved_no_domain.info = no_domain_info
    with pytest.raises(problems.SpecError, match="conflicting"):
        grid_params.plan_params("E", resolved_no_domain, live_row("LINEAR", 0.25, "250 ms"))

    # Matching live numericDomain agrees with bundled raw and plans the write cleanly.
    writes, matched = grid_params.plan_params("E", resolved, live_row("CUBE_ROOT", 0.63, "250 ms"))
    assert matched == 0
    assert writes[0]["write"]["value"] == pytest.approx(0.5)


# --- blocks ---------------------------------------------------------------------------------------------------
BLOCKS: dict[str, Any] = {
    "voice": {
        "params": {"atk": 0.5, "gain": 0.25, "rel": "20 ms"},
        "modules": [
            {"name": "mul", "type": "Bias", "x": 0, "y": 0, "params": {"VALUE": "${gain}"}},
            {
                "name": "env",
                "type": "ADSR",
                "x": 4,
                "y": 0,
                "params": {"ATTACK": "${atk}", "RELEASE": {"display": "${rel}"}},
            },
        ],
        "connections": [{"from": "mul.OUT", "to": "env.IN"}],
    }
}
BLOCK_SPEC: dict[str, Any] = {
    "target": DEVICE,
    "blocks": BLOCKS,
    "namespace": "V: ",
    "modules": [{"name": "V: sum", "type": "Add", "x": 20, "y": 0}],
    "instances": [
        {"block": "voice", "prefix": "V1: "},
        {"block": "voice", "prefix": "V2: ", "dy": 12, "args": {"atk": 0.1, "gain": 0.75}},
    ],
    "connections": [{"from": "V1: env.OUT", "to": "V: sum.IN"}, {"from": "V2: env.OUT", "to": "V: sum.IN2"}],
}


def test_blocks_expand_with_prefix_offset_and_typed_placeholders():
    host = FakeGrid()
    result = apply_grid(host, BLOCK_SPEC, dryRun=True)
    assert [i["modules"] for i in result["instances"]] == [["V1: mul", "V1: env"], ["V2: mul", "V2: env"]]
    assert {(i["name"], i["x"], i["y"]) for i in result["plan"]["inserts"]} >= {
        ("V1: mul", 0, 0),
        ("V2: env", 4, 12),
        ("V: sum", 20, 0),
    }
    assert len(result["plan"]["inserts"]) == 5
    assert host.writes() == []
    result = apply_grid(host, BLOCK_SPEC)
    assert result["outcome"] == "applied"
    assert result["instances"][1]["prefix"] == "V2: "
    assert result["applied"]["inserted"] == 5
    assert result["applied"]["connections"] == 4
    assert host.param("V1: env", "ATTACK") == 0.5
    assert host.param("V2: env", "ATTACK") == 0.1
    assert host.param("V2: mul", "VALUE") == 0.75
    assert host.param("V1: mul", "VALUE") == 0.25
    assert host.param("V1: env", "RELEASE") == pytest.approx(
        0.02 ** (1 / 3)
    )  # {display} placeholder reaches the seconds conversion
    assert (host.named("V2: env")["x"], host.named("V2: env")["y"]) == (4, 12)
    assert host.source("V1: env", "IN") == ("V1: mul", "OUT")
    assert host.source("V: sum", "IN2") == ("V2: env", "OUT")
    host.calls.clear()
    assert apply_grid(host, BLOCK_SPEC)["outcome"] == "already_matched"
    assert host.writes() == []


def test_blocks_are_checked_after_expansion():
    host = FakeGrid()

    def fails(spec, text):
        with pytest.raises(BridgeError) as err:
            apply_grid(host, spec)
        assert err.value.error["reason"] == "invalid_params"
        assert text in err.value.error["message"]
        assert host.writes() == []

    fails({**BLOCK_SPEC, "instances": [{"block": "voic", "prefix": "V1: "}]}, "unknown block")
    fails({**BLOCK_SPEC, "instances": [{"block": "voice", "prefix": "V1: ", "args": {"atack": 1}}]}, "unknown args")
    fails(
        {
            **BLOCK_SPEC,
            "instances": [{"block": "voice", "prefix": "V1: "}, {"block": "voice", "prefix": "V1: ", "dy": 12}],
        },
        "distinct prefixes",
    )
    fails(
        {**BLOCK_SPEC, "instances": [{"block": "voice", "prefix": "V1: "}, {"block": "voice", "prefix": "V2: "}]},
        "overlap",
    )  # same dx/dy
    fails(
        {
            **BLOCK_SPEC,
            "instances": [
                {"block": "voice", "prefix": "V1: ", "args": {"atk": 9}},
                {"block": "voice", "prefix": "V2: ", "dy": 12},
            ],
        },
        "outside",
    )
    bad = {"voice": {**BLOCKS["voice"], "connections": [{"from": "V1: mul.OUT", "to": "env.IN"}]}}
    fails({**BLOCK_SPEC, "blocks": bad}, "local module name")
    typo = {
        "voice": {
            **BLOCKS["voice"],
            "modules": [
                {**BLOCKS["voice"]["modules"][0], "params": {"VALUE": "${gian}"}},
                BLOCKS["voice"]["modules"][1],
            ],
        }
    }
    fails({**BLOCK_SPEC, "blocks": typo}, "placeholder")
    wrong_type = {
        "voice": {
            **BLOCKS["voice"],
            "modules": [
                {**BLOCKS["voice"]["modules"][0], "params": {"VALUE": "${rel}"}},
                BLOCKS["voice"]["modules"][1],
            ],
        }
    }
    fails({**BLOCK_SPEC, "blocks": wrong_type}, "needs a number")
    fails(
        {**BLOCK_SPEC, "connections": BLOCK_SPEC["connections"] + [{"from": "V: sum.OUT", "to": "V1: env.IN"}]},
        "repeats connection target",
    )


def test_blocks_schema_surface():
    with pytest.raises(ValueError, match=re.escape("1 validation error for GridApplyArgs")):
        validate_call("grid.apply", {"target": DEVICE, "instances": [{"block": "x"}]})  # instances without blocks
    with pytest.raises(ValueError, match=re.escape("1 validation error for GridApplyArgs")):
        validate_call("grid.apply", {"target": DEVICE})  # nothing to apply
    with pytest.raises(ValueError, match=re.escape("1 validation error for GridApplyArgs")):  # blocks do not nest
        validate_call(
            "grid.apply",
            {
                **BLOCK_SPEC,
                "blocks": {"b": {"modules": [{"name": "a", "type": "Add", "x": 0, "y": 0}], "instances": []}},
            },
        )
    args, _ = validate_call("grid.apply", {"target": DEVICE, "namespace": "V: ", "prune": True})
    assert "modules" not in args


# --- step arrays and voicing ----------------------------------------------------------------------------------
POLY = {
    "voices": 1,
    "voiceStacking": 1,
    "monoMode": "true_mono",
    "retriggerMode": "on_note_on",
    "notePriority": "last",
    "legatoGlide": False,
    "stealSameKey": False,
    "allowOverlappingNotes": False,
}


def steps_spec(steps, count=8, type_name="Pitches"):
    return {
        "target": DEVICE,
        "modules": [
            {"name": "S", "type": type_name, "x": 0, "y": 0, "params": {"STEPS": count, "DATA": {"steps": steps}}}
        ],
    }


def test_steps_are_written_with_prefix_cas_and_idempotent():
    host = FakeGrid()
    spec = steps_spec([1, 0, 0.5, 0.1])
    result = apply_grid(host, spec)
    assert result["outcome"] == "applied"
    assert host.param("S", "DATA")[:5] == [1.0, 0.0, 0.5, values.f32(0.1), 0.0]
    sent = [c for m, c in host.calls if m == "grid.parameters.set"]
    entry = next(w for c in sent for w in c["writes"] if w["expectedKind"] == "steps")
    assert entry["expectedValues"] == [0.0] * 4
    assert entry["values"] == [1, 0, 0.5, 0.1]
    assert "expectedValue" not in entry
    host.calls.clear()
    again = apply_grid(host, spec)
    assert again["outcome"] == "already_matched"
    assert host.writes() == []


def test_steps_change_writes_only_the_differing_array_and_reads_full_for_long_lists():
    host = FakeGrid()
    apply_grid(host, steps_spec([1, 1, 1], count=4))
    host.calls.clear()
    result = apply_grid(host, steps_spec([1, 1, 0] + [0.25] * 7, count=4))  # 10 entries > STEPS 4
    assert result["applied"]["paramsWritten"] == 1
    entry = next(w for m, c in host.calls if m == "grid.parameters.set" for w in c["writes"])
    assert entry["full"] is True
    assert entry["expectedValues"] == [1.0, 1.0, 1.0] + [0.0] * 7
    assert host.param("S", "DATA")[:10] == [1, 1, 0] + [0.25] * 7
    assert any(c.get("full") for m, c in host.calls if m == "grid.get")


def test_steps_dry_run_and_offline_validation_write_nothing():
    host = FakeGrid()
    assert apply_grid(host, steps_spec([1, 2]), dryRun=True)["dryRun"] is True
    assert host.writes() == []
    for spec in (steps_spec([1, 2], type_name="Add"), steps_spec([0] * 257), steps_spec([500]), steps_spec([])):
        with pytest.raises(BridgeError, match="nothing was written"):
            apply_grid(host, spec)
    assert host.writes() == []


def test_steps_longer_than_live_array_rejects_before_writing_on_existing_module():
    host = FakeGrid()
    host.add("Pitches", "S", 0, 0)
    with pytest.raises(BridgeError) as err:
        apply_grid(host, steps_spec([0.5] * 65))
    assert "array holds 64" in err.value.error["message"]
    assert host.writes() == []


def test_steps_block_placeholder_is_a_whole_list():
    host = FakeGrid()
    spec = {
        "target": DEVICE,
        "blocks": {
            "seq": {
                "params": {"row": [0.0]},
                "modules": [{"name": "g", "type": "Gates", "x": 0, "y": 0, "params": {"DATA": {"steps": "${row}"}}}],
            }
        },
        "instances": [
            {"block": "seq", "prefix": "A: ", "args": {"row": [1, 0, 1, 1]}},
            {"block": "seq", "prefix": "B: ", "dy": 6},
        ],
    }
    result = apply_grid(host, spec)
    assert result["outcome"] == "applied"
    assert host.param("A: g", "DATA")[:4] == [1, 0, 1, 1]
    assert host.param("B: g", "DATA")[:2] == [0, 0]
    host.calls.clear()
    assert apply_grid(host, spec)["outcome"] == "already_matched"
    assert host.writes() == []


def test_voicing_is_written_when_different_and_idempotent():
    host = FakeGrid()
    host.voicing = dict(POLY)
    spec = {
        "target": DEVICE,
        "modules": [{"name": "A", "type": "Add", "x": 0, "y": 0}],
        "voicing": {"voices": 8, "voiceStacking": 1, "monoMode": "true_mono"},
    }
    result = apply_grid(host, spec)
    assert result["applied"]["voicingFields"] == 1
    assert result["alreadyMatched"]["voicingFields"] == 2
    sent = [c for m, c in host.calls if m == "grid.voicing.set"]
    assert sent[0]["expected"] == {"voices": 1}
    assert sent[0]["set"] == {"voices": 8}
    assert host.voicing["voices"] == 8
    host.calls.clear()
    again = apply_grid(host, spec)
    assert again["outcome"] == "already_matched"
    assert host.writes() == []
    plan = apply_grid(host, {**spec, "voicing": {"voices": 2}}, dryRun=True)
    assert plan["plan"]["voicing"] == {"set": {"voices": 2}, "from": {"voices": 8}}
    assert host.voicing["voices"] == 8


def test_voicing_only_spec_and_stale_voicing_is_not_retried():
    host = FakeGrid()
    host.voicing = dict(POLY)
    spec = {"target": DEVICE, "modules": [], "prune": True, "namespace": "H: ", "voicing": {"monoMode": "digi_mono"}}
    assert apply_grid(host, spec)["applied"]["voicingFields"] == 1
    assert host.voicing["monoMode"] == "digi_mono"


def test_voicing_on_non_poly_grid_is_refused_before_any_write():
    host = FakeGrid()
    with pytest.raises(BridgeError) as err:
        apply_grid(host, {**SPEC, "voicing": {"voices": 4}})
    assert err.value.error["reason"] == "invalid_params"
    assert "no voicing model" in err.value.error["message"]
    assert host.writes() == []


def test_voicing_schema_surface():
    modules = [{"name": "A", "type": "Add", "x": 0, "y": 0}]
    for voicing in ({}, {"voices": 65}):
        with pytest.raises(ValidationError, match=re.escape("1 validation error for GridApplyArgs")):
            validate_call("grid.apply", {"target": DEVICE, "modules": modules, "voicing": voicing})


# --- preflight warnings, wouldFail and actionable errors ------------------------------------------------------
def messages(result, text):
    return [w for w in result.get("warnings", []) if text in w]


def test_device_phase_cable_warning_only_while_device_phase_is_on():
    mods = [
        {"name": "ph", "type": "Phasor", "x": 0, "y": 0},
        {"name": "st", "type": "Steps", "x": 8, "y": 0},
        {"name": "st2", "type": "Gates", "x": 16, "y": 0, "params": {"DEVICE_PHASE": False}},
    ]
    conns = [{"from": "ph.OUT", "to": "st.PHASE_IN"}, {"from": "ph.OUT", "to": "st2.PHASE_IN"}]
    result = apply_grid(FakeGrid(), {"target": DEVICE, "modules": mods, "connections": conns}, dryRun=True)
    assert [w.split(":")[0] for w in messages(result, "DEVICE_PHASE")] == ["st"]
    assert any(n.startswith("Steps: DEVICE_PHASE defaults to On") for n in result["notes"])


def test_keytrack_warning_needs_a_poly_grid_and_nonzero_keytrack():
    mods = [
        {"name": "f", "type": "SVF", "x": 0, "y": 0},
        {"name": "g", "type": "SVF", "x": 8, "y": 0, "params": {"KEYTRACK": 0}},
    ]
    conns = [{"from": "f.OUT", "to": "g.IN"}]
    spec = {"target": DEVICE, "modules": mods, "connections": conns}
    note_grid = apply_grid(FakeGrid(), spec, dryRun=True)
    assert not messages(note_grid, "KEYTRACK")
    host = FakeGrid()
    host.voicing = {"voices": 8, "voiceStacking": 1, "monoMode": "true_mono"}
    result = apply_grid(host, spec, dryRun=True)
    assert [w.split(":")[0] for w in messages(result, "KEYTRACK")] == ["f"]


def test_keytrack_warning_names_actual_grid_device_instead_of_hardcoding_poly_grid():
    fx_grid = {**DEVICE, "name": "FX Grid"}
    host = FakeGrid()
    host.voicing = {"voices": 8, "voiceStacking": 1, "monoMode": "true_mono"}
    mods = [
        {"name": "comb", "type": "Comb", "x": 0, "y": 0, "params": {"KEYTRACK": 1.0}},
        {"name": "out", "type": "Audio Out", "x": 8, "y": 0},
    ]
    conns = [{"from": "comb.OUT", "to": "out.IN"}]
    result = apply_grid(host, {"target": fx_grid, "modules": mods, "connections": conns}, dryRun=True)
    [warning] = messages(result, "KEYTRACK")
    assert "FX Grid" in warning
    assert "in a Poly Grid" not in warning
    note_grid = {**DEVICE, "name": "Note Grid"}
    [note_warning] = messages(
        apply_grid(host, {"target": note_grid, "modules": mods, "connections": conns}, dryRun=True), "KEYTRACK"
    )
    assert "Note Grid" in note_warning
    assert "in a Poly Grid" not in note_warning
    blank_grid = {**DEVICE, "name": "   "}
    [fallback_warning] = messages(
        apply_grid(host, {"target": blank_grid, "modules": mods, "connections": conns}, dryRun=True), "KEYTRACK"
    )
    assert "in this Grid" in fallback_warning
    assert "in a Poly Grid" not in fallback_warning


def test_dangling_modules_are_flagged_but_note_in_is_not():
    mods = [
        {"name": "n", "type": "Note In", "x": 0, "y": 0},
        {"name": "lonely", "type": "Add", "x": 0, "y": 8},
        {"name": "o", "type": "Sine", "x": 8, "y": 0},
        {"name": "m", "type": "Add", "x": 16, "y": 0},
    ]
    result = apply_grid(
        FakeGrid(),
        {"target": DEVICE, "modules": mods, "connections": [{"from": "m.OUT", "to": "o.PITCH_IN"}]},
        dryRun=True,
    )
    assert messages(result, "lonely: has no connections")
    assert not messages(result, "n: ")
    assert messages(result, "o: has connected inputs but none of its outputs")


def test_partial_apply_on_wired_unnamed_module_has_no_unconnected_warning():
    host = FakeGrid()
    osc = host.add("Union", "", -5, -2)
    env = host.add("ADSR", "", 1, -1)
    out = host.add("Audio Out", "", 4, -1)
    host.conns[(env, "IN")] = (osc, "OUT")
    host.conns[(out, "IN")] = (env, "OUT")
    spec = {"target": DEVICE, "modules": [{"name": "_Union_-5_-2", "params": {"SAW": 0.5}}]}
    dry = apply_grid(host, spec, dryRun=True)
    assert not messages(dry, "has no connections")
    applied = apply_grid(host, spec)
    assert applied["outcome"] == "applied"
    assert not messages(applied, "has no connections")


def test_wired_unnamed_module_triggers_cable_dependent_warnings():
    host = FakeGrid()
    ph = host.add("Phasor", "", 0, 0)
    st = host.add("Steps", "", 8, 0)
    host.conns[(st, "PHASE_IN")] = (ph, "OUT")
    note_in = host.add("Note In", "", 0, 8)
    osc = host.add("Sine", "", 8, 8)
    host.conns[(osc, "GATE_IN")] = (note_in, "GATE_OUT")
    spec = {
        "target": DEVICE,
        "modules": [
            {"name": "_Steps_8_0", "params": {"DEVICE_PHASE": True}},
            {"name": "_Sine_8_8", "params": {"RETRIGGER": False}},
        ],
    }
    result = apply_grid(host, spec, dryRun=True)
    assert [w.split(":")[0] for w in messages(result, "DEVICE_PHASE")] == ["_Steps_8_0"]
    assert [w.split(":")[0] for w in messages(result, "RETRIGGER is off")] == ["_Sine_8_8"]
    assert not messages(result, "has no connections")


def test_unconnected_unnamed_module_still_warns():
    host = FakeGrid()
    host.add("Union", "", -5, -2)
    spec = {"target": DEVICE, "modules": [{"name": "_Union_-5_-2", "params": {"SAW": 0.5}}]}
    result = apply_grid(host, spec, dryRun=True)
    assert messages(result, "_Union_-5_-2: has no connections")


def one(module_type, params, extra=None, spec=None, **kw):
    mods = [{"name": "X", "type": module_type, "x": 0, "y": 0, "params": params}] + (extra or [])
    return apply_grid(FakeGrid(), {"target": DEVICE, "modules": mods, **(spec or {})}, **kw)


@pytest.mark.parametrize("dry", [True, False])
def test_raw_write_to_nonlinear_scale_warns_with_effective_display(dry):
    result = one("Amplify", {"VALUE": 0.5}, dryRun=dry)
    [w] = messages(result, "VALUE raw 0.5")
    assert "12.5 % (-18.1 dB)" in w
    assert '{"display": "-6 dB"}' in w
    assert not messages(one("Amplify", {"VALUE": {"display": "-6 dB"}}, dryRun=dry), "raw")
    assert not messages(one("Amplify", {"VALUE": 1.0}, dryRun=dry), "raw")  # the default
    assert not messages(one("Attenuate", {"VALUE": 0.5}, dryRun=dry), "raw")  # linear scale
    assert messages(one("Mixer", {"LEVEL_1": 0.5}, dryRun=dry), "LEVEL_1 raw 0.5")


@pytest.mark.parametrize(
    ("params", "warns"),
    [
        ({"TIME": {"display": "300 ms"}}, True),
        ({"TIME": 0.5}, True),
        ({"TIME": 0.5, "UNIT": {"label": "Seconds"}}, False),
        ({"UNIT": 1}, False),
    ],
)
@pytest.mark.parametrize("module", ["Mod Delay", "Long Delay"])
def test_time_is_ignored_while_unit_is_a_note_value(module, params, warns):
    result = one(module, params, dryRun=True)
    found = messages(result, "TIME is ignored")
    assert bool(found) == warns
    if warns:
        assert '"label":"Seconds"' in found[0]
        assert "16th" in found[0]
        assert not messages(result, "TIME raw")  # one warning, not two


def test_oscillator_with_gate_in_but_retrigger_off_warns():
    extra = [{"name": "g", "type": "Note In", "x": 0, "y": 8}]
    spec = {"connections": [{"from": "g.GATE_OUT", "to": "X.GATE_IN"}]}
    assert messages(one("Sine", {}, extra, spec, dryRun=True), "RETRIGGER is off")
    assert not messages(one("Sine", {"RETRIGGER": True}, extra, spec, dryRun=True), "RETRIGGER")
    assert not messages(one("Sine", {}, dryRun=True), "RETRIGGER")


def test_dry_run_would_fail_reports_transport_and_stays_read_only():
    host = FakeGrid()
    host.transport = {"playing": True}
    spec = {"target": DEVICE, "modules": [{"name": "a", "type": "Add", "x": 0, "y": 0}]}
    result = apply_grid(host, spec, dryRun=True)
    assert [f["reason"] for f in result["wouldFail"]] == ["unsafe_state"]
    assert host.writes() == []
    host.transport = {"playing": False}
    assert "wouldFail" not in apply_grid(host, spec, dryRun=True)


def test_dry_run_surfaces_a_failed_transport_read_instead_of_reporting_no_refusal():
    host = FakeGrid()
    host.fail["transport.get"] = bridge_error("not_ready", "transport unavailable")
    spec = {"target": DEVICE, "modules": [{"name": "a", "type": "Add", "x": 0, "y": 0}]}
    with pytest.raises(BridgeError) as err:
        apply_grid(host, spec, dryRun=True)
    assert err.value.error["reason"] == "not_ready"


def test_parameter_only_apply_is_allowed_while_playing_and_refused_while_recording():
    host = FakeGrid()
    apply_grid(host, SPEC)
    spec = copy.deepcopy(SPEC)
    spec["modules"][2]["params"]["ATTACK"] = 0.75
    host.transport = {"playing": True}
    assert "wouldFail" not in apply_grid(host, spec, dryRun=True)
    host.calls.clear()
    assert apply_grid(host, spec)["outcome"] == "applied"
    assert host.writes() == ["grid.parameters.set"]
    spec["modules"][2]["params"]["ATTACK"] = 0.25
    host.transport = {"playing": True, "arrangerAutomationWriteEnabled": True}
    refusal = apply_grid(host, spec, dryRun=True)["wouldFail"]
    assert [f["reason"] for f in refusal] == ["unsafe_state"]
    assert "arrangerAutomationWriteEnabled" in refusal[0]["message"]
    assert "playback" not in refusal[0]["message"]


def test_structural_apply_names_playing_as_the_blocker():
    host = FakeGrid()
    host.transport = {"playing": True, "arrangerRecordEnabled": True}
    spec = {"target": DEVICE, "modules": [{"name": "a", "type": "Add", "x": 0, "y": 0}]}
    message = apply_grid(host, spec, dryRun=True)["wouldFail"][0]["message"]
    assert "playing" in message
    assert "arrangerRecordEnabled" in message
    assert "stop playback" in message


def test_dry_run_warns_about_host_converted_display_and_would_fail_on_missing_target():
    spec = {
        "target": DEVICE,
        "modules": [{"name": "f", "type": "SVF", "x": 0, "y": 0, "params": {"CUTOFF": {"display": "800 Hz"}}}],
    }
    result = apply_grid(FakeGrid(), spec, dryRun=True)  # a recorded scale is converted here: nothing to refuse
    assert "wouldFail" not in result
    assert not messages(result, "may refuse")
    host_converted = {
        "target": DEVICE,
        "modules": [{"name": "e", "type": "ADSR", "x": 0, "y": 0, "params": {"SUSTAIN": {"display": "50 %"}}}],
    }
    result = apply_grid(FakeGrid(), host_converted, dryRun=True)
    assert "wouldFail" not in result
    assert messages(result, "may refuse it (unsupported_unit)")
    host = FakeGrid()
    host.fail["grid.get"] = bridge_error("target_not_found", "no device")
    result = apply_grid(host, spec, dryRun=True)
    assert result["dryRun"] is True
    assert result["wouldFail"][0]["reason"] == "target_not_found"
    assert host.writes() == []
    with pytest.raises(BridgeError):
        apply_grid(host, spec)


def error_text(host, spec):
    with pytest.raises(BridgeError) as exc:
        apply_grid(host, spec)
    return exc.value.error["message"]


def test_unknown_parameter_and_port_errors_list_valid_ids():
    low = {"target": DEVICE, "modules": [{"name": "f", "type": "Amplify", "x": 0, "y": 0, "params": {"GAIN": 0.5}}]}
    text = error_text(FakeGrid(), low)
    assert "unknown parameter 'GAIN'" in text
    assert "Valid: BIPOLAR, STEREOIZE, VALUE" in text
    mods = [{"name": "osc", "type": "Sine", "x": 0, "y": 0}, {"name": "t", "type": "Triggers", "x": 8, "y": 0}]
    text = error_text(
        FakeGrid(), {"target": DEVICE, "modules": mods, "connections": [{"from": "osc.out", "to": "t.PHASE_IN"}]}
    )
    assert "Did you mean: 'OUT'" in text
    assert "Valid: OUT" in text
    assert "Did you mean: 'IN'" in text
    assert "Valid: IN" in text


def test_overlap_error_names_the_blocker():
    host = FakeGrid()
    host.add("Add", "C: bar", 0, 0)
    host.add("Add", "", 10, 0)
    text = error_text(
        host,
        {
            "target": DEVICE,
            "modules": [{"name": "a", "type": "Sine", "x": 0, "y": 0}, {"name": "b", "type": "Sine", "x": 10, "y": 0}],
        },
    )
    assert "'C: bar' (Add@0,0)" in text
    assert "Add@10,0" in text


def test_real_apply_returns_a_diagnostics_marker(tmp_path, monkeypatch):

    log = tmp_path / "bitwig.log"
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S.000")
    log.write_text(f"[{now} float-main-app info] Starting application version 6.1.4 revision abc\n", encoding="utf-8")
    monkeypatch.setenv("BITWIG_LOG_PATH", str(log))
    result = apply_grid(FakeGrid(), {"target": DEVICE, "modules": [{"name": "a", "type": "Add", "x": 0, "y": 0}]})
    assert isinstance(result.get("diagnosticsMarker"), str)


def test_prune_all_converges_whole_device_across_prefixes():
    host = populated_namespace_host()  # H: spec modules, H: old, X: keep, one unnamed, two undeclared cables
    spec = {**SPEC}
    spec.pop("namespace")
    spec["modules"] = [
        *SPEC["modules"][:1],
        {**SPEC["modules"][1], "type": "Multiply"},
        *SPEC["modules"][2:],
    ]  # H: add retyped
    spec["modules"].append({"name": "K: new", "type": "Add", "x": 20, "y": 12})  # lands on X: keep's footprint
    plan = apply_grid(host, spec, pruneAll=True, dryRun=True)
    assert plan["plan"]["replaces"] == ["H: add"]
    assert host.writes() == []
    assert {"H: old", "X: keep"} <= set(plan["plan"]["deletes"])
    assert len(plan["plan"]["deletes"]) == 3
    assert any("pruneAll: deleting" in w for w in plan["warnings"])
    assert any("pruneAll: replacing" in w for w in plan["warnings"])
    result = apply_grid(host, spec, pruneAll=True)
    assert result["outcome"] == "applied"
    assert (result["applied"]["deleted"], result["applied"]["replaced"]) == (3, 1)
    assert sorted(m["customName"] for m in host.mods.values()) == sorted(m["name"] for m in spec["modules"])
    methods = [m for m, _ in host.calls]
    assert methods.index("grid.modules.delete") < methods.index("grid.modules.insert")
    host.calls.clear()
    assert apply_grid(host, spec, pruneAll=True)["outcome"] == "already_matched"
    assert host.writes() == []


@pytest.mark.parametrize("extra", [{"namespace": "H: "}, {"allowOutsideDisconnect": True}])
def test_prune_all_excludes_namespace(extra):
    with pytest.raises(ValueError, match="pruneAll"):
        apply_grid(FakeGrid(), {**SPEC, **extra, "pruneAll": True})


def test_tiny_raw_detune_warns_but_display_and_larger_raw_do_not():
    assert messages(one("Sawtooth", {"DETUNE": 0.25}, dryRun=True), "DETUNE raw 0.25")
    assert messages(one("Sine", {"DETUNE": -0.3}, dryRun=True), "no detune")
    assert not messages(one("Sine", {"DETUNE": 1.1}, dryRun=True), "DETUNE")
    assert not messages(one("Sine", {"DETUNE": 0}, dryRun=True), "DETUNE")
    assert not messages(one("Sine", {"DETUNE": {"display": "0.5 Hz"}}, dryRun=True), "DETUNE")
    assert raw_scales.convert("Sine", "DETUNE", "1.331 Hz", (-3, 3)) == pytest.approx(1.1)


def test_unnamed_module_declared_by_generated_name_keeps_identity_across_a_move():
    host = FakeGrid()
    iid = host.add("Add", "", 20, 16)
    spec = {"target": DEVICE, "modules": [{"name": "_Add_20_16", "type": "Add", "x": 24, "y": 16}]}
    first = apply_grid(host, spec, pruneAll=True)
    assert first["outcome"] == "applied"
    assert first["applied"]["renamed"] == 1
    assert first["applied"]["deleted"] == 0
    assert host.mods[iid]["customName"] == "_Add_20_16"
    assert (host.mods[iid]["x"], host.mods[iid]["y"]) == (24, 16)
    host.calls.clear()
    second = apply_grid(host, spec, pruneAll=True)
    assert second["outcome"] == "already_matched"
    assert host.writes() == []
    assert list(host.mods) == [iid]


def test_insert_result_missing_entries_is_unknown():
    host = FakeGrid()
    host.fail["grid.modules.insert"] = {"outcome": "applied", "modules": []}
    result = apply_grid(host, SPEC)
    assert (result["outcome"], result["reason"]) == ("unknown", "internal")
    assert result["failure"]["method"] == "insert"


def test_unexpected_exception_before_any_write_is_an_internal_error(monkeypatch):
    def boom(_args):
        raise RuntimeError("boom")

    monkeypatch.setattr(grid_apply, "expand_blocks", boom)
    with pytest.raises(BridgeError) as err:
        apply_grid(FakeGrid(), SPEC)
    assert err.value.error["reason"] == "internal"


def test_unusable_page_during_the_read_phase_is_an_error():
    host = FakeGrid()
    host.fail["grid.get"] = {"modules": "x"}
    with pytest.raises(BridgeError) as err:
        apply_grid(host, SPEC)
    assert err.value.error["reason"] == "internal"
    assert host.writes() == []


def test_module_lost_after_insertion_stops_as_stale(monkeypatch):
    host = FakeGrid()
    inner = host.call
    inserted = {"done": False}

    async def losing(method, params, timeout_ms=5000):
        result = await inner(method, params, timeout_ms)
        if method == "grid.modules.insert":
            inserted["done"] = True
        if method == "grid.get" and inserted["done"]:
            result = {**result, "modules": [m for m in result["modules"] if m["customName"] != "H: mul"]}
        return result

    monkeypatch.setattr(host, "call", losing)
    result = apply_grid(host, SPEC)
    assert (result["outcome"], result["reason"]) == ("not_applied", "target_not_found")


def test_partial_entry_sets_params_on_the_live_module_and_touches_nothing_else():
    host = FakeGrid()
    apply_grid(host, SPEC)
    before = {(m["customName"], m["x"], m["y"], m["typeName"]) for m in host.mods.values()}
    host.calls.clear()
    result = apply_grid(
        host, {"target": DEVICE, "modules": [{"name": "H: env", "params": {"ATTACK": {"display": "200 ms"}}}]}
    )
    assert result["outcome"] == "applied"
    assert result["applied"]["paramsWritten"] == 1
    assert {(m["customName"], m["x"], m["y"], m["typeName"]) for m in host.mods.values()} == before
    assert host.writes() == ["grid.parameters.set"]
    write = next(p for m, p in host.calls if m == "grid.parameters.set")["writes"][0]
    assert write["moduleId"] == host.named("H: env")["instanceId"]
    assert write["parameterId"] == "ATTACK"


def test_partial_entry_that_already_holds_is_already_matched_and_writes_nothing():
    host = FakeGrid()
    apply_grid(host, SPEC)
    host.calls.clear()
    result = apply_grid(host, {"target": DEVICE, "modules": [{"name": "H: env", "params": {"ATTACK": 0.5}}]})
    assert result["outcome"] == "already_matched"
    assert host.writes() == []


def test_partial_entry_names_a_module_the_device_has():
    host = FakeGrid()
    apply_grid(host, SPEC)
    host.calls.clear()
    with pytest.raises(BridgeError) as err:
        apply_grid(host, {"target": DEVICE, "modules": [{"name": "H: lpp", "params": {"CUTOFF": 84}}]})
    assert err.value.error["reason"] == "invalid_params"
    assert "partial entry 'H: lpp' is not in the device" in err.value.error["message"]
    assert "H: lp" in err.value.error["message"]
    assert host.writes() == []


def test_partial_entry_checks_params_against_the_live_type_before_writing():
    host = FakeGrid()
    apply_grid(host, SPEC)
    host.calls.clear()
    with pytest.raises(BridgeError) as err:
        apply_grid(host, {"target": DEVICE, "modules": [{"name": "H: lp", "params": {"NOPE": 1}}]})
    assert err.value.error["reason"] == "invalid_params"
    assert host.writes() == []


def test_partial_entries_mix_with_whole_ones_and_dry_run_plans_without_writing():
    host = FakeGrid()
    apply_grid(host, SPEC)
    host.calls.clear()
    modules = [
        {"name": "H: env", "params": {"ATTACK": {"display": "200 ms"}}},
        {"name": "H: extra", "type": "Add", "x": 20, "y": 0},
    ]
    result = apply_grid(host, {"target": DEVICE, "modules": modules}, dryRun=True)
    assert result["dryRun"] is True
    assert host.writes() == []


def test_apply_echoes_the_read_back_display_of_each_written_param():
    host = FakeGrid()
    apply_grid(host, SPEC)
    result = apply_grid(
        host, {"target": DEVICE, "modules": [{"name": "H: env", "params": {"ATTACK": {"display": "200 ms"}}}]}
    )
    assert list(result["params"]) == ["H: env.ATTACK"]
    assert result["params"]["H: env.ATTACK"] == host.named("H: env")["params"]["ATTACK"]["display"]


def test_partial_dry_run_reports_an_unreachable_device_like_whole_entries():
    host = FakeGrid()
    host.fail["grid.get"] = bridge_error("target_not_found", "no such device")
    spec = {"target": DEVICE, "modules": [{"name": "H: lp", "params": {"CUTOFF": 84}}], "dryRun": True}
    result = apply_grid(host, spec)
    assert result["dryRun"] is True
    assert result["wouldFail"][0]["reason"] == "target_not_found"
    with pytest.raises(BridgeError):
        apply_grid(host, {**spec, "dryRun": False})


# --- the documented Poly Grid bass recipe plans cleanly against a fresh Poly Grid -----------------------------------


def fresh_poly_grid():
    host = FakeGrid()
    osc, env, out = host.add("Union", "", -2, -1), host.add("ADSR", "", 1, -1), host.add("Audio Out", "", 4, -1)
    host.conns[(env, "IN")] = (osc, "OUT")
    host.conns[(out, "IN")] = (env, "OUT")
    return host


def test_bass_recipe_plans_applies_and_converges_on_a_fresh_poly_grid():
    spec = {"target": DEVICE, **BASS_SPEC}
    host = fresh_poly_grid()
    plan = apply_grid(host, spec, dryRun=True)
    assert "wouldFail" not in plan
    assert [w[:30] for w in plan["warnings"]] == ["pruneAll: deleting 3 module(s)"]  # the only one
    assert plan["planned"]["inserted"] == 4
    assert plan["planned"]["deleted"] == 3  # the default Union, ADSR and Audio Out go: the spec is the whole graph
    assert [p["parameterId"] for p in plan["plan"]["params"]] == ["TYPE", "KEYTRACK", "CUTOFF", "RESONANCE", "RELEASE"]
    result = apply_grid(host, spec)
    assert result["outcome"] == "applied"
    assert sorted(m["customName"] for m in host.mods.values()) == ["B: env", "B: lp", "B: osc", "B: out"]
    assert host.source("B: lp", "IN") == ("B: osc", "OUT")
    assert host.source("B: env", "IN") == ("B: lp", "OUT")
    assert host.source("B: out", "IN") == ("B: env", "OUT")
    assert host.param("B: lp", "KEYTRACK") == 0
    assert apply_grid(host, spec)["outcome"] == "already_matched"


def test_bass_recipe_tweak_is_a_partial_apply_that_may_run_while_playing():
    host = fresh_poly_grid()
    apply_grid(host, {"target": DEVICE, **BASS_SPEC})
    host.transport = {"playing": True}
    tweak = {"target": DEVICE, **BASS_TWEAK}
    assert "wouldFail" not in apply_grid(host, tweak, dryRun=True)
    assert apply_grid(host, tweak)["applied"]["paramsWritten"] == 2


def test_a_move_only_spec_is_structural_and_refused_dry_run_while_playing():
    host = fresh_poly_grid()
    apply_grid(host, {"target": DEVICE, **BASS_SPEC})
    host.transport = {"playing": True}
    moved = {**BASS_SPEC, "modules": [BASS_MODULES[0], {**BASS_MODULES[1], "y": 6}, *BASS_MODULES[2:]]}
    plan = apply_grid(host, {"target": DEVICE, **moved}, dryRun=True)
    assert plan["planned"]["moved"] == 1
    assert plan["planned"]["inserted"] == 0
    refused = plan["wouldFail"]
    assert [f["reason"] for f in refused] == ["unsafe_state"]
    assert "playing" in refused[0]["message"]


def test_the_recipes_topic_embeds_the_tested_spec_and_the_apply_example_is_it():
    assert json.dumps(BASS_MODULES, separators=(",", ":"), ensure_ascii=False) in TOPICS["recipes"]
    assert TOOLS["grid.apply"].examples[0] == {"target": EXAMPLE_DEVICE, **BASS_SPEC}
    assert "grid.apply" in TOPICS["recipes"]

"""devices.insert {params} and modulators.insert {params, map}: one call creates and configures, step by step."""

import asyncio
import copy
from typing import Any

import pytest

from bitwig_agent.configured_insert import Refused, param_steps
from bitwig_agent.core.invoke import Error, invoke
from bitwig_agent.errors import bridge_error, unknown_result
from bitwig_agent.protocol import TOOLS, export_bundle, validate_call
from bitwig_agent.protocol.base import leaf_rule_holds
from bitwig_agent.protocol.devices import DEVICE_REF, INSERT_CAUTION, TRACK_REF
from bitwig_agent.protocol.modulators import DEVICE_PARAMETER_REF, GRID_PARAMETER_REF
from bitwig_agent.protocol.modulators import DEVICE_REF as GRID_DEVICE

FILTER = {"kind": "file", "path": "/devices/Synthetic.bwdevice"}
NEW_DEVICE = {**DEVICE_REF, "index": 1, "name": "Filter+"}
LFO = {"kind": "modulator", "device": GRID_DEVICE, "id": "abcdef01-2345-6789-abcd-0123456789ab", "name": "LFO"}


def parameter(owner, pid, name):
    return {"ref": {"kind": "parameter", "owner": owner, "id": pid, "name": name}, "name": name, "value": {"value": 0}}


DEVICE_ROWS = [
    parameter(NEW_DEVICE, "CUTOFF", "Cutoff"),
    parameter(NEW_DEVICE, "RESONANCE", "Resonance"),
    parameter(NEW_DEVICE, "MIX_A", "Mix"),
    parameter(NEW_DEVICE, "MIX_B", "Mix"),
]
LFO_ROW: dict[str, Any] = {
    "ref": LFO,
    "name": "LFO",
    "parameters": [parameter(LFO, "RATE", "Rate"), {"name": "Unnamed", "value": {"value": 0}}],
    "outputs": [{"outputId": "out", "mappings": []}],
}
APPLIED_NATIVE = {"outcome": "applied", "verification": "native_readback"}


class Host:
    """Answers each method like the extension would, after checking the request is what the extension accepts."""

    def __init__(self, **overrides):
        self.calls = []
        self.answers = {
            "devices.insert": {**APPLIED_NATIVE, "ref": NEW_DEVICE, "inserted": {"index": 1}},
            "status": {"grid": {"hostVersion": "6.1.10"}},
            "parameters.list": {"parameters": DEVICE_ROWS},
            "parameters.set": APPLIED_NATIVE,
            "modulators.insert": {**APPLIED_NATIVE, "ref": LFO, "modulator": LFO_ROW},
            "modulators.map": APPLIED_NATIVE,
            **overrides,
        }

    async def call(self, method, params, timeout_ms=5000):
        validate_call(method, {**params, "timeoutMs": timeout_ms}, host=True)
        self.calls.append((method, copy.deepcopy(params)))
        answer = self.answers[method]
        if isinstance(answer, list):  # one answer per call
            answer = answer.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return {**answer, "ref": params["target"]} if method == "parameters.set" else answer


def call(host, method, args):
    envelope = asyncio.run(invoke(method, args, host))
    assert not isinstance(envelope, Error), envelope
    return envelope.result


def refusal(host, method, args):
    envelope = asyncio.run(invoke(method, args, host))
    assert isinstance(envelope, Error)
    return envelope.error


def steps(result):
    return [(e["step"], e["outcome"], e.get("reason")) for e in result["entries"]]


def test_devices_insert_sets_each_named_parameter_on_the_new_device():
    host = Host()
    args = {"to": TRACK_REF, "insert": FILTER, "params": {"Cutoff": {"display": "800 Hz"}, "Resonance": 0.3}}
    result = call(host, "devices.insert", args)
    assert leaf_rule_holds(result)
    assert result["outcome"] == "applied"
    assert result["verification"] == "native_readback"
    assert result["ref"] == NEW_DEVICE
    assert "next" not in result
    assert steps(result) == [
        ("insert", "applied", None),
        ("params.Cutoff", "applied", None),
        ("params.Resonance", "applied", None),
    ]
    assert host.calls == [
        ("status", {"detail": "full"}),
        ("devices.insert", {"to": TRACK_REF, "insert": FILTER}),
        ("parameters.list", {"target": NEW_DEVICE}),
        ("parameters.set", {"target": DEVICE_ROWS[0]["ref"], "value": {"display": "800 Hz"}}),
        ("parameters.set", {"target": DEVICE_ROWS[1]["ref"], "value": 0.3}),
    ]


def test_without_params_the_insert_is_the_plain_host_call():
    host = Host()
    assert call(host, "devices.insert", {"to": TRACK_REF, "insert": FILTER}) == host.answers["devices.insert"]
    assert [method for method, _ in host.calls] == ["devices.insert"]


def test_a_later_failure_keeps_the_ref_and_says_how_to_finish_without_reinserting():
    refused = bridge_error("unsupported_unit", "Cutoff shows a text display.")
    host = Host(**{"parameters.set": [refused]})
    args = {"to": TRACK_REF, "insert": FILTER, "params": {"Cutoff": {"display": "LP"}, "Resonance": 0.3}}
    result = call(host, "devices.insert", args)
    assert leaf_rule_holds(result)
    assert result["outcome"] == "not_applied"
    assert result["reason"] == "unsupported_unit"
    assert result["ref"] == NEW_DEVICE
    assert "verification" not in result
    assert "do not repeat devices.insert" in result["next"]
    assert "params.Cutoff, params.Resonance" in result["next"]
    assert "parameters.set" in result["next"]
    assert steps(result) == [
        ("insert", "applied", None),
        ("params.Cutoff", "not_applied", "unsupported_unit"),
        ("params.Resonance", "not_applied", "not_reached"),
    ]


def test_an_unknown_step_stops_the_run_and_points_at_its_read():
    host = Host(**{"parameters.set": [unknown_result("not_observed", "No callback.")]})
    result = call(
        host, "devices.insert", {"to": TRACK_REF, "insert": FILTER, "params": {"Cutoff": 0.2, "Resonance": 1}}
    )
    assert result["outcome"] == "unknown"
    assert result["ref"] == NEW_DEVICE
    assert (
        "params.Cutoff is unknown: inspect with parameters.list before any further write; never resend it"
        in (result["next"])
    )
    assert result["next"].endswith(
        "Not done: params.Resonance; finish with parameters.set on the new object (refs from parameters.list)."
    )


@pytest.mark.parametrize(
    ("name", "reason", "candidates"),
    [
        ("Cutof", "unknown_name", ["Cutoff"]),
        ("Mix", "ambiguous_name", [DEVICE_ROWS[2]["ref"], DEVICE_ROWS[3]["ref"]]),
    ],
)
def test_a_missing_or_shared_name_lists_candidates_and_writes_nothing(name, reason, candidates):
    host = Host()
    result = call(host, "devices.insert", {"to": TRACK_REF, "insert": FILTER, "params": {"Resonance": 0.3, name: 0.5}})
    assert result["outcome"] == "not_applied"
    assert result["reason"] == reason
    assert result["ref"] == NEW_DEVICE
    assert steps(result) == [
        ("insert", "applied", None),
        ("params.Resonance", "not_applied", "not_reached"),
        (f"params.{name}", "not_applied", reason),
    ]
    assert result["entries"][2]["candidates"] == candidates
    assert "parameters.set" not in [method for method, _ in host.calls]


def test_an_unreadable_new_device_refuses_every_step():
    host = Host(**{"parameters.list": bridge_error("not_observed", "No parameters yet.")})
    result = call(host, "devices.insert", {"to": TRACK_REF, "insert": FILTER, "params": {"Cutoff": 0.2}})
    assert steps(result) == [("insert", "applied", None), ("params.Cutoff", "not_applied", "not_observed")]
    assert result["ref"] == NEW_DEVICE


def test_an_unidentified_device_says_where_to_find_it():
    inserted = {"outcome": "applied", "verification": "api_readback", "inserted": None}
    result = call(
        Host(**{"devices.insert": inserted}),
        "devices.insert",
        {"to": TRACK_REF, "insert": FILTER, "params": {"Cutoff": 0.2}},
    )
    assert "ref" not in result
    assert result["reason"] == "not_reached"
    assert "find it with devices.list" in result["next"]


def test_an_unknown_insert_runs_nothing_else_and_keeps_its_own_next():
    unknown = unknown_result("not_observed", "No count change.", "devices.list")
    host = Host(**{"devices.insert": unknown})
    result = call(host, "devices.insert", {"to": TRACK_REF, "insert": FILTER, "params": {"Cutoff": 0.2}})
    assert result["outcome"] == "unknown"
    assert result["next"] == "devices.list"
    assert "ref" not in result
    assert [method for method, _ in host.calls] == ["status", "devices.insert"]


def test_an_insert_error_is_the_call_error():
    host = Host(**{"devices.insert": bridge_error("not_ready", "Project settling.")})
    args = {"to": TRACK_REF, "insert": FILTER, "params": {"Cutoff": 0.2}}
    assert refusal(host, "devices.insert", args)["reason"] == "not_ready"


def test_a_device_param_value_is_checked_before_anything_is_sent():
    host = Host()
    args = {"to": TRACK_REF, "insert": FILTER, "params": {"Cutoff": {"label": "LP"}}}
    assert "params.Cutoff" in refusal(host, "devices.insert", args)["message"]
    assert host.calls == []


def test_modulators_insert_sets_controls_then_maps_from_the_new_modulator():
    host = Host()
    args = {
        "to": GRID_DEVICE,
        "typeName": "LFO",
        "params": {"Rate": -0.60206},
        "map": [{"target": GRID_PARAMETER_REF, "amount": 0.3, "transfer": "cubic"}],
    }
    result = call(host, "modulators.insert", args)
    assert leaf_rule_holds(result)
    assert result["outcome"] == "applied"
    assert result["verification"] == "native_readback"
    assert result["ref"] == LFO
    assert steps(result) == [("insert", "applied", None), ("params.Rate", "applied", None), ("map[0]", "applied", None)]
    assert host.calls == [
        ("modulators.insert", {"to": GRID_DEVICE, "typeName": "LFO"}),
        ("parameters.set", {"target": LFO_ROW["parameters"][0]["ref"], "value": -0.60206}),
        ("modulators.map", {"source": LFO, "target": GRID_PARAMETER_REF, "amount": 0.3, "transfer": "cubic"}),
    ]


def test_a_param_is_keyed_by_its_ref_id_as_well_as_its_name_and_a_map_may_give_a_depth():
    host = Host()
    args = {
        "to": GRID_DEVICE,
        "typeName": "LFO",
        "params": {"RATE": {"display": "2.0 Hz"}},
        "map": [{"target": GRID_PARAMETER_REF, "depth": -0.25}],
    }
    result = call(host, "modulators.insert", args)
    assert steps(result) == [("insert", "applied", None), ("params.RATE", "applied", None), ("map[0]", "applied", None)]
    assert host.calls[1:] == [
        ("parameters.set", {"target": LFO_ROW["parameters"][0]["ref"], "value": {"display": "2.0 Hz"}}),
        ("modulators.map", {"source": LFO, "target": GRID_PARAMETER_REF, "depth": -0.25}),
    ]


def test_a_key_that_is_one_rows_name_and_another_rows_id_is_ambiguous():
    rows = [parameter(NEW_DEVICE, "GAIN", "Level"), parameter(NEW_DEVICE, "OUT", "GAIN")]
    (step,) = param_steps({"GAIN": 0.5}, rows)
    assert isinstance(step, Refused)
    assert step.refusal["reason"] == "ambiguous_name"
    assert step.refusal["candidates"] == [rows[0]["ref"], rows[1]["ref"]]


@pytest.mark.parametrize("depth", [{}, {"amount": 0.3, "depth": 0.3}, {"depth": 1.5}])
def test_a_mapping_gives_exactly_one_depth_within_range(depth):
    args = {"to": GRID_DEVICE, "typeName": "LFO", "map": [{"target": GRID_PARAMETER_REF, **depth}]}
    host = Host()
    refusal(host, "modulators.insert", args)
    assert host.calls == []


def test_a_failed_mapping_names_modulators_map_as_the_finish():
    host = Host(**{"modulators.map": bridge_error("unsupported_scope", "Bitwig refused the pair.")})
    args = {"to": GRID_DEVICE, "typeName": "LFO", "map": [{"target": GRID_PARAMETER_REF, "amount": 0.3}]}
    result = call(host, "modulators.insert", args)
    assert result["ref"] == LFO
    assert result["reason"] == "unsupported_scope"
    assert "do not repeat modulators.insert" in result["next"]
    assert "modulators.map" in result["next"]
    assert "refs from modulators.get" in result["next"]


def test_an_unnamed_control_is_not_a_candidate():
    result = call(Host(), "modulators.insert", {"to": GRID_DEVICE, "typeName": "LFO", "params": {"Unnamed": 1}})
    assert result["entries"][1]["reason"] == "unknown_name"
    assert result["entries"][1]["candidates"] == ["Rate"]


def test_a_mapping_target_on_another_device_is_refused_before_the_insert():
    grid_ref: dict[str, Any] = GRID_PARAMETER_REF
    other = {**grid_ref, "owner": {**grid_ref["owner"], "device": DEVICE_REF | {"index": 3}}}
    host = Host()
    args = {"to": GRID_DEVICE, "typeName": "LFO", "map": [{"target": other, "amount": 0.3}]}
    assert "map[0].target" in refusal(host, "modulators.insert", args)["message"]
    assert host.calls == []


def test_a_mapping_may_target_a_parameter_of_the_device_itself_or_another_device():
    for target in (DEVICE_PARAMETER_REF, {**DEVICE_PARAMETER_REF, "owner": DEVICE_REF | {"index": 3}}):
        host = Host()
        args = {"to": GRID_DEVICE, "typeName": "LFO", "map": [{"target": target, "amount": 0.3}]}
        assert call(host, "modulators.insert", args)["outcome"] == "applied"
        assert host.calls[-1] == ("modulators.map", {"source": LFO, "target": target, "amount": 0.3})
    volume = {"kind": "parameter", "owner": DEVICE_REF["track"], "id": "volume"}
    args["map"] = [{"target": volume, "amount": 0.3}]
    assert "map[0].target" in refusal(Host(), "modulators.insert", args)["message"]


def test_the_host_never_sees_the_composed_fields():
    for method in ("devices.insert", "modulators.insert"):
        spec = TOOLS[method]
        assert spec.host_model is spec.wire
        assert spec.model is not spec.wire
        assert not {"params", "map"} & spec.wire.model_fields.keys()
        bundled = export_bundle()["methods"][method]["description"]
        assert "params" not in bundled
        assert "params" in spec.description
        assert spec.description.startswith(bundled.split(" Needs a stopped")[0].removesuffix(INSERT_CAUTION))
        assert len(spec.host_examples) == len(spec.examples) - 1
        with pytest.raises(ValueError, match="params"):
            validate_call(method, {**spec.examples[-1]}, host=True)


def test_a_host_ref_the_client_refuses_is_a_not_applied_step_not_an_error():
    rows = [{"ref": {"kind": "parameter", "owner": NEW_DEVICE, "id": "", "name": "Drive"}, "name": "Drive"}]
    host = Host(**{"parameters.list": {"parameters": rows}})
    result = call(host, "devices.insert", {"to": TRACK_REF, "insert": FILTER, "params": {"Drive": 0.5}})
    assert steps(result) == [("insert", "applied", None), ("params.Drive", "not_applied", "invalid_params")]
    assert result["ref"] == NEW_DEVICE


def test_next_names_the_finishing_calls_in_run_order():
    host = Host(**{"parameters.set": bridge_error("not_observed", "No callback.")})
    args = {
        "to": GRID_DEVICE,
        "typeName": "LFO",
        "params": {"Rate": 0},
        "map": [{"target": GRID_PARAMETER_REF, "amount": 0.3}],
    }
    result = call(host, "modulators.insert", args)
    assert "Not done: params.Rate, map[0]; finish with parameters.set and modulators.map" in result["next"]


DRUMS = {**DEVICE_REF, "name": "Drum Machine"}
PAD_CHAIN = {"kind": "chain", "device": DRUMS, "id": "abcdef01-2345-6789-abcd-0123456789ab", "name": "Snare"}
SAMPLER = {"kind": "device", "chain": PAD_CHAIN, "index": 0, "name": "Sampler"}
SNARE = {"kind": "file", "path": "/samples/Snare.wav"}


def chain_host(created, filled=None):
    return Host(
        **{
            "chains.insert": {**APPLIED_NATIVE, "ref": PAD_CHAIN, "pad": 38} if created is None else created,
            "devices.insert": filled or {**APPLIED_NATIVE, "ref": SAMPLER},
        }
    )


def test_chains_insert_fills_the_new_pad_chain_with_the_sample():
    host = chain_host(None)
    result = call(host, "chains.insert", {"to": DRUMS, "pad": 38, "insert": SNARE})
    assert host.calls == [
        ("chains.insert", {"to": DRUMS, "pad": 38}),
        ("devices.insert", {"to": PAD_CHAIN, "insert": SNARE}),
    ]
    assert steps(result) == [("chain", "applied", None), ("fill", "applied", None)]
    assert result["ref"] == PAD_CHAIN
    assert result["entries"][1]["ref"] == SAMPLER
    assert result["verification"] == "native_readback"
    assert leaf_rule_holds(result)


def test_the_filled_chain_ref_has_the_name_bitwig_gave_it_after_the_file():
    renamed = {**PAD_CHAIN, "name": "Snare sample"}
    host = chain_host(
        {**APPLIED_NATIVE, "ref": {**PAD_CHAIN, "name": "C1"}, "pad": 38},
        {**APPLIED_NATIVE, "ref": {**SAMPLER, "chain": renamed}},
    )
    result = call(host, "chains.insert", {"to": DRUMS, "pad": 38, "insert": SNARE})
    assert result["ref"] == renamed
    assert result["entries"][0]["ref"] == renamed  # the chain entry agrees with the top level


def test_a_pad_that_already_has_a_chain_is_not_filled():
    host = chain_host({"outcome": "already_matched", "ref": PAD_CHAIN, "pad": 38})
    result = call(host, "chains.insert", {"to": DRUMS, "pad": 38, "insert": SNARE})
    assert [method for method, _ in host.calls] == ["chains.insert"]
    assert steps(result) == [("chain", "already_matched", None), ("fill", "not_applied", "target_exists")]
    assert result["reason"] == "target_exists"
    assert "devices.insert on its ref" in result["next"]


def test_a_failed_fill_keeps_the_chain_and_finishes_with_devices_insert():
    refused = bridge_error("invalid_target", "The host knows no file for this file.")
    host = chain_host(None, refused)
    result = call(host, "chains.insert", {"to": DRUMS, "pad": 38, "insert": SNARE})
    assert steps(result) == [("chain", "applied", None), ("fill", "not_applied", "invalid_target")]
    assert result["ref"] == PAD_CHAIN
    assert "do not repeat chains.insert" in result["next"]
    assert "finish with devices.insert" in result["next"]


def test_an_unknown_fill_says_to_inspect_the_pad_never_to_resend_devices_insert():
    host = chain_host(None, unknown_result("not_observed", "No new device was observed."))
    result = call(host, "chains.insert", {"to": DRUMS, "pad": 38, "insert": SNARE})
    assert steps(result) == [("chain", "applied", None), ("fill", "unknown", "not_observed")]
    assert result["ref"] == PAD_CHAIN
    assert result["next"] == (
        "chains.insert applied and its ref is in this result; do not repeat chains.insert. fill is unknown: inspect "
        "with devices.list before any further write; never resend it."
    )


def test_without_insert_chains_insert_is_the_plain_host_call():
    host = chain_host(None)
    result = call(host, "chains.insert", {"to": DRUMS, "pad": 38})
    assert result == {**APPLIED_NATIVE, "ref": PAD_CHAIN, "pad": 38}


MEASURED = {"Synthetic.bwdevice": {"names": ["Cutoff", "Resonance"], "ids": ["CUTOFF", "RESONANCE"]}}


def insert_args(params):
    return {"to": TRACK_REF, "insert": FILTER, "params": params}


def test_a_name_a_measured_device_does_not_have_refuses_before_anything_is_inserted(monkeypatch):
    monkeypatch.setattr("bitwig_agent.configured_insert.device_parameters", lambda version: MEASURED)
    host = Host()
    error = refusal(host, "devices.insert", insert_args({"Cutof": 0.5, "Resonance": 0.2}))
    assert error["reason"] == "unknown_name"
    assert "nothing was inserted" in error["message"]
    assert "'Cutof'" in error["message"]
    assert "Cutoff" in error["message"]
    assert "parameters: true" in error["next"]
    assert [method for method, _ in host.calls] == ["status"]


def test_a_measured_device_without_parameters_says_so(monkeypatch):
    monkeypatch.setattr(
        "bitwig_agent.configured_insert.device_parameters",
        lambda version: {"Synthetic.bwdevice": {"names": [], "ids": []}},
    )
    error = refusal(Host(), "devices.insert", insert_args({"Cutoff": 0.5}))
    assert error["message"].endswith("It has no parameters.")


def test_measured_names_and_ids_go_on_to_the_insert(monkeypatch):
    monkeypatch.setattr("bitwig_agent.configured_insert.device_parameters", lambda version: MEASURED)
    host = Host()
    result = call(host, "devices.insert", insert_args({"Cutoff": 0.5, "RESONANCE": 0.2}))
    assert result["outcome"] == "applied"
    assert [method for method, _ in host.calls][:2] == ["status", "devices.insert"]


def test_a_device_without_measured_names_is_inserted_and_the_names_are_resolved_after(monkeypatch):
    monkeypatch.setattr("bitwig_agent.configured_insert.device_parameters", lambda version: {})
    result = call(Host(), "devices.insert", insert_args({"Cutof": 0.5}))
    assert result["outcome"] == "not_applied"
    assert result["ref"] == NEW_DEVICE
    assert result["entries"][0]["outcome"] == "applied"
    assert result["entries"][1]["reason"] == "unknown_name"
    assert "do not repeat devices.insert" in result["next"]


def test_an_insert_without_params_or_of_a_plug_in_asks_for_no_names():
    host = Host()
    call(host, "devices.insert", {"to": TRACK_REF, "insert": FILTER})
    assert [method for method, _ in host.calls] == ["devices.insert"]

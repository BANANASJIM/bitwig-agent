from typing import Any

import pytest
from pydantic import ValidationError

from bitwig_agent.protocol import TOOLS, validate_call
from bitwig_agent.protocol.base import TRACK

UUID = "abcdef01-2345-6789-abcd-0123456789ab"
TRACK_REF = {"kind": "track", "id": TRACK, "name": "Lead"}
DEVICE = {"kind": "device", "track": TRACK_REF, "index": 0, "name": "Poly Grid"}
MODULATOR = {"kind": "modulator", "device": DEVICE, "id": UUID, "name": "LFO"}


@pytest.mark.parametrize(
    "changes",
    [
        {"track": {**TRACK_REF, "id": "1-1-1-1-1"}},
        {"track": {**TRACK_REF, "id": TRACK.replace("-", "")}},
        {"track": {**TRACK_REF, "name": None}},
        {"index": 16},
        {"index": True},
        {"name": None},
        {"selected": True},
    ],
)
def test_the_parent_device_ref_is_strict(changes):
    with pytest.raises(ValidationError):
        validate_call("modulators.list", {"target": {**DEVICE, **changes}})


@pytest.mark.parametrize(
    "changes",
    [
        {"id": "1-1-1-1-1"},
        {"id": TRACK.replace("-", "")},
        {"id": None},
        {"name": None},
        {"index": 0},
        {"selected": True},
    ],
)
def test_the_modulator_ref_is_strict(changes):
    with pytest.raises(ValidationError):
        validate_call("modulators.get", {"target": {**MODULATOR, **changes}})


@pytest.mark.parametrize("parent", [MODULATOR, TRACK_REF, {"trackId": TRACK, "deviceIndex": 0}])
def test_list_takes_only_a_device_ref(parent):
    with pytest.raises(ValidationError):
        validate_call("modulators.list", {"target": parent})


@pytest.mark.parametrize(
    ("field", "values"),
    [
        ("offset", [None, True, 1.0, "1", -1, 100001]),
        ("limit", [None, False, 1.0, "1", 0, 129]),
    ],
)
def test_modulator_pagination_requires_bounded_integer_tokens(field, values):
    for value in values:
        with pytest.raises(ValidationError):
            validate_call("modulators.list", {"target": DEVICE, field: value})


def test_list_defaults_are_local():
    model: Any = TOOLS["modulators.list"].model.model_validate({"target": DEVICE})
    assert (model.offset, model.limit) == (0, 64)
    assert validate_call("modulators.list", {"target": DEVICE}) == ({"target": DEVICE}, 5000)
    for offset, limit in [(0, 1), (100000, 128)]:
        args = {"target": DEVICE, "offset": offset, "limit": limit}
        assert validate_call("modulators.list", args)[0] == args


@pytest.mark.parametrize(
    "method", ["modulators.get", "modulators.delete", "modulators.insert", "modulators.map", "modulators.unmap"]
)
def test_methods_reject_the_old_address_and_missing_arguments(method):
    example = TOOLS[method].examples[0]
    for field in set(example) - {"expect", "outputId", "transfer", "enabled", "offset", "limit"}:
        with pytest.raises(ValidationError):
            validate_call(method, {key: value for key, value in example.items() if key != field})
    for old in ({"modulatorId": UUID}, {"expectedCount": 0}, {"expectedAmount": 0.5}, {"unknown": 1}):
        with pytest.raises(ValidationError):
            validate_call(method, {**example, **old})


@pytest.mark.parametrize(
    "name",
    ["modulators.capabilities", "modulators.catalog", "modulators.parameters.get", "modulators.parameters.set"],
)
def test_the_old_modulator_methods_are_gone(name):
    assert name not in TOOLS
    with pytest.raises(ValueError, match="Unknown method"):
        validate_call(name, {})


def test_a_modulator_control_is_written_with_parameters_set():
    target = {"kind": "parameter", "owner": MODULATOR, "id": "RATE"}
    for value in (0.25, 2, True, {"display": "2 Hz"}, {"label": "Bipolar"}):
        params, _ = validate_call("parameters.set", {"target": target, "value": value, "expect": {"value": 0.5}})
        assert params["value"] == value


STEPS_TARGET = {"kind": "parameter", "owner": MODULATOR, "id": "DATA"}


def test_a_steps_modulator_is_written_with_modulators_steps_set():
    params, _ = validate_call(
        "modulators.steps.set", {"target": STEPS_TARGET, "values": [0.5, -1, 0], "expect": {"values": [0, 0.25]}}
    )
    assert params["values"] == [0.5, -1, 0]
    validate_call("modulators.steps.set", {"target": STEPS_TARGET, "values": [0.5] * 256})


@pytest.mark.parametrize(
    "call",
    [
        {"values": []},
        {"values": [0.5] * 257},
        {"values": [1.0001]},
        {"values": [0.5, -2]},
        {"values": [True]},
        {"values": 0.5},
        {"values": [0.5], "expect": {"values": []}},
        {"values": [0.5], "expect": {"value": [0.5]}},
    ],
)
def test_a_step_list_is_bounded(call):
    with pytest.raises(ValidationError):
        validate_call("modulators.steps.set", {"target": STEPS_TARGET, **call})


def test_steps_set_takes_a_modulator_parameter_ref_only():
    device_target = {"kind": "parameter", "owner": DEVICE, "id": "CONTENTS/GAIN"}
    with pytest.raises(ValidationError):
        validate_call("modulators.steps.set", {"target": device_target, "values": [0.5]})


def test_parameters_set_stays_scalar():
    with pytest.raises(ValidationError):
        validate_call("parameters.set", {"target": STEPS_TARGET, "value": [0.5]})

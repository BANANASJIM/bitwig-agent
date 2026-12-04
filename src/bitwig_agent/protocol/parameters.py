from __future__ import annotations

from typing import Annotated, Self

from pydantic import Field, model_validator

from bitwig_agent.protocol.base import Nonempty, StatusArgs, ToolSpec, omitted
from bitwig_agent.protocol.grid import STEP_ENTRIES, STEP_MAX, STEP_MIN
from bitwig_agent.protocol.refs import DeviceRef, SetParameterRef
from bitwig_agent.protocol.values import Display, Expect, Label

RawValue = bool | int | float
ParameterValue = RawValue | Display | Label
"""A host parameter takes a normalized 0..1 number or {display}; a modulator control takes its raw value or {label}."""
StepValues = Annotated[
    list[Annotated[float, Field(ge=STEP_MIN, le=STEP_MAX)]], Field(min_length=1, max_length=STEP_ENTRIES)
]
"""A Steps modulator's step values from step 0, in the range grid.steps takes (a finite sanity bound, not a range)."""
SetValue = ParameterValue | StepValues
MAX_INITIAL_PARAMS = 128


def check_host_value(value: SetValue) -> None:
    """A parameter not owned by a modulator takes a normalized number or {display}."""
    if isinstance(value, list):
        raise ValueError("a list of step values is only for a modulator's Steps control")
    if isinstance(value, Label):
        raise ValueError(
            "{label} is only for a modulator control's options; write a device option parameter's label as {display}"
        )
    if isinstance(value, bool) or (isinstance(value, int | float) and not 0 <= value <= 1):
        raise ValueError("value must be a number from 0 to 1 or {display}")


InitialParams = Annotated[dict[Nonempty, ParameterValue], Field(min_length=1, max_length=MAX_INITIAL_PARAMS)]
"""Values to set right after creating their owner, keyed by parameter name or ref id: the owner has no refs to copy yet."""


class ParametersListArgs(StatusArgs):
    target: DeviceRef


class ParameterExpect(Expect):
    value: RawValue | StepValues


class ParametersSetArgs(StatusArgs):
    target: SetParameterRef
    value: SetValue
    expect: ParameterExpect = omitted(description="Compares the current value first; a different one writes nothing.")

    @model_validator(mode="after")
    def validate_value(self) -> Self:
        steps = isinstance(self.value, list)
        if self.expect is not None and isinstance(self.expect.value, list) != steps:
            raise ValueError("expect.value is a list exactly when value is a list of step values")
        if self.target.owner.kind == "modulator":
            return self
        check_host_value(self.value)
        if self.expect is not None and isinstance(self.expect.value, bool):
            raise ValueError("expect.value must be a number from 0 to 1")
        return self


PARAMETER_REF = {
    "kind": "parameter",
    "owner": {
        "kind": "device",
        "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"},
        "index": 0,
        "name": "EQ+",
    },
    "id": "CONTENTS/GAIN",
    "name": "Gain",
}

MODULATOR_PARAMETER_REF = {
    "kind": "parameter",
    "owner": {
        "kind": "modulator",
        "device": PARAMETER_REF["owner"],
        "id": "abcdef01-2345-6789-abcd-0123456789ab",
        "name": "LFO",
    },
    "id": "POLARITY",
}

STEPS_PARAMETER_REF = {**MODULATOR_PARAMETER_REF, "id": "DATA"}

PARAMETERS_LIST_DESCRIPTION = "List the direct parameters of one device (a root device or a device inside a chain) without changing selection: each row has the parameter ref, its name and value {value, display?} (value is normalized 0..1, display is the host's own text when it is observed). target is a device ref from devices.list. A plug-in's values are read natively, so listing a plug-in needs a name table for the host (Linux Bitwig versions in status supportedBitwig; elsewhere native_unavailable)."
PARAMETERS_SET_DESCRIPTION = 'Set one parameter: target is a parameter ref from parameters.list, devices.remote.get or modulators.list/get; value is the bare value the read returned (an on/off parameter reads and takes 0 or 1, not true/false), or for a device parameter {display: "800 Hz"} (a number in the unit the parameter shows, a plain number where it shows one such as "-4.00", a numbered step such as "2 oct", or a ratio "1:6"/"6:1", both meaning 6; found by bisection on its own text and only while the transport is stopped; an option parameter of a built-in device takes the label it shows, such as "Low-cut 4ᴾ" (also ignoring case, spacing and compatibility forms: "low-cut 4P"), written once, also while playing; other text is unsupported_unit, write its value), or for a modulator control {display} (float) or {label} (enum), or for the step values of a Steps modulator a list of numbers (modulators.list reads them as value.values of the control, a ref whose id is the step array, e.g. DATA; 1..256 numbers within -128..128, as grid.steps takes them: written from step 0, a shorter list leaves the rest, a longer one than the array is out_of_bounds). expect {value} compares the current value first (stale if it differs). A device parameter, a plug-in\'s too, is written and read back natively where the host has a name table (Linux Bitwig versions in status supportedBitwig); elsewhere a root built-in device\'s parameter is written through the API (api_readback) and a plug-in\'s or chain device\'s is native_unavailable; the result\'s observed {value, display} is what the parameter holds and shows after the write. A step list is written whole with exact readback of the array (previousValues in the result), and expect {value} is then a list compared with the live steps from step 0 over its own length. A Remote Control is written on its own page without touching the GUI page. Grid parameters take grid.apply and track volume/pan tracks.set. Result outcome applied or already_matched with the parameter ref; never retry an unknown outcome.'


SPECS: dict[str, ToolSpec] = {
    "parameters.list": ToolSpec(
        ParametersListArgs,
        PARAMETERS_LIST_DESCRIPTION,
        True,
        examples=({"target": PARAMETER_REF["owner"]},),
        records="parameters",
    ),
    "parameters.set": ToolSpec(
        ParametersSetArgs,
        PARAMETERS_SET_DESCRIPTION,
        False,
        examples=(
            {"target": PARAMETER_REF, "value": 0.5},
            {"target": PARAMETER_REF, "value": {"display": "800 Hz"}},
            {"target": MODULATOR_PARAMETER_REF, "value": {"label": "Bipolar"}, "expect": {"value": 0}},
            {"target": STEPS_PARAMETER_REF, "value": [0.5, -0.5, 0.25, 0], "expect": {"value": [0, 0, 0, 0]}},
        ),
        summary='Set one parameter by ref (parameters.list, devices.remote.get, modulators.list): the bare value read (normalized 0..1), {display: "800 Hz"} ("-4.00" too), {label} for a modulator enum or a number list for Steps; expect {value} guards it. Result shows value and display. Display writes need stopped transport.',
    ),
}

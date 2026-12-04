from __future__ import annotations

from typing import Annotated, Self

from pydantic import Field, model_validator

from bitwig_agent.protocol.base import Nonempty, StatusArgs, ToolSpec, omitted
from bitwig_agent.protocol.refs import DeviceRef, SetParameterRef
from bitwig_agent.protocol.values import Display, Expect, Label

RawValue = bool | int | float
ParameterValue = RawValue | Display | Label
"""A host parameter takes a normalized 0..1 number or {display}; a modulator control takes its raw value or {label}."""
MAX_INITIAL_PARAMS = 128


def check_host_value(value: ParameterValue) -> None:
    """A parameter not owned by a modulator takes a normalized number, true/false (on/off parameters) or {display}."""
    if isinstance(value, Label):
        raise ValueError(
            "{label} is only for a modulator control's options; write a device option parameter's label as {display}"
        )
    if not isinstance(value, bool) and isinstance(value, int | float) and not 0 <= value <= 1:
        raise ValueError("value must be a number from 0 to 1, true/false for an on/off parameter, or {display}")


InitialParams = Annotated[dict[Nonempty, ParameterValue], Field(min_length=1, max_length=MAX_INITIAL_PARAMS)]
"""Values to set right after creating their owner, keyed by parameter name or ref id: the owner has no refs to copy yet."""


class ParametersListArgs(StatusArgs):
    target: DeviceRef


class ParameterExpect(Expect):
    value: RawValue


class ParametersSetArgs(StatusArgs):
    target: SetParameterRef
    value: ParameterValue
    expect: ParameterExpect = omitted(description="Compares the current value first; a different one writes nothing.")

    @model_validator(mode="after")
    def validate_value(self) -> Self:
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

PARAMETERS_LIST_DESCRIPTION = "List the direct parameters of one device (a root device or a device inside a chain) without changing selection: each row has the parameter ref, its name and value {value, display?} (value is normalized 0..1, display is the host's own text when it is observed) and, for an option parameter, options: its labels in the host's order, the texts {display} takes (read natively: without native access a built-in device's rows have none and optionsNote says so; a plug-in's parameter has them only where the host lists them). target is a device ref from devices.list. A plug-in's values are read natively, so listing a plug-in needs a name table for the host (Linux Bitwig versions in status supportedBitwig; elsewhere native_unavailable)."
PARAMETERS_SET_DESCRIPTION = 'Set one parameter: target is a parameter ref from parameters.list, devices.remote.get or modulators.list/get; value is the bare value the read returned (an on/off parameter reads 0 or 1 and takes 0, 1, true or false: true/false is written natively only, and any other parameter refuses it), or for a device parameter {display: "800 Hz"} (a number in the unit the parameter shows, a plain number where it shows one such as "-4.00", a numbered step such as "2 oct", or a ratio "1:6"/"6:1", both meaning 6; found by bisection on its own text and only while the transport is stopped; an option parameter of a built-in device takes the label it shows, such as "Low-cut 4ᴾ" (also ignoring case, spacing and compatibility forms: "low-cut 4P"), written once, also while playing; other text is unsupported_unit, write its value), or for a modulator control {display} (float) or {label} (enum). expect {value} compares the current value first (stale if it differs). A device parameter, a plug-in\'s too, is written and read back natively where the host has a name table (Linux Bitwig versions in status supportedBitwig); elsewhere a root built-in device\'s parameter is written through the API (api_readback) and a plug-in\'s or chain device\'s is native_unavailable; the result\'s observed {value, display} is what the parameter holds and shows after the write. A Remote Control is written on its own page without touching the GUI page. Grid parameters take grid.apply and track volume/pan tracks.set. Result outcome applied or already_matched with the parameter ref; never retry an unknown outcome.'


SPECS: dict[str, ToolSpec] = {
    "parameters.list": ToolSpec(
        ParametersListArgs,
        PARAMETERS_LIST_DESCRIPTION,
        True,
        examples=({"target": PARAMETER_REF["owner"]},),
        records="parameters",
        summary="List one device's direct parameters without changing selection: each row has the parameter ref, name, value {value, display?} and, for an option parameter, options (its labels, the texts {display} takes). target is a device ref from devices.list.",
    ),
    "parameters.set": ToolSpec(
        ParametersSetArgs,
        PARAMETERS_SET_DESCRIPTION,
        False,
        examples=(
            {"target": PARAMETER_REF, "value": 0.5},
            {"target": PARAMETER_REF, "value": {"display": "800 Hz"}},
            {"target": MODULATOR_PARAMETER_REF, "value": {"label": "Bipolar"}, "expect": {"value": 0}},
        ),
        summary='Set one parameter by ref (parameters.list, devices.remote.get, modulators.list): the bare value read (normalized 0..1), {display: "800 Hz"} ("-4.00", "2 oct" too) or {label} for a modulator enum; expect {value} guards it. The result shows value and display after the write. Display writes need stopped transport.',
    ),
}

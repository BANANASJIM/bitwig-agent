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

PARAMETERS_LIST_DESCRIPTION = "List the direct parameters of one device (a root device or a device inside a chain) without changing selection: each row has the parameter ref, its name and value {value, display?} (value is normalized 0..1, display is the host's own text when it is observed) and, for an option parameter, options: its labels in the host's order, the texts {display} takes (read natively: without native access a built-in device's rows have none and optionsNote says so; a plug-in's parameter has them only where the host lists them). target is a device ref from devices.list. Returns target and scope host_exposed_direct_parameters; value.value is null when unobserved and value.display is present only when the host reported one while the list was built. No list is needed before a write: a parameter ref is located by its id in the observed id set and its owning device compared by position and name. Reading plug-in values needs a name table for the exact Bitwig build and platform. Without it the result is native_unavailable."
PARAMETERS_SET_DESCRIPTION = "Set one parameter: target is a parameter ref from parameters.list, devices.remote.get or modulators.list/get; value is the bare value the read returned (an on/off parameter reads 0 or 1 and takes 0, 1, true or false: true/false is written natively only, and any other parameter refuses it), or for a device parameter {display: \"800 Hz\"} (a number in the unit the parameter shows, a plain number where it shows one such as \"-4.00\", a numbered step such as \"2 oct\", or a ratio \"1:6\"/\"6:1\", both meaning 6; found by bisection on its own text and only while the transport is stopped; an option parameter of a built-in device takes the label it shows, such as \"Low-cut 4ᴾ\" (also ignoring case, spacing and compatibility forms: \"low-cut 4P\"), written once, also while playing; other text is unsupported_unit, write its value), or for a modulator control {display} (float: a unit in the host's display table such as hertz/percent/decibel, or a unitless `none` control as the bare number shown such as \"2.00\" on LFO Rate, or `seconds` with `s`/`ms`, converted by its native numericDomain LINEAR, LOG, LOG10, RECIPROCAL or CUBE_ROOT after confirming the current raw/display pair; unsupported_unit otherwise) or {label} (enum). expect {value} compares the current value first (stale if it differs). Device and plug-in parameters are written and read back natively when a name table matches the exact Bitwig build and platform. Otherwise a root built-in device's parameter is written through the API (api_readback) and a plug-in's or chain device's is native_unavailable; the result's observed {value, display} is what the parameter holds and shows after the write. A Remote Control is written on its own page without touching the GUI page. Grid parameters take grid.apply and track volume/pan tracks.set. Normalized values use resolution 16384 (rounded to 16383 intervals). Outcome already_matched when the value was already within one host step (nothing dispatched); applied when the native value read back in the same pass matches (a Remote Control or a root device without native access: when a later value from the same proxy matches); else unknown with readback_mismatch or not_observed; a stale cache or another device's callback is never evidence. A device, id set or Remote Controls state that changes after dispatch is unknown/target_changed. Observation is bounded to about 750 ms. Result {outcome, ref, fields.value {requested, observed?, outcome, reason?}} plus displayWrite for a numeric display write (probes, observedDisplay, normalized, and restored when a restore was attempted); an option label is written once and carries no displayWrite. A display that only an end of the scale shows (Stereo Width '0 %', which bisection only approaches) is written at that end: after bisection converges without the target, 0 and 1 are tried. A display is matched to the precision the parameter shows it in: when the matched display shows another number than the one asked for ('100.45 %' matched by '100 %'), the result is still applied or already_matched but carries approximate true and displayPrecision (the display's own step in the unit asked for, 1 for '100 %'), also in displayWrite; an exact match carries neither. When the asked display is also what an end of the scale shows ('200 %' from 0.998 to 1), that end is written exactly. A display the parameter cannot show at all is not_applied with the top-level failure display_not_reachable (also displayWrite.failure) and the original value put back (unknown instead when the put-back is not confirmed: read the parameter before writing again); unsupported_unit is invalid_params before anything is written: for a number it cannot read, the message carries the current value and display, for an option label that matches no option or several, it lists the options; a display write to a Remote Control is invalid_params. A bare value written to a stepped built-in parameter (an option or integer parameter, where the host lists its steps) is moved to the nearest step first and that is written: applied, with fields.value {requested, snapped, observed} (snapped only when it differs from requested), so 0.27 on Unison is written as 0.2667. Where the host does not list the steps the value is written as given and a step that differs from it by more than one host step is unknown/readback_mismatch (observed shows the step). A stepped plug-in parameter keeps the in-between value written while the plug-in shows the step it maps to. A plug-in's display text follows a write only later (the API pushes no new text for a native write): display is the text reported when the parameter is observed afresh after the write (bounded to about 300 ms), absent when none came, and observed.displayStale true means it may still be the text before the write; in a display solve such a probe narrows the search but is never the match. A Remote Control whose cached value is not fresh is read from the native model first: when the mapped parameter already holds the value the result is already_matched/native_readback and nothing is sent. Through the API path (api_readback) a stepped parameter's step is not followed, so its display write may end not_applied with probe_not_observed. Never retry an unknown outcome."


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
        ),
    ),
}

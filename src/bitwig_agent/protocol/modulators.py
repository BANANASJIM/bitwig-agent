from __future__ import annotations

from typing import Annotated, Literal, Self

from pydantic import Field, model_validator

from bitwig_agent.protocol.base import STOPPED, StatusArgs, StrictModel, ToolSpec, Uuid, omitted
from bitwig_agent.protocol.grid import STEP_ENTRIES, STEP_MAX, STEP_MIN
from bitwig_agent.protocol.limits import MODULATOR_STEP_LIMIT
from bitwig_agent.protocol.parameters import InitialParams
from bitwig_agent.protocol.refs import (
    DeviceParameterRef,
    MappingParameterRef,
    ModulatorInsertTargetRef,
    ModulatorParameterRef,
    ModulatorRef,
    OwnerDeviceRef,
    TrackControlsRef,
    TrackParameterRef,
)
from bitwig_agent.protocol.values import Expect

TransferFunction = Literal["linear", "rectify_pos", "rectify_neg", "abs_linear", "inv_abs_linear", "cubic", "inv_cubic"]
ModulationAmount = Annotated[float, Field(allow_inf_nan=False)]
MAX_INITIAL_MAPPINGS = 64
OUTPUT_ID = "Source output id from modulators.list; may be omitted when the modulator has exactly one output."
AMOUNT = "Modulation depth in the target's own value units, not normalized (measured audibly on Polysynth Pitch on Bitwig 6.1.4 and 6.1.7: semitones, so 12 is an octave); negative inverts. Up to the target's modulationRange (its whole span in those units, read back on each mapping); beyond it rejects, nothing is clamped. Exactly one of amount or depth."
DEPTH = "Modulation depth as a fraction of the target's whole span (its modulationRange), -1..1: 0.5 sweeps half of the control's range whatever its units, so 0.25 on a filter cutoff is a quarter of its range; negative inverts. The extension writes depth x modulationRange as the amount; the mapping reads back both. Exactly one of amount or depth."
TRANSFER = "linear, rectify_pos/rectify_neg (keep one half), abs_linear, inv_abs_linear, cubic, inv_cubic. Omitted keeps an existing mapping's transfer; a new mapping gets linear."
ENABLED = "Omitted keeps an existing mapping's state; a new mapping is enabled."
TARGET = "A parameter ref: of the device itself (parameters.list), of its Grid modules (grid.export) or modulators (modulators.list), one of its Remote Controls (devices.remote.get: the parameter the control drives, also one of a device inside it, such as Polymer's filter cutoff), or a parameter of another device, a root device or one inside a chain (parameters.list), as far as Bitwig lets the modulator reach. From a Track Controls modulator: a device parameter, a track's volume or pan (tracks.get) or another of its modulators' controls, anywhere Bitwig lets that modulator reach (its track and the tracks inside it; the master track's: the whole project)."
CONTROLS = "A track's Track Controls ref is the controls of tracks.get; the master track's are the project's."


def same_owner(source: OwnerDeviceRef, target: MappingParameterRef) -> bool:
    """Whether a mapping target may be mapped from a modulator on source: anything for Track Controls, whose reach
    Bitwig itself decides; from a device, a parameter of any device (Bitwig decides there too) or a Grid module,
    modulator or Remote Controls control of that same device."""
    if isinstance(source, TrackControlsRef) or isinstance(target, DeviceParameterRef):
        return True
    if isinstance(target, TrackParameterRef):
        return False
    return target.owner.device == source


class ModulatorsListArgs(StatusArgs):
    target: OwnerDeviceRef = Field(description="The root device whose modulators to read, or a track's Track Controls.")
    offset: int = Field(default=0, ge=0, le=100000)
    limit: int = Field(default=64, ge=1, le=128)


class ModulatorsGetArgs(StatusArgs):
    target: ModulatorRef


class ModulatorsInsertArgs(StatusArgs):
    to: ModulatorInsertTargetRef = Field(
        description="The root device, or a track's Track Controls, to add a modulator to (devices inside chains are not supported; add the modulator to the parent root device and map it to the chain device's parameter); it is appended after the others."
    )
    typeName: str = omitted(
        min_length=1,
        max_length=128,
        description="Modulator type name from modulators.describe, e.g. 'Random' or 'Beat LFO'; exactly one of typeName or typeId.",
    )
    typeId: Uuid = omitted(
        description="Native modulator type UUID (the typeId of a modulators.list row); exactly one of typeName or typeId."
    )

    @model_validator(mode="after")
    def validate_one_type(self) -> Self:
        if len({"typeName", "typeId"} & self.model_fields_set) != 1:
            raise ValueError("supply exactly one of typeName or typeId")
        return self


class MappingDepth(StrictModel):
    """A mapping's depth: the raw amount in the target's units, or depth, a fraction of the target's span."""

    amount: ModulationAmount = omitted(description=AMOUNT)
    depth: float = omitted(ge=-1, le=1, description=DEPTH)

    @model_validator(mode="after")
    def validate_one_depth(self) -> Self:
        if len({"amount", "depth"} & self.model_fields_set) != 1:
            raise ValueError("supply exactly one of amount or depth")
        return self


class InitialMapping(MappingDepth):
    """A mapping from the modulator a modulators.insert creates, set with modulators.map right after the insert."""

    target: MappingParameterRef = Field(description=TARGET)
    outputId: str = omitted(max_length=1024, description=OUTPUT_ID)
    transfer: TransferFunction = omitted(description=TRANSFER)
    enabled: bool = omitted(description=ENABLED)


class ModulatorsInsertConfigureArgs(ModulatorsInsertArgs):
    params: InitialParams = omitted(
        description="Initial control values by name or id (as modulators.get names them, or its ref id such as ATTACK): the raw value, {display} or {label}, set with parameters.set right after the insert."
    )
    map: list[InitialMapping] = omitted(
        min_length=1, max_length=MAX_INITIAL_MAPPINGS, description="Mappings from the new modulator, made after params."
    )

    @model_validator(mode="after")
    def validate_map_device(self) -> Self:
        for i, mapping in enumerate(self.map or ()):
            if not same_owner(self.to, mapping.target):
                raise ValueError(f"map[{i}].target: a Grid module, modulator or Remote Controls target must be on `to`")
        return self


class ModulatorsDeleteArgs(StatusArgs):
    target: ModulatorRef


StepValues = Annotated[
    list[Annotated[float, Field(ge=-MODULATOR_STEP_LIMIT, le=MODULATOR_STEP_LIMIT)]],
    Field(min_length=1, max_length=STEP_ENTRIES),
]
"""Step values from step 0, within the Steps sliders' -1..1 (the host reports the same minimum/maximum on read)."""


LiveStepValues = Annotated[
    list[Annotated[float, Field(ge=STEP_MIN, le=STEP_MAX)]], Field(min_length=1, max_length=STEP_ENTRIES)
]
"""The live steps an expect compares: the native array may hold any finite value a GUI cannot show."""


class StepsExpect(Expect):
    values: LiveStepValues


class ModulatorsStepsSetArgs(StatusArgs):
    target: ModulatorParameterRef = Field(
        description="The step array's parameter ref: the ref of a modulators.list parameters entry whose value.kind is steps."
    )
    values: StepValues = Field(
        description="The steps to write from step 0, 1..256 numbers within -1..1, the Steps sliders' range (outside it is out_of_bounds, nothing written); steps beyond the list stay, a list longer than arrayLength is out_of_bounds."
    )
    expect: StepsExpect = omitted(
        description="The live steps from step 0 over its own length, as modulators.list reads them; a different one writes nothing."
    )


class MappingExpect(Expect):
    amount: ModulationAmount


class ModulatorsUnmapArgs(StatusArgs):
    source: ModulatorRef = Field(description="The modulator whose output is mapped.")
    outputId: str = omitted(max_length=1024, description=OUTPUT_ID)
    target: MappingParameterRef = Field(description=TARGET)
    expect: MappingExpect = omitted(
        description="Compares the current mapping amount first; a different one writes nothing."
    )

    @model_validator(mode="after")
    def validate_same_device(self) -> Self:
        if not same_owner(self.source.device, self.target):
            raise ValueError("a Grid module, modulator or Remote Controls target must be on the source's device")
        return self


class ModulatorsMapArgs(ModulatorsUnmapArgs, MappingDepth):
    transfer: TransferFunction = omitted(description=TRANSFER)
    enabled: bool = omitted(description=ENABLED)


class ModulatorsDescribeArgs(StatusArgs):
    type: str = omitted(
        min_length=1,
        max_length=128,
        description="Modulator type name, e.g. 'Beat LFO': its help with per-control texts. Omitted lists every type.",
    )
    query: str = omitted(
        min_length=1,
        max_length=256,
        description="Keywords ranked against names, categories, descriptions and keywords, instead of type.",
    )
    lang: Literal["en", "de", "es", "fr", "ja", "ko", "zh"] = omitted(
        description="Documentation language (default en)."
    )
    installationRoot: str = omitted(
        min_length=1,
        max_length=4096,
        description="Bitwig install directory; default $BITWIG_INSTALLATION_ROOT, the install of $BITWIG_API_JAR, then /opt/bitwig-studio.",
    )

    @model_validator(mode="after")
    def validate_one_selector(self) -> Self:
        if {"type", "query"} <= self.model_fields_set:
            raise ValueError("supply at most one of type or query")
        return self


DEVICE_REF = {
    "kind": "device",
    "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"},
    "index": 0,
    "name": "Poly Grid",
}
MODULATOR_REF = {"kind": "modulator", "device": DEVICE_REF, "id": "abcdef01-2345-6789-abcd-0123456789ab", "name": "LFO"}
GRID_PARAMETER_REF = {
    "kind": "parameter",
    "owner": {"kind": "gridModule", "device": DEVICE_REF, "id": "abcdef02-2345-6789-abcd-0123456789ab", "name": "AD"},
    "id": "DECAY",
}
DEVICE_PARAMETER_REF = {"kind": "parameter", "owner": DEVICE_REF, "id": "CONTENTS/PID1a", "name": "Cutoff"}
MODULATOR_PARAMETER_REF = {
    "kind": "parameter",
    "owner": {**MODULATOR_REF, "id": "abcdef03-2345-6789-abcd-0123456789ab", "name": "Random"},
    "id": "from-modulators.list",
}

STEPS_PARAMETER_REF = {**MODULATOR_PARAMETER_REF, "id": "DATA"}

MODULATORS_LIST_DESCRIPTION = (
    "Read the modulators of one root device (the Modulators section of a device) in a single call, without selection: per modulator its ref, typeId, name, x/y, parameters (parameter ref and value {value, display, kind, minimum, maximum, numericUnit?, numericDomain?, options?}; a Steps modulator's step array is one parameter, ref id such as DATA, with value {kind: steps, values: every step, arrayLength, minimum, maximum}, written with modulators.steps.set), read-only string-panel rows, and outputs with their mappings (target parameter ref, amount in the target's own value units, modulationRange: the target's whole span in those units, depth: amount / modulationRange, transfer, enabled, polyphonic, scaledByAnotherSource). offset 0..100000 and limit 1..128 (default 64) page the modulators. complete=false lists unsupported controls; sidechains lists the ids of a modulator's sidechain source choosers (Note Sidechain's SOURCE, Audio Sidechain's SIDECHAIN): devices.sidechain.get lists each with the sidechain ref (modulatorId) devices.sidechain.set takes, track_notes for a Note Sidechain; contentsAvailable=false means the modulator was never opened; a mapping target without a parameter ref is {location, path, parameterId} (see below). Discover target with devices.list, or pass a track's Track Controls for the modulators of its track header (the master track's are the project's). "
    + " Also returns target, count, window {offset, limit, total, returned} and nativeMutation false; complete is false for a partial page, unmaterialized contents or unsupported controls (listed in unsupported). A Steps modulator Step Count control (STEPS) is a separate integer parameter and does not cut values; its trigger controls (CLEAR_TRIGGER, RANDOM_TRIGGER, NUDGE_LEFT, NUDGE_RIGHT) stay in unsupported. A mapping target is a parameter ref when it resolves (a Grid module or modulator control of this device, a direct parameter of the device, or a parameter reachable from it); otherwise it is {location: device or external, path, parameterId}. Controls are written with parameters.set (owner kind modulator). Work limits: 4096 primary members, 256 direct children per modulator, 256 mappings per output, 1024 UTF-16 units per native text; overflow is out_of_bounds, never clipped. Secondary and nested modulators are not covered. "
    + CONTROLS
)
MODULATORS_GET_DESCRIPTION = "Read one modulator, in the same row shape as modulators.list: target is a modulator ref from modulators.list or modulators.insert. Also returns parent (the modulator's device), complete, unsupported and nativeMutation."
MODULATORS_DESCRIBE_DESCRIPTION = "Bitwig's own in-app help for device modulators, read offline from the local install (client-side; no host call). With type, one modulator: description, category, keywords, per-control help (docKey, title, description) and the shared help; without it, every type with name, category and one-line description (query ranks them by name, category, keywords and description, e.g. 'random', 'envelope'). Live kinds, ranges and values are not in these files: read them with modulators.list after inserting. Per-control documentedValues are marked unverified."
MODULATORS_INSERT_DESCRIPTION = "Add one device modulator to the root device `to`, or to a track's Track Controls (a track modulator; on the master track a project modulator; devices inside chains are not supported, so attach the modulator to the parent root device and map it to the chain device's parameter) (typeName from modulators.describe, e.g. Random, Steps, Beat LFO, ADSR) after the existing ones, via Bitwig's own modulator-browser insertion. Returns the new row with its ref after verifying membership and type. A write through a ref read before the insert is target_changed when that modulator's name has changed since; modulators.get reports the current ref. Verified by membership equal to the previous list plus exactly one modulator of the type. Needs a stopped, nonrecording, nonautomation transport. Never retry an unknown outcome: read modulators.list."
MODULATORS_INSERT_CONFIGURE_DESCRIPTION = MODULATORS_INSERT_DESCRIPTION.replace(
    " Needs a stopped",
    " params {name or id: value} sets its controls and map [{target, amount or depth, ...}] maps it in the same call (modulators.get names, parameters.set values, modulators.map fields); entries has one step each; once the insert applied the result has created:true and its ref, parameters lists each params key's outcome, and if a later step failed (the top-level outcome is the worst entry) next finishes with parameters.set / modulators.map on that ref, never repeat the insert. Needs a stopped",
)
MODULATORS_DELETE_DESCRIPTION = "Delete one device modulator (and its mappings) with Bitwig's native undoable delete: target is a modulator ref. Membership is verified afterwards. Stopped transport required; never retry an unknown outcome. Verified by membership equal to the previous list minus the deleted one."
MODULATORS_STEPS_SET_DESCRIPTION = "Write a Steps modulator's step values: target is the parameter ref of the step array from modulators.list/get (the parameters entry whose value.kind is steps, id such as DATA), values the steps from step 0 (1..256 numbers within -1..1, the Steps sliders' range, as value.minimum/maximum report; outside it nothing is written; 32-bit floats, nothing clamped; steps beyond the list stay; longer than value.arrayLength is out_of_bounds). expect {values} compares the live steps over its own length first (stale: target_changed, observed {value} the whole array). The whole array is replaced in one native operation and read back exactly: applied (previousValues), already_matched, or unknown when it does not read back; never retry an unknown outcome. Needs recording and automation write off (a playing transport is fine)."
MODULATORS_MAP_DESCRIPTION = "Set a modulation mapping from a modulator output to a control, whether or not one exists: source is a modulator ref, target a parameter ref of the device itself, a Grid module or another modulator of it (from parameters.list, grid.export refs or modulators.list), one of its Remote Controls (devices.remote.get; the parameter the control drives is mapped, which may belong to a device inside it, such as Polymer's filter), or a parameter of another device, a root device or one inside a chain (parameters.list), as far as Bitwig lets the modulator reach (else unsupported_scope), amount in the target's own value units (not normalized: measured on Polysynth Pitch on 6.1.4 and 6.1.7, 0.5 is half a semitone), at most the target's modulationRange (not clamped), or instead depth -1..1, a fraction of the target's whole span (0.25 is a quarter of the control's range in any units; written as depth x modulationRange). An omitted transfer or enabled keeps an existing mapping's value (a new mapping gets linear, enabled). outputId may be omitted for single-output modulators. expect {amount} compares the current mapping first. From a Track Controls modulator target may be any device parameter, a track's volume or pan, or a control of another of its modulators, as far as Bitwig lets that modulator reach (its track and the tracks inside it; the master track's: the whole project; else unsupported_scope); Grid module controls and other devices' modulators are not such targets yet. Uses Bitwig's undoable modulation add; verified by mapping readback (the amount read back must equal the one asked within 1e-6 of max(1, |amount|), since a depth product may be stored rounded). Stopped transport required; never retry an unknown outcome. Exactly one of amount or depth (else invalid_params); an amount beyond modulationRange is invalid_params, and a target whose range is not a positive finite span refuses depth. Polarity is not a mapping property but a modulator parameter (an LFO bipolar switch). A pair Bitwig refuses (a modulator modulating itself) is unsupported_scope. For a Remote Controls target the page shown name is compared (another name is target_changed, an empty slot target_not_found). A missing modulator, output or control is stale/target_not_found; a renamed modulator is target_changed with current, and an amount that differs from expect is target_changed with observed {amount}. Results carry ref (the target), previousMapping and mapping. Unmaterialized contents are native_unavailable."
MODULATORS_UNMAP_DESCRIPTION = "Remove one modulation mapping (Bitwig's undoable Clear modulation): source is a modulator ref, target the mapped parameter ref. expect {amount} compares the current mapping first. Verified by readback. Stopped transport required. A mapping that is not there is already_matched. A stale or changed source or amount is reported as for modulators.map."


SPECS: dict[str, ToolSpec] = {
    "modulators.list": ToolSpec(
        ModulatorsListArgs,
        MODULATORS_LIST_DESCRIPTION,
        True,
        examples=({"target": DEVICE_REF, "offset": 0, "limit": 64},),
        records="modulators",
    ),
    "modulators.describe": ToolSpec(
        ModulatorsDescribeArgs,
        MODULATORS_DESCRIBE_DESCRIPTION,
        True,
        examples=({"type": "Beat LFO"}, {"query": "envelope follower"}, {}),
        host=False,
    ),
    "modulators.get": ToolSpec(
        ModulatorsGetArgs, MODULATORS_GET_DESCRIPTION, True, examples=({"target": MODULATOR_REF},)
    ),
    "modulators.insert": ToolSpec(
        ModulatorsInsertConfigureArgs,
        MODULATORS_INSERT_CONFIGURE_DESCRIPTION,
        False,
        examples=(
            {"to": DEVICE_REF, "typeName": "Random"},
            {"to": DEVICE_REF, "typeId": "bf29a7b0-91dc-4851-8a94-c63f358f3cda"},
            {
                "to": DEVICE_REF,
                "typeName": "LFO",
                "params": {"Rate": -0.60206},
                "map": [{"target": GRID_PARAMETER_REF, "depth": 0.3}],
            },
        ),
        wire=ModulatorsInsertArgs,
        wire_description=MODULATORS_INSERT_DESCRIPTION,
        requires=STOPPED,
    ),
    "modulators.delete": ToolSpec(
        ModulatorsDeleteArgs,
        MODULATORS_DELETE_DESCRIPTION,
        False,
        examples=({"target": MODULATOR_REF},),
        requires=STOPPED,
    ),
    "modulators.steps.set": ToolSpec(
        ModulatorsStepsSetArgs,
        MODULATORS_STEPS_SET_DESCRIPTION,
        False,
        examples=({"target": STEPS_PARAMETER_REF, "values": [0.5, -0.5, 0.25, 0], "expect": {"values": [0, 0, 0, 0]}},),
    ),
    "modulators.map": ToolSpec(
        ModulatorsMapArgs,
        MODULATORS_MAP_DESCRIPTION,
        False,
        examples=(
            {"source": MODULATOR_REF, "target": GRID_PARAMETER_REF, "amount": 0.5},
            {"source": MODULATOR_REF, "target": DEVICE_PARAMETER_REF, "depth": 0.25},
            {
                "source": MODULATOR_REF,
                "outputId": "from-modulators.list",
                "target": MODULATOR_PARAMETER_REF,
                "amount": -0.25,
                "transfer": "cubic",
                "expect": {"amount": 0.5},
            },
        ),
        requires=STOPPED,
    ),
    "modulators.unmap": ToolSpec(
        ModulatorsUnmapArgs,
        MODULATORS_UNMAP_DESCRIPTION,
        False,
        examples=({"source": MODULATOR_REF, "target": GRID_PARAMETER_REF, "expect": {"amount": 0.5}},),
        requires=STOPPED,
    ),
}

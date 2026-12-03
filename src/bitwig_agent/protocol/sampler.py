from __future__ import annotations

from typing import Any, Self

from pydantic import Field, model_validator

from bitwig_agent.protocol.base import NOT_RECORDING, StatusArgs, ToolSpec
from bitwig_agent.protocol.devices import DEVICE_REF_EXAMPLE
from bitwig_agent.protocol.refs import DeviceRef
from bitwig_agent.protocol.values import Expect

SLICES_MAX = 4096


class SamplerGetArgs(StatusArgs):
    target: DeviceRef = Field(description="A Sampler: a device ref from devices.list, at the root or inside a chain.")


class SlicesExpect(Expect):
    starts: list[float] = Field(
        max_length=SLICES_MAX,
        description="The start of every slice, in order, exactly as a fresh devices.sampler.get returned them.",
    )


def seconds() -> Any:
    return Field(ge=0, description="Seconds from the start of the sample, inside the slicing range.")


class SliceEditArgs(StatusArgs):
    target: DeviceRef = Field(description="A Sampler playing a sliced sample.")
    expect: SlicesExpect = Field(description="The slices this edit applies to; a mismatch writes nothing.")


class SliceIndexArgs(SliceEditArgs):
    index: int = Field(ge=0, lt=SLICES_MAX, description="The slice's index in devices.sampler.get's slices.")

    @model_validator(mode="after")
    def validate_index(self) -> Self:
        if self.index >= len(self.expect.starts):
            raise ValueError("index must name one of expect.starts")
        return self


class SliceInsertArgs(SliceEditArgs):
    start: float = seconds()


class SliceMoveArgs(SliceIndexArgs):
    start: float = seconds()


SAMPLER_REF = {**DEVICE_REF_EXAMPLE, "name": "Sampler"}
EXPECT = {"starts": [0.0, 0.5, 1.0]}

SAMPLER_GET_DESCRIPTION = "Read what a Sampler plays, natively and without selecting anything (Bitwig 6.1.4/6.1.7). kind is sliced, multisample, sample or empty. sliced: slicing {mode (divisions, beats, onsets, pitch or manual), divisions, onsetSensitivity, start, end (the sliced range of the sample)} and slices [{index, start, end, manual}], all times in seconds from the start of the sample; manual is a slice made or moved by hand. multisample: zones [{index, lowKey, highKey, lowVelocity, highVelocity, sample}]. sample: sample. A sample is {name, rootKey, start, end} (the played region, seconds). A device that is not a Sampler is invalid_target. Pass the slices' starts as expect to the slice edits."
SLICE_EDIT = "Bitwig's own slice operation, in any slicing mode, one Undo step; the slicing mode does not change. expect.starts must equal the slices' starts as devices.sampler.get returns them (else error stale/target_changed with observed.starts, nothing written). Verified by the slices read back natively (native_readback); the result has ref and slices. A read back that differs is unknown/readback_mismatch: inspect with devices.sampler.get, never retry."
SLICES_INSERT_DESCRIPTION = (
    "Insert a manual slice into a sliced Sampler at start (seconds). Bitwig starts the new slice 0.00005 s before start; the slice before it now ends there. It must start inside the slicing range where no slice starts (else invalid_params); a slice that already starts at start is already_matched. "
    + SLICE_EDIT
)
SLICES_MOVE_DESCRIPTION = (
    "Move the start of slice index of a sliced Sampler to start (seconds), past its neighbours too: the slice becomes manual, the slice before it now ends there, and the slices are renumbered in start order. Inside the slicing range where no other slice starts (else invalid_params); a slice already there is already_matched. "
    + SLICE_EDIT
)
SLICES_DELETE_DESCRIPTION = (
    "Delete slice index of a sliced Sampler, manual or computed: the slice before it now ends where it ended. "
    + SLICE_EDIT
)

SPECS: dict[str, ToolSpec] = {
    "devices.sampler.get": ToolSpec(
        SamplerGetArgs,
        SAMPLER_GET_DESCRIPTION,
        True,
        examples=({"target": SAMPLER_REF},),
        records="slices",
        summary="Read what a Sampler plays: kind sliced (slicing mode and settings, slices [{index, start, end, manual}]), multisample (zones with key and velocity ranges and sample), sample, or empty. Times in seconds from the sample's start. Pass the slices' starts as expect to the slice edits.",
    ),
    "devices.sampler.slices.insert": ToolSpec(
        SliceInsertArgs,
        SLICES_INSERT_DESCRIPTION,
        False,
        examples=({"target": SAMPLER_REF, "start": 0.25, "expect": EXPECT},),
        requires=NOT_RECORDING,
        summary="Insert a slice into a sliced Sampler at start (seconds; Bitwig starts it 0.00005 s earlier). expect.starts: the slices' starts from devices.sampler.get. One Undo step, read back natively; never retry unknown.",
    ),
    "devices.sampler.slices.move": ToolSpec(
        SliceMoveArgs,
        SLICES_MOVE_DESCRIPTION,
        False,
        examples=({"target": SAMPLER_REF, "index": 1, "start": 0.75, "expect": EXPECT},),
        requires=NOT_RECORDING,
        summary="Move slice index of a sliced Sampler to start (seconds); it becomes manual and the slices are renumbered in start order. expect.starts: the slices' starts from devices.sampler.get. One Undo step, read back natively; never retry unknown.",
    ),
    "devices.sampler.slices.delete": ToolSpec(
        SliceIndexArgs,
        SLICES_DELETE_DESCRIPTION,
        False,
        examples=({"target": SAMPLER_REF, "index": 1, "expect": EXPECT},),
        requires=NOT_RECORDING,
        summary="Delete slice index of a sliced Sampler, manual or computed. expect.starts: the slices' starts from devices.sampler.get. One Undo step, read back natively; never retry unknown.",
    ),
}

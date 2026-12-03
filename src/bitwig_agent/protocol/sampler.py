from __future__ import annotations

from typing import Annotated, Any, Literal, Self

from pydantic import Field, field_validator, model_validator

from bitwig_agent.protocol.annotations import SET
from bitwig_agent.protocol.base import NOT_RECORDING, StatusArgs, ToolSpec, omitted, validate_local_path
from bitwig_agent.protocol.devices import DEVICE_REF_EXAMPLE
from bitwig_agent.protocol.refs import DeviceRef
from bitwig_agent.protocol.values import Expect

SLICES_MAX = 4096
DIVISIONS_MAX = 64
SlicingMode = Literal["divisions", "beats", "onsets", "pitch", "manual"]
Beat = Literal["1/1", "1/2", "1/4", "1/4T", "1/8", "1/8T", "1/16", "1/16T", "1/32", "1/32T"]
Key = Annotated[int, Field(ge=0, le=127)]
Velocity = Annotated[int, Field(ge=0, le=127)]
Seconds = Annotated[float, Field(ge=0)]
AUDIO_FILES = (".wav", ".aif", ".aiff", ".flac", ".mp3", ".ogg")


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


SETTINGS = {"divisions": ("divisions",), "beat": ("beats",), "sensitivity": ("onsets", "pitch")}
"""Each slicing setting and the modes it belongs to."""


class SlicingSetArgs(StatusArgs):
    target: DeviceRef = Field(description="A Sampler playing a sliced sample or a single sample.")
    mode: SlicingMode = Field(description="The slicing mode, as the Sampler's Slicing menu names it.")
    divisions: int = omitted(ge=1, le=DIVISIONS_MAX, description="With mode divisions: the number of equal slices.")
    beat: Beat = omitted(description="With mode beats: the length of each slice (T: triplet).")
    sensitivity: float = omitted(
        ge=0,
        le=1,
        description="With mode onsets or pitch: 0..1, higher keeps more slices (onsets: 1 uses every onset).",
    )

    @model_validator(mode="after")
    def validate_setting(self) -> Self:
        for field, modes in SETTINGS.items():
            if getattr(self, field) is not None and self.mode not in modes:
                raise ValueError(f"{field} goes with mode {' or '.join(modes)}")
        return self


class SamplerLoadArgs(StatusArgs):
    target: DeviceRef = Field(description="A Sampler: a device ref from devices.list, at the root or inside a chain.")
    file: str = Field(
        min_length=6, max_length=4096, description=f"Absolute path of an audio file ({', '.join(AUDIO_FILES)})."
    )
    keyTracking: bool = omitted(
        description="true (default): the sample follows the keys from its root key, the note a file name ends in "
        "(chop_Bb4.wav: 82, C3 = 60) or else C3 (60); false: every key plays it at its own pitch, root key C3 (60)."
    )

    @field_validator("file")
    @classmethod
    def validate_file(cls, value: str) -> str:
        if validate_local_path(value).suffix.lower() not in AUDIO_FILES:
            raise ValueError(f"file must be an audio file ({', '.join(AUDIO_FILES)})")
        return value


class ZoneExpect(Expect):
    count: int = Field(ge=1, description="The number of zones, as devices.sampler.get returned them.")
    lowKey: Key
    highKey: Key
    lowVelocity: Velocity
    highVelocity: Velocity
    rootKey: Key = Field(description="The zone's sample.rootKey.")
    keyTracking: bool = omitted(description="The zone's sample.keyTracking; left out, it is not compared.")
    start: Seconds = Field(description="The zone's sample.start.")
    end: Seconds = Field(description="The zone's sample.end.")


class ZoneSetArgs(StatusArgs):
    target: DeviceRef = Field(description="A Sampler playing a multisample.")
    index: int = Field(ge=0, description="The zone's index in devices.sampler.get's zones.")
    expect: ZoneExpect = Field(
        description="The zone as devices.sampler.get returned it, and the zone count; a mismatch writes nothing."
    )
    lowKey: Key = omitted(description="Lowest key the zone plays.")
    highKey: Key = omitted(description="Highest key the zone plays.")
    lowVelocity: Velocity = omitted(description="Lowest velocity the zone plays.")
    highVelocity: Velocity = omitted(description="Highest velocity the zone plays.")
    rootKey: Key = omitted(description="The key that plays the sample at its own pitch.")
    keyTracking: bool = omitted(
        description="true: the zone's sample follows the keys from its root key; false: every key plays it at its own pitch."
    )
    start: Seconds = omitted(description="Where the zone's sample starts playing, seconds from the file's start.")
    end: Seconds = omitted(description="Where the zone's sample stops playing, seconds from the file's start.")

    @model_validator(mode="after")
    def validate_index(self) -> Self:
        if self.index >= self.expect.count:
            raise ValueError("index must be below expect.count")
        return self


SliceTrigger = Literal["key_chromatic", "key_white", "key_black", "select", "velocity"]


class SamplerSetArgs(StatusArgs):
    target: DeviceRef = Field(description="A Sampler playing a single sample or a sliced sample.")
    keyTracking: bool = omitted(
        description="Bitwig's Keytrack toggle. true: the key (from rootKey) and a note's transpose expression pitch the "
        "sample; false: every note plays it at its own pitch. A slice picked by key never follows its key or transpose."
    )
    rootKey: Key = omitted(description="The key that plays the sample at its own pitch when it key-tracks.")
    sliceTrigger: SliceTrigger = omitted(
        description="Sliced sample only: what picks the slice. key_chromatic (default), key_white, key_black: the key, "
        "from the First Slice Note up; select: the Select parameter at note-on; velocity: the note's velocity. With "
        "select or velocity the key and transpose then pitch the slice when keyTracking is true."
    )

    @model_validator(mode="after")
    def validate_fields(self) -> Self:
        if self.keyTracking is None and self.rootKey is None and self.sliceTrigger is None:
            raise ValueError("give keyTracking, rootKey or sliceTrigger")
        return self


SAMPLER_REF = {**DEVICE_REF_EXAMPLE, "name": "Sampler"}
EXPECT = {"starts": [0.0, 0.5, 1.0]}

SAMPLER_GET_DESCRIPTION = "Read what a Sampler plays, natively and without selecting anything (Bitwig 6.1.4/6.1.7/6.1.10). kind is sliced, multisample, sample or empty. sliced: slicing {mode (divisions, beats, onsets, pitch or manual), divisions, beat (the Beats length: 1/1 .. 1/32T), onsetSensitivity, pitchSensitivity, start, end (the sliced range of the sample)}, rootKey, keyTracking, sliceTrigger (key_chromatic, key_white, key_black, select or velocity: what picks the slice) and slices [{index, start, end, manual}], all times in seconds from the start of the sample; manual is a slice made or moved by hand. multisample: zones [{index, lowKey, highKey, lowVelocity, highVelocity, sample}]. sample: sample. A sample is {name, rootKey, keyTracking, start, end} (the played region, seconds). keyTracking is Bitwig's Keytrack toggle: true, the key and a note's transpose expression pitch the sample from its root key; false, every note plays it at its own pitch. A slice picked by key always plays at its own pitch. A device that is not a Sampler is invalid_target. Pass the slices' starts as expect to the slice edits."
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

SLICING_SET_DESCRIPTION = "Set a sliced Sampler's slicing mode and that mode's setting, as its Slicing panel does. A Sampler playing a single sample (a dropped or loaded file) first becomes a sliced Sampler, as Bitwig's Insert sliced Sampler (a Ctrl-drop of the sample) makes it, played one-shot, in the same Undo step. Modes: divisions cuts the sliced range into divisions equal slices (1..64), beats at every beat (1/1 .. 1/32, T for triplets) on the sample's own detected tempo, onsets at transients (sensitivity 0..1: lower drops weaker onsets, 1 uses all), pitch at pitch changes (sensitivity 0..1: lower makes fewer slices), manual keeps only the slices made by hand. A setting left out keeps the mode's current one. Changing the mode or its setting recomputes the computed slices (deleted ones come back); manual slices stay. Settings already as asked are already_matched. One Undo step; verified by the slicing settings read back natively (native_readback); the result has ref, slicing, slices as read right after and settled: false while an onsets, beats or pitch slicing reads no computed slice, as when Bitwig is still analysing a newly loaded file (its slices appear seconds later: read devices.sampler.get again) or the setting finds none. A read back that differs is unknown/readback_mismatch: inspect with devices.sampler.get, never retry."
LOAD_DESCRIPTION = "Load an audio file into an existing Sampler in place of what it plays (a sample, slices or a multisample), as Bitwig's Load Sample does: the Sampler then plays the whole file as one sample (named as the file, with its extension); its other settings stay. keyTracking (default true) is the new sample's key tracking. With key tracking the root key is the note the file name ends in, in Bitwig's names (C3 = 60: chop_Bb4.wav gets 82, tone_C5.wav 84), else C3 (60); Bitwig does not detect the pitch. Without key tracking it is C3 (60). Read resource.sample.rootKey, and change it with devices.sampler.set. A missing file is invalid_target, nothing written. One Undo step; verified by the Sampler read back natively playing a single sample (native_readback); the result has ref and resource (devices.sampler.get's reading). Otherwise unknown/readback_mismatch: inspect with devices.sampler.get, never retry."
ZONE_SET_DESCRIPTION = "Edit one zone of a multisample Sampler: its key range (lowKey..highKey), velocity range (lowVelocity..highVelocity), its sample's root key, key tracking and played region (start..end, seconds of the file). Zones made by clips.slice to:multisample do not key-track: the zone plays at its own pitch, ignoring the note's transpose expression, until keyTracking is true (then from rootKey). Fields left out stay. expect is the zone as devices.sampler.get returned it (lowKey, highKey, lowVelocity, highVelocity and sample rootKey, start, end; keyTracking is compared when given) and the zone count; a mismatch is error stale/target_changed with observed {count, zone}, nothing written. A range that would end before it starts is invalid_params. A zone already as asked is already_matched. One Undo step; verified by the zone read back natively (native_readback); the result has ref and zone. A read back that differs is unknown/readback_mismatch: inspect with devices.sampler.get, never retry."

SAMPLER_SET_DESCRIPTION = "Set the root key and key tracking (Bitwig's Keytrack toggle) of the single or sliced sample a Sampler plays, and a sliced sample's sliceTrigger, as its inspector does. Key tracking on: the key, from rootKey, and a note's transpose expression pitch the sample; off: every note plays it at its own pitch. A slice picked by key (sliceTrigger key_chromatic, Bitwig's default, key_white or key_black) always plays at its own pitch: Bitwig ignores its key and transpose for pitch. With sliceTrigger velocity (the velocity picks the slice) or select (the Select parameter does) and keyTracking true, the key and transpose pitch the slice (6.1.10 render: +12 transpose an octave up). A multisample's root keys and key tracking are its zones' (devices.sampler.zones.set): invalid_target, as is a Sampler that plays nothing, or sliceTrigger on a single sample. Fields left out stay; already as asked is already_matched. One Undo step; verified by native readback (native_readback); the result has ref and resource (devices.sampler.get's reading). A read back that differs is unknown/readback_mismatch: inspect with devices.sampler.get, never retry."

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
    "devices.sampler.slicing.set": ToolSpec(
        SlicingSetArgs,
        SLICING_SET_DESCRIPTION,
        False,
        examples=(
            {"target": SAMPLER_REF, "mode": "onsets", "sensitivity": 0.6},
            {"target": SAMPLER_REF, "mode": "beats", "beat": "1/8"},
            {"target": SAMPLER_REF, "mode": "divisions", "divisions": 16},
        ),
        requires=NOT_RECORDING,
        summary="Set a Sampler's slicing mode (divisions, beats, onsets, pitch, manual) and its setting (divisions, beat, sensitivity); a single-sample Sampler becomes sliced first. Computed slices are recomputed, manual ones stay. One Undo step, read back natively; never retry unknown.",
    ),
    "devices.sampler.load": ToolSpec(
        SamplerLoadArgs,
        LOAD_DESCRIPTION,
        False,
        examples=({"target": SAMPLER_REF, "file": "/home/user/Samples/vocal.wav"},),
        requires=NOT_RECORDING,
        annotations=SET,
        summary="Load an audio file into an existing Sampler (Bitwig's Load Sample): it then plays the whole file as one sample. One Undo step, read back natively; never retry unknown.",
    ),
    "devices.sampler.set": ToolSpec(
        SamplerSetArgs,
        SAMPLER_SET_DESCRIPTION,
        False,
        examples=(
            {"target": SAMPLER_REF, "sliceTrigger": "velocity", "keyTracking": True},
            {"target": SAMPLER_REF, "rootKey": 82},
        ),
        requires=NOT_RECORDING,
        summary="Set the root key, key tracking and (sliced) sliceTrigger of a Sampler's sample. Slices picked by key ignore note pitch and transpose; with sliceTrigger velocity or select and keyTracking true the key and transpose pitch them. One Undo step, read back natively; never retry unknown.",
    ),
    "devices.sampler.zones.set": ToolSpec(
        ZoneSetArgs,
        ZONE_SET_DESCRIPTION,
        False,
        examples=(
            {
                "target": SAMPLER_REF,
                "index": 0,
                "lowKey": 48,
                "highKey": 59,
                "rootKey": 53,
                "expect": {
                    "count": 2,
                    "lowKey": 0,
                    "highKey": 59,
                    "lowVelocity": 0,
                    "highVelocity": 127,
                    "rootKey": 60,
                    "start": 0.0,
                    "end": 1.5,
                },
            },
        ),
        requires=NOT_RECORDING,
        summary="Edit a multisample Sampler zone: key and velocity ranges, its sample's root key, key tracking and played region (seconds). expect: the zone from devices.sampler.get and the zone count. One Undo step, read back natively; never retry unknown.",
    ),
}

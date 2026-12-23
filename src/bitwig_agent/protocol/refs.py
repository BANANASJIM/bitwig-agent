"""Refs: typed JSON objects that name one host object. They come from reads and go back into writes verbatim."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Annotated, Any, ClassVar, Literal, NamedTuple

from pydantic import (
    Discriminator,
    Field,
    Tag,
    TypeAdapter,
    ValidationError,
    ValidatorFunctionWrapHandler,
    WrapValidator,
)

from bitwig_agent.protocol.base import MAX_BEAT, Nonempty, ReasonError, StrictModel, Uuid, omitted
from bitwig_agent.protocol.limits import DEVICE_WINDOW, MIDI_CC_MAX, MIDI_CHANNELS, REMOTE_PAGE_SLOTS, SEND_WINDOW

JAVA_INT_MAX = 2**31 - 1
Name = Annotated[str, Field(max_length=4096)]
Index = Annotated[int, Field(ge=0, le=JAVA_INT_MAX)]
Beats = Annotated[float, Field(ge=0, le=MAX_BEAT)]
CONTROL_ID = "^(" + "|".join(str(slot) for slot in range(REMOTE_PAGE_SLOTS)) + ")$"
MIDI_ID = (
    "^midi/("
    + "|".join(str(channel) for channel in range(1, MIDI_CHANNELS + 1))
    + ")/(pitchBend|pressure|cc/("
    + "|".join(str(number) for number in range(MIDI_CC_MAX + 1))
    + "))$"
)


class Roles(NamedTuple):
    """How a resolver uses each field: locate finds the object, compared must still match, targetOnly is compared
    only when the ref is the object written (not an ancestor of it)."""

    locate: tuple[str, ...]
    compared: tuple[str, ...] = ()
    targetOnly: tuple[str, ...] = ()

    def fields(self) -> tuple[str, ...]:
        return ("kind", *self.locate, *self.compared, *self.targetOnly)


ROLES: dict[str, Roles] = {
    "track": Roles(("id",), targetOnly=("name",)),
    "scene": Roles(("index",), ("name",)),
    "slot": Roles(("track", "scene")),
    "clip": Roles(("track", "slot", "lane", "start"), ("name",)),
    "device": Roles(("track", "chain", "index", "role"), ("name",)),
    "chain": Roles(("device", "id"), targetOnly=("name",)),
    "parameter": Roles(("owner", "id"), targetOnly=("name",)),
    "remotePage": Roles(("device", "index"), ("name",)),
    "send": Roles(("track", "index"), ("name",)),
    "sidechain": Roles(("device", "index"), ("id", "modulatorId", "moduleId")),
    "modulator": Roles(("device", "id"), targetOnly=("name",)),
    "gridModule": Roles(("device", "id"), targetOnly=("name",)),
    "marker": Roles(("index",), ("name", "beat")),
    "transport": Roles(()),
}


class Ref(StrictModel):
    """One variant of a ref kind; TAG tells it apart from the other variants of its kind."""

    TAG: ClassVar[str]


class TrackRef(Ref):
    TAG = "track"
    kind: Literal["track"]
    id: Uuid
    name: Name


class SceneRef(Ref):
    TAG = "scene"
    kind: Literal["scene"]
    index: Index
    name: Name | None = Field(description="null for an unnamed scene, which then has no rename protection.")


class SlotRef(Ref):
    TAG = "slot"
    kind: Literal["slot"]
    track: TrackRef
    scene: SceneRef


class LauncherSlot(StrictModel):
    scene: SceneRef


class LauncherClipRef(Ref):
    TAG = "clip:launcher"
    kind: Literal["clip"]
    track: TrackRef
    slot: LauncherSlot
    name: Name


class ArrangerClipRef(Ref):
    TAG = "clip:arranger"
    kind: Literal["clip"]
    track: TrackRef
    lane: Literal["main"]
    start: Beats
    name: Name


DeviceIndex = Annotated[int, Field(ge=0, le=DEVICE_WINDOW - 1)]


class TrackDeviceRef(Ref):
    TAG = "device:track"
    kind: Literal["device"]
    track: TrackRef
    index: DeviceIndex
    name: Name


class ChainDeviceRef(Ref):
    TAG = "device:chain"
    kind: Literal["device"]
    chain: ChainRef
    index: DeviceIndex
    name: Name


class TrackControlsRef(Ref):
    """The hidden Track Controls device of a track: its modulators and Remote Controls pages are the track's (the
    master track's are the project's)."""

    TAG = "device:controls"
    kind: Literal["device"]
    track: TrackRef
    role: Literal["controls"]


class ChainRef(Ref):
    TAG = "chain"
    kind: Literal["chain"]
    device: DeviceRef
    id: Uuid
    name: Name


class RemotePageRef(Ref):
    TAG = "remotePage"
    kind: Literal["remotePage"]
    device: OwnerDeviceRef
    index: Index
    name: Name


class SendRef(Ref):
    TAG = "send"
    kind: Literal["send"]
    track: TrackRef
    index: Annotated[int, Field(ge=0, le=SEND_WINDOW - 1)]
    name: Name


class SidechainRef(Ref):
    TAG = "sidechain"
    kind: Literal["sidechain"]
    device: DeviceRef
    index: Index
    id: Nonempty
    modulatorId: Uuid = omitted()
    moduleId: Uuid = omitted()


class ModulatorRef(Ref):
    TAG = "modulator"
    kind: Literal["modulator"]
    device: OwnerDeviceRef
    id: Uuid
    name: Name


class GridModuleRef(Ref):
    TAG = "gridModule"
    kind: Literal["gridModule"]
    device: DeviceRef
    id: Uuid
    name: Name


class MarkerRef(Ref):
    TAG = "marker"
    kind: Literal["marker"]
    index: Index
    name: Name
    beat: Beats


class TransportRef(Ref):
    """The project's transport: it owns the tempo, time signature and key signature."""

    TAG = "transport"
    kind: Literal["transport"]


class DeviceParameterRef(Ref):
    TAG = "parameter:device"
    kind: Literal["parameter"]
    owner: DeviceRef
    id: Nonempty
    name: Name = omitted()


class RemoteParameterRef(Ref):
    TAG = "parameter:remotePage"
    kind: Literal["parameter"]
    owner: RemotePageRef
    id: Annotated[str, Field(pattern=CONTROL_ID)]
    name: Name = Field(description="The control's name, always compared: a remapped control is a different target.")


class ModulatorParameterRef(Ref):
    TAG = "parameter:modulator"
    kind: Literal["parameter"]
    owner: ModulatorRef
    id: Nonempty
    name: Name = omitted()


class GridParameterRef(Ref):
    TAG = "parameter:gridModule"
    kind: Literal["parameter"]
    owner: GridModuleRef
    id: Nonempty = Field(
        description="The parameter key: a key of the module's params in the grid.export spec (includeParams 'all' lists every one), or of grid.describe."
    )
    name: Name = omitted()


class TrackParameterRef(Ref):
    TAG = "parameter:track"
    kind: Literal["parameter"]
    owner: TrackRef
    id: Literal["volume", "pan"] | Annotated[str, Field(pattern=MIDI_ID)] = Field(
        description="volume, pan, or a MIDI automation lane: midi/<channel 1-16>/cc/<0-119>, midi/<channel>/pitchBend or midi/<channel>/pressure."
    )


class MixerParameterRef(TrackParameterRef):
    """A track's volume or pan: the track parameters a modulator maps and a Remote Controls slot holds."""

    id: Literal["volume", "pan"]


class SendParameterRef(Ref):
    TAG = "parameter:send"
    kind: Literal["parameter"]
    owner: SendRef
    id: Literal["level"] = Field(description="level: the send's level, as tracks.get reads it.")


class TransportParameterRef(Ref):
    TAG = "parameter:transport"
    kind: Literal["parameter"]
    owner: TransportRef
    id: Literal["tempo", "timeSignature", "rootKey", "scale"]


def _get(value: Any, key: str) -> Any:
    return value.get(key) if isinstance(value, Mapping) else getattr(value, key, None)


def tag(value: Any) -> str | None:
    """The variant tag: the kind, refined by the field or owner kind that tells a kind's variants apart."""
    kind = _get(value, "kind")
    if kind == "clip":
        return "clip:launcher" if _get(value, "slot") is not None else "clip:arranger"
    if kind == "device":
        if _get(value, "role") is not None:
            return "device:controls"
        return "device:chain" if _get(value, "chain") is not None else "device:track"
    if kind == "parameter":
        return f"parameter:{_get(_get(value, 'owner'), 'kind')}"
    return kind if isinstance(kind, str) else None


PARAMETER_VARIANTS: dict[str, type[Ref]] = {
    "device": DeviceParameterRef,
    "remotePage": RemoteParameterRef,
    "modulator": ModulatorParameterRef,
    "gridModule": GridParameterRef,
    "track": TrackParameterRef,
    "transport": TransportParameterRef,
    "send": SendParameterRef,
}


def _scope(what: str, **next: str) -> WrapValidator:
    """Turns a parameter owner the union does not accept into unsupported_scope, naming the method that takes it."""

    def check(value: Any, handler: ValidatorFunctionWrapHandler) -> Any:
        try:
            return handler(value)
        except ValidationError as error:
            owner = _get(_get(value, "owner"), "kind")
            first = error.errors()[0]
            if owner not in PARAMETER_VARIANTS or first["type"] != "union_tag_invalid" or first["loc"] != ():
                raise
            use = f"; use {next[owner]}" if owner in next else ""
            raise ReasonError(
                "unsupported_scope", f"{what} does not take a parameter owned by a {owner}{use}", next.get(owner)
            ) from error

    return WrapValidator(check)


def _root_owner_scope(what: str) -> WrapValidator:
    def check(value: Any, handler: ValidatorFunctionWrapHandler) -> Any:
        try:
            return handler(value)
        except ValidationError as error:
            first = error.errors()[0]
            if tag(value) != ChainDeviceRef.TAG or first["type"] != "union_tag_invalid" or first["loc"] != ():
                raise
            raise ReasonError(
                "unsupported_scope",
                f"{what} does not support a device inside a chain; add the modulator to the parent root device and map it to the chain device's parameter",
            ) from error

    return WrapValidator(check)


_TRACK_DEVICE = Annotated[TrackDeviceRef, Tag(TrackDeviceRef.TAG)]
_CHAIN_DEVICE = Annotated[ChainDeviceRef, Tag(ChainDeviceRef.TAG)]
_CONTROLS = Annotated[TrackControlsRef, Tag(TrackControlsRef.TAG)]
_LAUNCHER_CLIP = Annotated[LauncherClipRef, Tag(LauncherClipRef.TAG)]
_ARRANGER_CLIP = Annotated[ArrangerClipRef, Tag(ArrangerClipRef.TAG)]
_DEVICE_PARAMETER = Annotated[DeviceParameterRef, Tag(DeviceParameterRef.TAG)]
_REMOTE_PARAMETER = Annotated[RemoteParameterRef, Tag(RemoteParameterRef.TAG)]
_MODULATOR_PARAMETER = Annotated[ModulatorParameterRef, Tag(ModulatorParameterRef.TAG)]
_GRID_PARAMETER = Annotated[GridParameterRef, Tag(GridParameterRef.TAG)]
_TRACK_PARAMETER = Annotated[TrackParameterRef, Tag(TrackParameterRef.TAG)]
_TRANSPORT_PARAMETER = Annotated[TransportParameterRef, Tag(TransportParameterRef.TAG)]
_SEND_PARAMETER = Annotated[SendParameterRef, Tag(SendParameterRef.TAG)]
_MIXER_PARAMETER = Annotated[MixerParameterRef, Tag(MixerParameterRef.TAG)]

DeviceRef = Annotated[_TRACK_DEVICE | _CHAIN_DEVICE, Discriminator(tag)]
OwnerDeviceRef = Annotated[_TRACK_DEVICE | _CHAIN_DEVICE | _CONTROLS, Discriminator(tag)]
ModulatorInsertTargetRef = Annotated[
    _TRACK_DEVICE | _CONTROLS, Discriminator(tag), _root_owner_scope("modulators.insert")
]
ClipRef = Annotated[_LAUNCHER_CLIP | _ARRANGER_CLIP, Discriminator(tag)]
ParameterRef = Annotated[
    _DEVICE_PARAMETER
    | _REMOTE_PARAMETER
    | _MODULATOR_PARAMETER
    | _GRID_PARAMETER
    | _TRACK_PARAMETER
    | _TRANSPORT_PARAMETER
    | _SEND_PARAMETER,
    Discriminator(tag),
]
AnyRef = Annotated[
    Annotated[TrackRef, Tag(TrackRef.TAG)]
    | Annotated[SceneRef, Tag(SceneRef.TAG)]
    | Annotated[SlotRef, Tag(SlotRef.TAG)]
    | _LAUNCHER_CLIP
    | _ARRANGER_CLIP
    | _TRACK_DEVICE
    | _CHAIN_DEVICE
    | _CONTROLS
    | Annotated[ChainRef, Tag(ChainRef.TAG)]
    | _DEVICE_PARAMETER
    | _REMOTE_PARAMETER
    | _MODULATOR_PARAMETER
    | _GRID_PARAMETER
    | _TRACK_PARAMETER
    | _TRANSPORT_PARAMETER
    | _SEND_PARAMETER
    | Annotated[RemotePageRef, Tag(RemotePageRef.TAG)]
    | Annotated[SendRef, Tag(SendRef.TAG)]
    | Annotated[SidechainRef, Tag(SidechainRef.TAG)]
    | Annotated[ModulatorRef, Tag(ModulatorRef.TAG)]
    | Annotated[GridModuleRef, Tag(GridModuleRef.TAG)]
    | Annotated[MarkerRef, Tag(MarkerRef.TAG)]
    | Annotated[TransportRef, Tag(TransportRef.TAG)],
    Discriminator(tag),
]

# The owner matrix: each method's parameter ref accepts only the owners in its union.
SetParameterRef = Annotated[
    _DEVICE_PARAMETER | _REMOTE_PARAMETER | _MODULATOR_PARAMETER,
    Discriminator(tag),
    _scope(
        "parameters.set",
        gridModule="grid.apply",
        track="tracks.set",
        transport="transport.set",
        send="tracks.sends.set",
    ),
]
AutomationParameterRef = Annotated[
    _TRACK_PARAMETER | _GRID_PARAMETER | _DEVICE_PARAMETER | _TRANSPORT_PARAMETER | _SEND_PARAMETER,
    Discriminator(tag),
    _scope("automation.points", remotePage="parameters.list"),
]
MappingParameterRef = Annotated[
    _GRID_PARAMETER | _MODULATOR_PARAMETER | _DEVICE_PARAMETER | _REMOTE_PARAMETER | _MIXER_PARAMETER,
    Discriminator(tag),
    _scope("modulators.map/unmap"),
]
RemoteSlotParameterRef = Annotated[
    _GRID_PARAMETER | _DEVICE_PARAMETER | _MIXER_PARAMETER, Discriminator(tag), _scope("devices.remote.define")
]

FORWARD: tuple[type[Ref], ...] = (
    *PARAMETER_VARIANTS.values(),
    TrackDeviceRef,
    ChainDeviceRef,
    ChainRef,
    RemotePageRef,
    ModulatorRef,
)
for _model in FORWARD:
    _model.model_rebuild()


READS: dict[str, str] = {
    "track": "tracks.list",
    "scene": "scenes.list",
    "slot": "launcher.list",
    "clip:launcher": "launcher.list",
    "clip:arranger": "arranger.list",
    "device:track": "devices.list",
    "device:chain": "devices.list",
    "device:controls": "tracks.get",
    "chain": "chains.list",
    "parameter:device": "parameters.list",
    "parameter:remotePage": "devices.remote.get",
    "parameter:modulator": "modulators.get",
    "parameter:gridModule": "grid.export",
    "parameter:track": "tracks.get",
    "parameter:transport": "automation.points.get",
    "parameter:send": "tracks.get",
    "remotePage": "devices.remote.get",
    "send": "tracks.get",
    "sidechain": "devices.sidechain.get",
    "modulator": "modulators.list",
    "gridModule": "grid.export",
    "marker": "markers.list",
    "transport": "transport.get",
}
"""By variant tag, the read that returns refs of that variant: the next step after target_not_found."""


def bundle_refs() -> dict[str, Any]:
    """Field roles by kind, the read per variant, the parameter owner kinds and the JSON Schema of any ref."""
    return {
        "roles": {
            kind: {"locate": list(r.locate), "compared": list(r.compared), "targetOnly": list(r.targetOnly)}
            for kind, r in ROLES.items()
        },
        "reads": READS,
        "parameterOwners": list(PARAMETER_VARIANTS),
        "schema": TypeAdapter(AnyRef).json_schema(),
    }

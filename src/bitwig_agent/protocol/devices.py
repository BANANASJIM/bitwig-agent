from __future__ import annotations

import re
from typing import Any, Literal, Self

from pydantic import Field, model_validator

from bitwig_agent.protocol.annotations import EDIT
from bitwig_agent.protocol.base import (
    NOT_RECORDING,
    PROJECT_READY,
    TRACK,
    Nonempty,
    OnlyTrue,
    StatusArgs,
    StrictModel,
    ToolSpec,
    UnitValue,
    long_timeout,
    omitted,
    validate_local_path,
)
from bitwig_agent.protocol.limits import LONG_DEFAULT_TIMEOUT_MS
from bitwig_agent.protocol.parameters import InitialParams, check_host_value
from bitwig_agent.protocol.positions import DeviceParent, DevicePosition
from bitwig_agent.protocol.refs import ChainRef, DeviceRef, OwnerDeviceRef
from bitwig_agent.protocol.values import Expect, Normalized

REMOTE_PAGE_INDEX_MAX = 4095


class DevicesListArgs(StatusArgs):
    target: DeviceParent = Field(description="The track whose root devices, or the chain whose devices, to list.")
    presetNames: bool = omitted(
        description="Add presetName to each row: the preset the device was loaded from, null when none. Read "
        "natively (Bitwig versions in status supportedBitwig), one read per device in one pass on the document thread; "
        "the root rows then wait for that pass."
    )


class ChainsListArgs(StatusArgs):
    target: DeviceRef = Field(
        description="A device that has chains (Instrument Layer, FX Layer, Selectors, Drum Machine, Multiband FX-2/FX-3, Mid-Side/Stereo Split, Chain, or devices with FX slots)."
    )


class ChainExpect(Expect):
    volume: UnitValue = omitted()
    pan: UnitValue = omitted()
    mute: bool = omitted()
    solo: bool = omitted()
    active: bool = omitted()


class ChainSetArgs(StatusArgs):
    target: ChainRef = Field(description="The chain ref chains.list returned.")
    volume: Normalized = omitted(
        description='Chain fader: the normalized 0..1 value chains.list returned, or {display: "-6 dB"}.'
    )
    pan: Normalized = omitted(description='Chain pan: normalized 0..1 where 0.5 is centre, or {display: "-25 %"}.')
    mute: bool = omitted()
    solo: bool = omitted(description="Solo this chain alone; the other chains keep their solo state.")
    active: OnlyTrue = omitted(description="Make this the active chain of its Selector.")
    expect: ChainExpect = omitted(description="Current bare values a write requires; a mismatch writes nothing.")

    @model_validator(mode="after")
    def require_change(self) -> Self:
        if not self.model_fields_set - {"timeoutMs", "target", "expect"}:
            raise ValueError("chains.set requires at least one changed field")
        return self


def _is_file_insert(data: Any) -> bool:
    if not isinstance(data, dict):
        return False
    insert = data.get("insert")
    return isinstance(insert, dict) and insert.get("kind") == "file"


def _with_long_default(data: Any, needs_long: bool) -> Any:
    if isinstance(data, dict) and needs_long and "timeoutMs" not in data:
        return {**data, "timeoutMs": LONG_DEFAULT_TIMEOUT_MS}
    return data


class ChainInsertArgs(StatusArgs):
    timeoutMs: int = long_timeout()
    to: DeviceRef = Field(description="Instrument Layer, FX Layer, an Instrument or FX Selector, or a Drum Machine.")
    pad: int = omitted(
        ge=0, le=127, description="Drum Machine only (required there): the MIDI pitch of the pad, 36 is C1."
    )


class DevicesCatalogArgs(StatusArgs):
    query: Nonempty = omitted(
        description="Case-insensitive substring of a device's or plug-in's name, vendor or category."
    )
    category: Nonempty = omitted(
        description="Only rows of this category (case-insensitive, exact), e.g. Drum or Synth."
    )


class DevicesCatalogParametersArgs(DevicesCatalogArgs):
    parameters: bool = omitted(
        description="Add parameters, the parameter names of each factory device whose names were measured on the connected Bitwig version, so devices.insert {params} and parameters.set can use them before anything is inserted."
    )


class DeviceTargetArgs(StatusArgs):
    target: DeviceRef


class DeviceSetArgs(DeviceTargetArgs):
    enabled: bool


def validate_insertion(model: Any) -> None:
    if model.kind == "file":
        if "id" in model.model_fields_set or "path" not in model.model_fields_set:
            raise ValueError("file insertion requires path and forbids id")
        validate_local_path(model.path)
    else:
        if "path" in model.model_fields_set or "id" not in model.model_fields_set:
            raise ValueError("plug-in insertion requires id and forbids path")
        if model.kind == "bitwig" and not re.fullmatch(
            r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", model.id
        ):
            raise ValueError("bitwig id must be a canonical UUID")
        if model.kind == "vst2" and (
            not re.fullmatch(r"-?(0|[1-9][0-9]{0,9})", model.id) or not -(2**31) <= int(model.id) < 2**31
        ):
            raise ValueError("vst2 id must be a signed int32 decimal string")
        if model.kind == "vst3" and not re.fullmatch(r"[0-9a-fA-F]{32}", model.id):
            raise ValueError("vst3 id must be 32 hexadecimal characters")
        if model.kind == "clap" and not re.fullmatch(r"[!-~]{1,256}", model.id):
            raise ValueError("clap id must be 1..256 printable non-whitespace ASCII characters")


class Insert(StrictModel):
    """What to insert, exactly as presets.search and devices.catalog report it in insert."""

    kind: Literal["bitwig", "vst2", "vst3", "clap", "file"]
    id: Nonempty = omitted()
    path: Nonempty = omitted()

    @model_validator(mode="after")
    def validate_identifier(self) -> Self:
        validate_insertion(self)
        return self


class ChainInsertFillArgs(ChainInsertArgs):
    insert: Insert = omitted(
        description="Fills the new chain: the insert object of a presets.search or devices.catalog row, or {kind: file, path} of an audio file (a drum pad's sample)."
    )

    @model_validator(mode="before")
    @classmethod
    def file_insert_waits_longer(cls, data: Any) -> Any:
        return _with_long_default(data, _is_file_insert(data))


POSITION = '"start", "end" (default) or {before: deviceRef} / {after: deviceRef} of a device in the destination.'


class DeviceInsertArgs(StatusArgs):
    timeoutMs: int = long_timeout()
    to: DeviceParent = Field(description="The track or chain to insert into.")
    position: DevicePosition = omitted(description=POSITION)
    insert: Insert = Field(description="The insert object of a presets.search or devices.catalog row, unchanged.")

    @model_validator(mode="before")
    @classmethod
    def file_insert_waits_longer(cls, data: Any) -> Any:
        return _with_long_default(data, _is_file_insert(data))


PARAMS = 'Initial values by parameter name or ref id (as parameters.list names them, or the id of its ref; devices.catalog {parameters: true} lists a factory device\'s names before inserting): the bare normalized 0..1 value or {display: "800 Hz"}, set with parameters.set right after the insert.'


class DeviceInsertParamsArgs(DeviceInsertArgs):
    params: InitialParams = omitted(description=PARAMS)

    @model_validator(mode="before")
    @classmethod
    def configured_insert_waits_longer(cls, data: Any) -> Any:
        return _with_long_default(data, _is_file_insert(data) or (isinstance(data, dict) and bool(data.get("params"))))

    @model_validator(mode="after")
    def validate_params(self) -> Self:
        for name, value in (self.params or {}).items():
            try:
                check_host_value(value)
            except ValueError as exc:
                raise ValueError(f"params.{name}: {exc}") from None
        return self


class DeviceMoveArgs(DeviceTargetArgs):
    to: DeviceParent = omitted(description="The device's own track or chain; omitted keeps it there.")
    position: DevicePosition = Field(description=POSITION.replace(" (default)", ""))


class DeviceDuplicateArgs(DeviceTargetArgs):
    to: DeviceParent = omitted(
        description="Where the copy goes: a track or a chain ref; omitted keeps it in the device's own track or chain."
    )
    position: DevicePosition = omitted(
        description='"start", "end" or {before: deviceRef} / {after: deviceRef} of a device in the destination; omitted is right after the device in its own chain, else the end.'
    )


class DeviceReplaceArgs(DeviceTargetArgs):
    timeoutMs: int = long_timeout()
    insert: Insert = Field(
        description="What to load in the device's place: the insert object of a presets.search or devices.catalog row, unchanged."
    )

    @model_validator(mode="before")
    @classmethod
    def file_replace_waits_longer(cls, data: Any) -> Any:
        return _with_long_default(data, _is_file_insert(data))


class RemoteGetArgs(StatusArgs):
    target: OwnerDeviceRef
    page: int = omitted(
        ge=0, le=REMOTE_PAGE_INDEX_MAX, description="Remote Controls page index; default the extension's current page."
    )


DEVICE_REF_EXAMPLE: dict[str, Any] = {
    "kind": "device",
    "track": {"kind": "track", "id": TRACK, "name": "Lead"},
    "index": 0,
    "name": "Poly Grid",
}
DEVICE_REF = DEVICE_REF_EXAMPLE
TRACK_REF = DEVICE_REF_EXAMPLE["track"]
CHAIN_REF = {
    "kind": "chain",
    "device": {**DEVICE_REF, "index": 1, "name": "Instrument Layer"},
    "id": "abcdef01-2345-6789-abcd-0123456789ab",
    "name": "Pad",
}

DEVICES_LIST_DESCRIPTION = "List the devices of a track (root chain, up to 16 observed) or of one chain (all of its devices, read natively), without changing selection. Each row has the device ref that every device method takes back, plus name, type and enabled (bypass state); window says how many there are. Also returns target and scope (top_level for a track, chain for a chain); a chain lists all its devices (up to 256 rows), but a device ref carries index 0..15, so no ref for a chain device past the 16th passes validation. presetNames needs the native binding (native_unavailable without it). For the first 16 devices of a chain (index 0..15), a device ref inside a chain works like a root device ref in every device method (parameters.list/set, devices.get/set/select/insert/delete/move). A track outside the window is rejected."
DEVICES_GET_DESCRIPTION = "Read one device without selecting it: ref, name, type, enabled and whether it has Remote Controls. target is a device ref from devices.list (a root device or a device inside a chain)."
CHAINS_LIST_DESCRIPTION = "List every chain of a device that has them (Instrument Layer, FX Layer, the Selectors, Drum Machine pads that have a chain, even an empty one, and named slot chains such as Multiband FX-2/FX-3 bands, Mid-Side/Stereo Split, Chain, and device FX slots; also a chain-bearing device inside a chain): each row has the chain ref, its name, its device count and its mixer strip: volume and pan {value 0..1, display}, mute, solo and, on a Selector's chains, active. A Drum Machine pad's chain also has pad, the pad's MIDI pitch (36 is C1). Chains are read natively on each request, so a device inside a chain stays addressable after inserts, deletes and moves. A chain ref follows its chain's UUID, so it survives reordering and renaming but not a Bitwig restart: Bitwig assigns new chain UUIDs then (an old ref is target_not_found), so re-read chains.list. Loading a preset onto the device keeps the UUIDs, so an older ref then names the new content. List a chain's devices with devices.list {target: chain}. Returns target, scope one_chain_hop, a window and rows {ref, name, channelIndex, pad?, readiness, deviceCount, window, volume, pan, mute, solo, active?} (up to 256 chains); volume, pan, mute and solo are null when the chain has no mixer (slot chains have no mixer, so chains.set and chains.insert return unsupported_scope); active is present only on a Selector's chains and is true on the one it plays; pad is found natively by pad pitch, the lookup chains.insert uses. A pad without a chain is not listed; an empty pad chain made by chains.insert is, with deviceCount 0. The strip fields use newer bindings: a host without them still lists chains, without strip fields and with stripsUnavailable saying why. Each request walks the native document (host_mismatch or native_unavailable otherwise) from the verified root device; the chain name is compared only when the chain itself is the target; a device without layers, slot chains or drum pads is unsupported_scope. A chain ref from another session is stale/target_not_found (next chains.list)."
CHAINS_SET_DESCRIPTION = "Set only the given fields of one chain by its chains.list ref: volume and pan (the 0..1 value chains.list returned, or {display}: found by bisection on the host's own text while the transport is stopped, several fader moves), mute, solo (this chain only), active true (make it its Selector's active chain). Solo is not an Undo step in Bitwig: reverse it with solo false. All fields are read, compared, written and read back in one native pass. Returns ref, the worst field outcome and a per-field outcome. expect compares bare current values first. A chain without a mixer, or active on a chain whose device is not a Selector, is unsupported_scope, and a parameter Bitwig will not let be written now is invalid_target, both before anything is written. Every given field is checked for presence and every {display} fader for writability before the first probe; a bare fader that differs is checked for writability before the first write. Per-field result {requested, observed?, outcome, reason?, verification? native_readback}; a field already at its value is already_matched and not written; a field that reads back differently is unknown/readback_mismatch, and a solo write that changes another chain's solo too reads back as unknown. expect mismatch is target_changed with the differing values, nothing written. A display bisection is reported in displayWrite; an unreachable display puts the fields solved before it back and reports not_applied (unknown when the restore is not confirmed). Undo: volume, pan and mute written together are one step, active is one step. Never retry unknown."
CHAINS_INSERT_DESCRIPTION = "Add one empty chain (any other device is unsupported_scope; pad is refused on anything but a Drum Machine): to is an Instrument Layer, FX Layer or Selector (the chain is appended, named by Bitwig) or a Drum Machine with pad, the MIDI pitch of the pad to give a chain (a pad that has one is already_matched with its ref). Bitwig's own Add Nested Device Chain or Create empty chain operation, one Undo step; verified by the device's chains before and after. Returns the new chain's ref (put devices in it with devices.insert {to: ref}, chains.set), parent, pad (Drum Machine), beforeCount and afterCount, verification native_readback (exactly one new chain, the others unchanged and in order); otherwise unknown with not_observed (no change in time) or readback_mismatch (the chains changed another way) and ref null: read chains.list before another edit. An already_matched pad takes no Undo step. Never retry unknown: read chains.list."
CHAINS_INSERT_FILL = " insert {kind, id|path} fills the new chain in the same call: devices.insert {to: the new chain, insert} runs right after it (an audio file gives the pad a Sampler holding it), a second Undo step; entries has one step each (chain, fill); the outcome is the worse entry and the top-level ref is the chain's (once filled, as read with the device, since Bitwig renames the chain after the file); the new device is in the fill entry. For an already_matched pad the fill entry is not_applied/target_exists. A chain that already existed (already_matched) is not filled: put devices into it with devices.insert {to: ref}. Once the chain applied the result keeps its ref and, if the fill did not apply, next: finish with devices.insert on that ref, never repeat chains.insert (an unknown fill: inspect with devices.list first)."
DEVICES_SET_DESCRIPTION = "Enable or bypass one device: target is a device ref, enabled true or false. Result outcome applied or already_matched with the device ref. The device name is read-only in the public API."
DEVICES_SELECT_DESCRIPTION = (
    "Select this device (a root device or one inside a chain) in the host UI; unlike reads, this intentionally changes "
    "selection. Where the host has a name table it is selected natively on its track's device selection, as "
    "Bitwig's own selectInEditor does, and read back: applied (native_readback) once the selection holds the device, "
    "already_matched with nothing sent when it already did, unknown/not_observed otherwise (inspect, never retry "
    "blindly). Without one, a root device is selected through the API: outcome sent, not read back. "
    "The selection is read from the native model, never from the cached selected flag; a failure after dispatch is unknown. "
    "While a launcher cursor operation (clips.insert/import, notes.* without the native note binding) runs it fails fast with busy."
)
DEVICES_CATALOG_DESCRIPTION = "List installed Bitwig factory device files (about 150: name, category, description; insert {kind: file, path} from the host's installationRoot, texts from Bitwig's own resources) and the VST2, VST3 and CLAP plug-ins of Bitwig's last scan (name, vendor, category, format; insert {kind: vst2|vst3|clap, id}), read from Bitwig's plug-in caches on every call. query (substring of name, vendor or category) and category (exact) narrow the list. Pass a row's insert to devices.insert unchanged. A plug-in file whose scan failed is listed with scanError and path and has no insert. This does not start a rescan. kind=bitwig UUIDs are not discoverable here (bitwigIdAvailable=false). On macOS the cache directory is ~/Library/Caches/Bitwig. VST files match the host JVM architecture and CLAP uses a shared filename. VST3 and CLAP cache reads were checked on Apple Silicon with Bitwig 6.1.10. VST2 and plug-in insertion on macOS remain unverified. Windows DPI-aware caches are skipped. A header version mismatch or incomplete read adds no rows from that file and names it in pluginCacheUnreadable. A listing alone cannot confirm that a plug-in loads or produces sound. When the connected version has no measured table, parameters is absent and parametersUnavailable says so."
INSERT_CAUTION = "Insertion can load plug-ins or produce audio; observe before retrying."
DEVICES_CATALOG_PARAMETERS_DESCRIPTION = (
    DEVICES_CATALOG_DESCRIPTION
    + " parameters true adds parameters, the names parameters.list gives the device once inserted (the names devices.insert {params} takes), to each factory row whose names were measured on the connected Bitwig version (measured with the toolkit's own insert and parameters.list on that version; a row without parameters has no measured names, and plug-in rows never have them)."
)
DEVICES_INSERT_DESCRIPTION = "Insert a native device, plug-in or preset into a track's device chain or into a device's chain (a layer, selector, drum pad or slot chain). to is the track ref or chain ref; position is start, end (default), {before: deviceRef} or {after: deviceRef} of a device in it (indexes are not accepted). insert is {kind, id|path}, the insert object of a presets.search or devices.catalog row passed unchanged: kind=bitwig requires a canonical UUID id; vst2 a signed int32 decimal id; vst3 32 hex digits; clap printable ASCII; kind=file an absolute normalized path instead of id (a .bwdevice, a .bwpreset, or an audio file: Bitwig loads it into a new Sampler, as when a sample is dropped on the chain, and may rename an empty or auto-named track or chain after the file). The result has the new device's ref (inserted) and verification api_readback (the count grew by one, the devices before the point are unchanged and those after it shifted) or, in a chain inside a device, native_readback (the new device object is at the point and everything else kept its order). It does not prove the requested native UUID: inspect requestedIdentifierVerified. A position anchor in another parent is refused as an invalid request. In a chain inside a device an id or path the host does not know is invalid_target before anything is sent. The result adds parent and inserted (that slot name and type, null if not identified; ref absent then). A root chain longer than 16 devices is outside_window. Insertion can load plug-ins or produce audio; observe before retrying."
DEVICES_INSERT_PARAMS_DESCRIPTION = (
    DEVICES_INSERT_DESCRIPTION.removesuffix(INSERT_CAUTION)
    + "params {name: value} sets initial values on the new device in the same call (parameters.list names, parameters.set values); entries has one step each; once the insert applied the result has created:true and its ref, and parameters lists each key's {name, outcome, requested, ref, observed, final, restored, reason}; a failed step makes the top-level outcome not_applied or unknown (the worst entry) while created stays true, and next retries only those keys with parameters.set, never the insert. A display write that missed is put back to the value the parameter had before it (the new device's own default): restored:true, final that value. "
    + "With params, a name that a measured factory .bwdevice (devices.catalog parameters) does not have is refused before the insert: invalid_params/unknown_name with the names it has; for any other device the names resolve after the insert, and one no parameter answers to leaves the device inserted with its ref and a next (the top-level outcome is then the worst entry, not_applied, with created:true). "
    + INSERT_CAUTION
)
DEVICES_DELETE_DESCRIPTION = "Delete one device (Device.deleteObject): target is a device ref from devices.list. Needs no recording or automation write. Returns the deleted device, the chain before and after, and verification api_readback (the count dropped by one and the devices after it shifted) or native_readback inside a device; an unknown outcome (not_observed, readback_mismatch) means read devices.list before another edit. One Undo step; never retry. In a track chain the complete 16-device window is needed (a longer chain is outside_window); a chain inside a device has no window limit. The result reports deleted, beforeCount, afterCount, before and after."
DEVICES_MOVE_DESCRIPTION = "Move one device within its chain: target is a device ref, position start|end|{before: deviceRef}|{after: deviceRef} (required); to, when given, is the device's own track or chain ref (moving to another parent is not supported yet). A device already at that position is already_matched (the result is ref only). Verified by the arrangement of the whole chain: observed names/types in a track's chain, where devices with identical name and type cannot prove a move (outcome unknown, readback_mismatch); device objects in a chain inside a device. Same safety and no-retry rules as devices.delete. Another to is unsupported_scope. The result reports moved {deviceIndex, name, type, toIndex} and the moved device new ref, with verification api_readback or native_readback; in a track's chain a move among identical devices dispatches once and stays unknown. Inspect devices.list for new refs and use parameters.list to compare any settings recorded before the move. Identical settings cannot prove order. A longer root chain than 16 devices is outside_window."
DEVICES_DUPLICATE_DESCRIPTION = "Copy one device (its settings, preset and inner chains) right after itself, or with to and position into another track or chain, Bitwig's own copy (Copy and Paste of the device, one Undo step): target is a device ref from devices.list, a root device or a device inside a chain. to is a track ref or a chain ref (chains.list); position is start, end, {before: deviceRef} or {after: deviceRef} of a device there (omitted: right after the source in its own chain, else the end). A root device copied onto a track's chain is verified by the observed chain (api_readback): the count grew by one, the devices before the point are unchanged, a device with the source's name and type is at the point and the rest shifted; it needs the destination's whole chain inside the 16-device window. A copy into a chain, or of a device inside a chain, is done and verified natively (native_readback): one new device object at the point and every other device of that chain in its order. A device inside a chain cannot yet be copied onto a track's own chain (unsupported_scope). Returns ref of the copy, source, inserted, before and after. Needs recording/automation write off. Never retry unknown: read devices.list. On a track's chain the copy needs a free slot, and a device of another name and type at the point is not taken for the copy (unknown/not_observed). Inside a chain the result also has parent; requestedIdentifierVerified is not reported."
DEVICES_REPLACE_DESCRIPTION = "Replace one device in place with a preset, device or plug-in (Bitwig's own replace, Device.replaceDeviceInsertionPoint). The target is a device ref from devices.list, a root device or a device inside a chain; insert {kind, id|path} is the insert object of a presets.search or devices.catalog row (a .bwpreset loads that preset in the device's place; an audio file loads a fresh Sampler holding it, which is how a Sampler gets another sample: its settings are reset). On a track's chain it is verified by the observed chain (api_readback): the count is unchanged, every other device is unchanged and the device at the target's index shows the request: another type, other Remote Controls page names, or another name (for a .bwpreset or .bwdevice, the file's name without extension, which Bitwig shows for a loaded preset); a replacement that changes none of these is not observable (outcome unknown, not_observed: check the sound or devices.list, never retry). There a Sampler replaced by an audio file stays a Sampler with the same pages, and the API does not expose the loaded sample, so that case is always unknown (not_observed): confirm by ear or audio.capture. Inside a chain the replacement is done and verified natively (native_readback): a new device object stands at the target's index and every other device of the chain is unchanged (which also covers a Sampler replaced by an audio file), or, for a preset of the device itself, which Bitwig loads into the same device, the device's preset name becomes the file's name. Returns ref of the new device, replaced (what was there) and requestedIdentifierVerified false. Needs recording/automation write off and, on a track's chain, the whole chain inside the 16-device window. One Undo step. Loading can start plug-ins or change the sound. A preset of the device itself loads into the same device object, proven by the device preset name changing to the file name without extension, so loading the preset the device already shows is unknown/not_observed. Inside a chain the result also has parent; on a track's chain it has none."
DEVICES_REMOTE_GET_DESCRIPTION = "Read one device's Remote Controls: the page list (remotePage refs) and the controls of one page, each with the parameter ref, name and bare value. page is the page index; omitted reads the extension's own current page, not the GUI's; a page past the page count is target_not_found. Pass a control's ref to parameters.set; a control remapped to another name is stale. target may be a track's Track Controls ({kind device, track, role controls}; master: project): its own pages only (not its modulators' pages), or a device inside a chain: read natively, page default 0, each control with the parameter it maps (a ref when it is the device's own or a window root device's parameter); their controls cannot be written by ref (write the parameter one maps). A control whose parameter is the device's own, a window track's volume or pan, or a window root device's parameter maps to that parameter's ref; any other (a device inside a chain, a track or device outside the window) maps to {location: external}."


SPECS: dict[str, ToolSpec] = {
    "devices.list": ToolSpec(
        DevicesListArgs, DEVICES_LIST_DESCRIPTION, True, examples=({"target": TRACK_REF},), records="devices"
    ),
    "devices.get": ToolSpec(DeviceTargetArgs, DEVICES_GET_DESCRIPTION, True, examples=({"target": DEVICE_REF},)),
    "chains.list": ToolSpec(
        ChainsListArgs,
        CHAINS_LIST_DESCRIPTION,
        True,
        examples=({"target": CHAIN_REF["device"]},),
        records="chains",
    ),
    "chains.set": ToolSpec(
        ChainSetArgs,
        CHAINS_SET_DESCRIPTION,
        False,
        examples=(
            {"target": CHAIN_REF, "volume": {"display": "-6 dB"}, "pan": 0.4},
            {"target": CHAIN_REF, "mute": True, "expect": {"mute": False}},
            {"target": CHAIN_REF, "active": True},
        ),
    ),
    "chains.insert": ToolSpec(
        ChainInsertFillArgs,
        CHAINS_INSERT_DESCRIPTION + CHAINS_INSERT_FILL,
        False,
        examples=(
            {"to": CHAIN_REF["device"]},
            {"to": {**DEVICE_REF, "name": "Drum Machine"}, "pad": 36},
            {
                "to": {**DEVICE_REF, "name": "Drum Machine"},
                "pad": 38,
                "insert": {"kind": "file", "path": "/samples/Snare.wav"},
            },
        ),
        requires=PROJECT_READY + NOT_RECORDING,
        wire=ChainInsertArgs,
        wire_description=CHAINS_INSERT_DESCRIPTION,
    ),
    "devices.set": ToolSpec(
        DeviceSetArgs, DEVICES_SET_DESCRIPTION, False, examples=({"target": DEVICE_REF, "enabled": False},)
    ),
    "devices.select": ToolSpec(
        DeviceTargetArgs,
        DEVICES_SELECT_DESCRIPTION,
        False,
        examples=({"target": DEVICE_REF},),
    ),
    "devices.catalog": ToolSpec(
        DevicesCatalogParametersArgs,
        DEVICES_CATALOG_PARAMETERS_DESCRIPTION,
        True,
        examples=({"query": "delay"}, {"category": "Drum"}, {"query": "tool", "parameters": True}),
        records="devices",
        wire=DevicesCatalogArgs,
        wire_description=DEVICES_CATALOG_DESCRIPTION,
    ),
    "devices.insert": ToolSpec(
        DeviceInsertParamsArgs,
        DEVICES_INSERT_PARAMS_DESCRIPTION,
        False,
        examples=(
            {"to": TRACK_REF, "insert": {"kind": "clap", "id": "org.example.synth"}},
            {
                "to": TRACK_REF,
                "position": {"after": {**DEVICE_REF, "index": 1, "name": "EQ-5"}},
                "insert": {"kind": "file", "path": "/presets/Warm Pad.bwpreset"},
            },
            {"to": CHAIN_REF, "position": "start", "insert": {"kind": "clap", "id": "org.example.effect"}},
            {
                "to": TRACK_REF,
                "insert": {"kind": "file", "path": "/devices/Filter.bwdevice"},
                "params": {"Frequency": {"display": "800 Hz"}, "Resonance": 0.3},
            },
        ),
        requires=PROJECT_READY + NOT_RECORDING,
        wire=DeviceInsertArgs,
        wire_description=DEVICES_INSERT_DESCRIPTION,
    ),
    "devices.delete": ToolSpec(
        DeviceTargetArgs,
        DEVICES_DELETE_DESCRIPTION,
        False,
        examples=({"target": DEVICE_REF},),
        requires=PROJECT_READY + NOT_RECORDING,
    ),
    "devices.move": ToolSpec(
        DeviceMoveArgs,
        DEVICES_MOVE_DESCRIPTION,
        False,
        examples=({"target": {**DEVICE_REF, "index": 3, "name": "Comp"}, "position": "start"},),
        requires=PROJECT_READY + NOT_RECORDING,
    ),
    "devices.duplicate": ToolSpec(
        DeviceDuplicateArgs,
        DEVICES_DUPLICATE_DESCRIPTION,
        False,
        examples=(
            {"target": DEVICE_REF},
            {"target": DEVICE_REF, "to": CHAIN_REF, "position": "start"},
        ),
        requires=PROJECT_READY + NOT_RECORDING,
    ),
    "devices.replace": ToolSpec(
        DeviceReplaceArgs,
        DEVICES_REPLACE_DESCRIPTION,
        False,
        examples=(
            {"target": DEVICE_REF, "insert": {"kind": "file", "path": "/presets/Warm Pad.bwpreset"}},
            {"target": {**DEVICE_REF, "index": 1, "name": "EQ-5"}, "insert": {"kind": "clap", "id": "org.example.eq"}},
        ),
        requires=PROJECT_READY + NOT_RECORDING,
        annotations=EDIT,
    ),
    "devices.remote.get": ToolSpec(
        RemoteGetArgs, DEVICES_REMOTE_GET_DESCRIPTION, True, examples=({"target": DEVICE_REF, "page": 0},)
    ),
}

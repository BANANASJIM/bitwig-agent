from __future__ import annotations

from typing import Annotated, Any, Literal, Self

from pydantic import Field, model_validator

from bitwig_agent.protocol.annotations import ADD, REMOVE, SET
from bitwig_agent.protocol.base import (
    NOT_RECORDING,
    PROJECT_READY,
    STOPPED,
    Nonempty,
    StatusArgs,
    ToolSpec,
    UnitValue,
    long_timeout,
    omitted,
    validate_local_path,
)
from bitwig_agent.protocol.limits import LONG_DEFAULT_TIMEOUT_MS, LONG_TIMEOUT_MS, MIN_TIMEOUT_MS, TRACK_WINDOW
from bitwig_agent.protocol.positions import TrackPosition
from bitwig_agent.protocol.refs import SendRef, TrackRef
from bitwig_agent.protocol.values import Expect, Normalized

Color = Annotated[str, Field(pattern=r"^#[0-9a-fA-F]{6}$")]
EXAMPLE_TRACK = {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}
EXAMPLE_OTHER = {"kind": "track", "id": "12345678-1234-1234-1234-123456789abd", "name": "Bass"}
EXAMPLE_SEND = {"kind": "send", "track": EXAMPLE_TRACK, "index": 0, "name": "A-Reverb"}


class TrackArgs(StatusArgs):
    target: TrackRef


class TrackExpect(Expect):
    name: Nonempty = omitted()
    volume: UnitValue = omitted()
    pan: UnitValue = omitted()
    mute: bool = omitted()
    solo: bool = omitted()
    arm: bool = omitted()
    color: Color = omitted()
    activated: bool = omitted()
    monitorMode: Nonempty = omitted()
    crossFadeMode: Nonempty = omitted()
    groupExpanded: bool = omitted()


class TrackSetArgs(TrackArgs):
    name: Nonempty = omitted()
    volume: Normalized = omitted(
        description='Fader level: the normalized 0..1 value tracks.get returns, or {display: "-6 dB"} / {display: "-inf dB"}.'
    )
    pan: Normalized = omitted(
        description='Pan: normalized 0..1 where 0.5 is centre (the host shows "0.00 %") and 0 is hard left ("-100 %"); or {display: "-25 %"}.'
    )
    mute: bool = omitted()
    solo: bool = omitted()
    arm: bool = omitted(
        description="Record arm. Bitwig will not arm an audio or instrument track whose input is none (observed natively; hybrid tracks take the same check): arm true is then refused no_input before anything is written (set an input with tracks.routing.set)."
    )
    color: Color = omitted(description="Track color as #RRGGBB.")
    activated: bool = omitted(description="Track activated (false = deactivated, no processing).")
    monitorMode: Nonempty = omitted(description="Input monitoring: one of the options tracks.get returns.")
    crossFadeMode: Nonempty = omitted(description="Crossfader assignment: one of the options tracks.get returns.")
    groupExpanded: bool = omitted(
        description="Expand or collapse a group track in the UI (group tracks only; refused unsupported_scope on other tracks)."
    )
    expect: TrackExpect = omitted(description="Current bare values a write requires; a mismatch writes nothing.")

    @model_validator(mode="after")
    def require_change(self) -> Self:
        if not self.model_fields_set - {"timeoutMs", "target", "expect"}:
            raise ValueError("tracks.set requires at least one changed field")
        return self


class SendExpect(Expect):
    value: UnitValue = omitted()
    enabled: bool = omitted()
    mode: Nonempty = omitted()


class TrackSendSetArgs(StatusArgs):
    target: SendRef
    value: Normalized = omitted(description='Send level, normalized 0..1 or {display: "-12 dB"}.')
    enabled: bool = omitted(
        description="Turn the send on or off. A level write already turns it on (autoEnabled in the result)."
    )
    mode: Nonempty = omitted(description="Pre/post-fader tap: one of the mode options tracks.get returns for the send.")
    expect: SendExpect = omitted(description="Current bare values a write requires; a mismatch writes nothing.")

    @model_validator(mode="after")
    def validate_send(self) -> Self:
        if not self.model_fields_set & {"value", "enabled", "mode"}:
            raise ValueError("at least one of value, enabled or mode is required")
        return self


METERS_SETTLE_MS = 300
METERS_DEFAULT_WINDOW_MS = 500
METERS_MAX_WINDOW_MS = LONG_TIMEOUT_MS - METERS_SETTLE_MS


class MetersGetArgs(StatusArgs):
    targets: Literal["all"] | Annotated[list[TrackRef], Field(min_length=1, max_length=TRACK_WINDOW)] = Field(
        default="all",
        description=f'Track refs to meter (1..{TRACK_WINDOW}, distinct), or "all" (default) for every track currently in the track window.',
    )
    windowMs: int = Field(
        default=METERS_DEFAULT_WINDOW_MS,
        ge=50,
        le=METERS_MAX_WINDOW_MS,
        description=f"Sampling window in milliseconds (default {METERS_DEFAULT_WINDOW_MS}, 50..{METERS_MAX_WINDOW_MS}).",
    )
    timeoutMs: int = Field(default=LONG_TIMEOUT_MS, ge=MIN_TIMEOUT_MS, le=LONG_TIMEOUT_MS)

    @model_validator(mode="after")
    def unique_tracks(self) -> Self:
        if isinstance(self.targets, list) and len({track.id.lower() for track in self.targets}) != len(self.targets):
            raise ValueError("targets must be unique")
        return self


class TrackInsertArgs(StatusArgs):
    timeoutMs: int = long_timeout()
    type: Literal["audio", "instrument", "effect"] = omitted(description="Required unless file is given.")
    name: Nonempty = omitted(description="Required unless file is given.")
    file: Nonempty = omitted(
        description="An absolute normalized path of an audio file, instead of type and name: Bitwig makes an instrument track named after the file with a Sampler holding it."
    )
    position: TrackPosition = omitted(
        description='"start", "end" (default) or {before: trackRef} / {after: trackRef}. A top-level anchor puts the track at top level, in the same list: a main track for audio, instrument and file, an effect track for effect. An anchor inside a group puts an audio, instrument or file track into that group, next to the anchor.'
    )

    @model_validator(mode="before")
    @classmethod
    def file_insert_waits_longer(cls, data: Any) -> Any:
        if isinstance(data, dict) and data.get("file") and "timeoutMs" not in data:
            return {**data, "timeoutMs": LONG_DEFAULT_TIMEOUT_MS}
        return data

    @model_validator(mode="after")
    def validate_shape(self) -> Self:
        if self.file is not None:
            if self.type is not None or self.name is not None:
                raise ValueError("file makes the track and names it after the file: give type and name, or file alone")
            validate_local_path(self.file)
        elif self.type is None or self.name is None:
            raise ValueError("tracks.insert needs type and name, or file")
        return self


class TrackGroupArgs(StatusArgs):
    targets: Annotated[list[TrackRef], Field(min_length=1, max_length=TRACK_WINDOW)] = Field(
        description="Tracks to put into one new group, all with the same parent (top level or one group); not effect or master tracks."
    )
    name: Nonempty = omitted(description="Name of the new group; naming it is part of the same single Undo step.")

    @model_validator(mode="after")
    def validate_distinct(self) -> Self:
        if len({track.id.lower() for track in self.targets}) != len(self.targets):
            raise ValueError("targets must be distinct")
        return self


class TrackConvertArgs(TrackArgs):
    to: Literal["hybrid", "audio", "instrument"] = Field(
        description="The track type to convert to; a track that already has it is already_matched."
    )


TRACKS_LIST_DESCRIPTION = "Discover tracks in the flat bounded track window (ALL_CHANNELS, tree pre-order, including tracks inside folded groups). Each row has ref (a track ref to pass back), index, name, type, isGroup, groupExpanded (UI fold state on groups), parent (the group's track ref, null at top level), depth and parentResolved, plus the mix columns volume and pan {value 0..1, display}, mute, solo, arm and sends [{ref?, name, display, enabled}] (null while unobserved; tracks.get adds value, mode, effectTrack and completeness); tree.complete says every parent was observed and tree.collapsedGroups counts groups folded in the UI. A mix table is --format=tsv --fields=name,volume.display,pan.display,mute,solo. All indices are zero-based. Also returns scope flat_track_bank and window {offset, capacity, total, complete}; a track outside the current window is rejected rather than silently selecting another target. Inspect window completeness before choosing targets."
TRACKS_GET_DESCRIPTION = "Read one track's mix state and bounded sends. ref is the track ref; controls is the ref of its Track Controls (the owner of its track modulators and Remote Controls pages; the master track's are the project's); volume and pan are {value 0..1, display, ref} (ref is a parameter ref for automation.points.*), pan 0.5 is centre; monitorMode and crossFadeMode are {value, options} with the host's own options; groupExpanded is the UI fold state on group tracks (null on other tracks); midiLanes lists the parameter refs of the track's existing MIDI automation lanes (CC, pitch bend, channel pressure; a group's are on its own channel; NRPN lanes are not listed), null with midiLanesUnavailable when the host cannot read them; send rows carry their send ref, name, value {value, display}, enabled, mode {value, options} (pre/post-fader tap), preFader (the effective tap) and effectTrack (a track ref). Fields may be null after target changes; inspect observationsComplete and sendObservationsComplete rather than treating partial observations as current. A send whose display reads -Inf dB reports value 0."
TRACKS_SET_DESCRIPTION = "Set only the given fields of one track by its ref; omitted fields stay unchanged. Returns ref (the track after the write), outcome (the worst field's) and a per-field outcome with reason; a field already at the value is already_matched. volume and pan take the value tracks.get returned or {display}: the API has no dB setter, so the extension bisects the normalized value against the host's own displayed text and verifies the final display (displayWrite carries the probe count and the final observed display); several fader moves are written while it searches. An unreadable display restores the original value and reports not_applied (unknown when the restore is not confirmed). arm true on an audio, instrument or hybrid track whose input is none is refused no_input with nothing written (Bitwig will not arm it). groupExpanded expands or collapses a group track in the UI (refused unsupported_scope on non-group tracks). expect compares bare current values first. Never retry unknown. Display text is only parsed: dB needs a dB unit and -inf means the bottom of the scale; pan needs %, a side letter or C/Center; an unparseable display is invalid_params (unsupported_unit) before any write, and an unreachable one (displayWrite failure display_not_reachable, display_unparseable, probe_not_observed or reason deadline) applies no other field of the call, at most 28 writes per field. A color reads back within one 8-bit step per channel, which still matches (the observed hex is returned). arm true is not_ready while the track input is not yet observed."
TRACKS_SENDS_SET_DESCRIPTION = 'Set one send, addressed by the send ref tracks.get returned (a send\'s name is compared, so a reordered send is stale). value is normalized 0..1 or {display: "-12 dB"}, verified by display readback; enabled switches the send; mode sets the pre/post-fader tap (one of the mode options tracks.get lists); a level write already turns a disabled send on (autoEnabled in the result). Written in order, each read back: level, then enabled, mode last. expect compares bare current values first. Inspect outcome and fields[].outcome/reason; never retry unknown. enabled true on a send that already shows on is already_matched, enabled false is dispatched even when the send appears off if a level is written in the same call; mode is matched ignoring case and reported as the listed id, and an unlisted mode is invalid_params before any write (the current mode is always accepted; not_ready when the mode options are unreadable); a renamed track does not invalidate the send ref, a reordered send is stale/target_changed with current.'
METERS_GET_DESCRIPTION = f'Read VU meter peak and RMS (left/right, steps 0..127; the public API publishes no dB mapping) over windowMs (default {METERS_DEFAULT_WINDOW_MS}) for "all" tracks in the track window (default) or 1..{TRACK_WINDOW} distinct track refs. Meters only move while audio renders, so start playback first (transport.set playing=true; consider audio.route silent). Returns per track ref, peakMax, rmsMax, rmsMean (20 ms polls), callbacks, silent, targetUnchanged (false when the track at that ref changed: the measurements, callbacks and silent are then absent), plus playingAtStart/playingAtEnd. A meter table is --format=tsv --fields=ref.name,peakMax.left,peakMax.right,silent. The level a meter already holds at window start counts toward the window. unsupported_scope when the host cannot provide metering. The default timeoutMs covers the longest window; a timeoutMs that leaves less than about 50 ms beyond windowMs is invalid_params, and windowMs itself is capped 300 ms below the longest timeout. Not LUFS: use audio.capture + audio.analyze mode=loudness for that.'
TRACKS_SELECT_DESCRIPTION = "Select a track in the host UI by its ref. Where the host has a name table the project's native track selection is read after the command: applied (native_readback) once it holds only this track, already_matched with nothing sent when it already did, unknown/not_observed otherwise (inspect, never blindly retry); elsewhere outcome sent, not read back. Inspect possible automatic arming before dependent edits. Reads do not require selection. The selection is read from the native model, never from the cached selected of tracks.get (null after a project rebind); a failure after dispatch is unknown, never repeat blindly. While a launcher cursor operation (clips.insert/import, notes.* without the native note binding) runs it fails fast with busy."
TRACKS_INSERT_DESCRIPTION = 'Insert a top-level track: type and name, or file alone. file is an audio file dropped between the tracks as in Bitwig: an instrument track named after the file (its name without extension) with a Sampler holding it, verified by the new track\'s type, position and that name; it needs a main track to land next to. position is "start", "end" (default) or {before|after: trackRef} of a top-level track of the same list (main tracks for audio/instrument/file, effect tracks for effect; groups count, their children do not), or of a track inside a group, which inserts the audio/instrument/file track into that group beside the anchor (its result adds insertion.parent). In a project with groups, tracks.list tree.complete must be true. Returns ref of the new track. An unresolved insertion holds further inserts (reason unresolved); inspect actual state, never blindly retry or reset to bypass ambiguity. An anchor from the wrong list (for example an effect track for an audio insert) is kind_mismatch; an effect track in a group is unsupported_scope; refused unsupported_scope while tree.complete is false. insertion.parentScope is top_level_of_grouped_project, flat_project or inside_group (with parent). A track observed in another place than expected is never named and stays unknown. A group insert assumes the arranger starts at the root: a user who started inside a group ends at the root. A hold needs ack after inspecting tracks.list.'
TRACKS_GROUP_DESCRIPTION = f"Put existing tracks into one new group track (the guide's select + Ctrl+G), without using the UI selection. targets must be adjacent tracks of one parent, in order (top level or the same group); effect and master tracks are refused. The new group is inserted where the first of them was, their order is kept, and the native operation selects the group. The targets must be adjacent siblings of one parent (moving tracks comes later). A named group is created and named inside one native transaction, so a single Undo (Group Tracks) restores the tree; after Redo the group comes back collapsed (its children stay listed in the bank, while tracks.delete and tracks.ungroup still require expanding the group). Verified by one new group whose children are exactly targets, every other parent unchanged; returns ref of the group. Version-gated; needs recording/automation-write off, at most {TRACK_WINDOW - 1} tracks in the window and every parent observed. targets must be distinct (invalid_params). Unknown outcomes hold tracks.insert/tracks.group until you inspect tracks.list and ack the hold id; never retry. Targets not adjacent siblings are invalid_params/unsupported_scope before dispatch; a second insertion or grouping in flight, or a running launcher cursor operation, is busy. The group is placed where the first target was; with named, fields.name reads the name back. A group the tree cannot place leaves tree.complete false with group_parent_ambiguous, and tracks.group then offers alternatives (route the layers to a bus with tracks.routing.set). Not covered: moving tracks into an existing group, effect tracks as targets. Unknown reasons: not_observed, target_changed or side_effect; the hold is acked with ack."
TRACKS_DELETE_DESCRIPTION = f"Delete one audio/instrument/hybrid/effect or group track by its ref (Track.deleteObject; never master); the ref's name must still match. A group is deleted with every track inside it (tracks.list tree.complete must be true and the group and any group inside it expanded; a collapsed one is not_ready: expand it in Bitwig first): the result lists them in deletedChildren. Needs observed stopped transport with recording/automation write off. Applied only if exactly those tracks leave the bank and the count drops by their number. A large project can drop them late, so this waits up to timeoutMs for it. Both applied and unknown (not_observed) return the original target UUID in deleted.id. On unknown, inspect tracks.list in the same project by ref.id and never retry. Only while the whole project fits the {TRACK_WINDOW}-track bank window (offset 0, at most {TRACK_WINDOW} tracks incl. group children and effect tracks), else not_ready/not_applied. Destructive: removes the tracks' clips and devices; Bitwig's own Undo is the only recovery (one Undo restores them with the same UUIDs)."
TRACKS_DUPLICATE_DESCRIPTION = f"Duplicate one audio/instrument/hybrid/effect track by its ref (Channel.duplicate: clips, devices and settings; never group or master). The copy lands right after the source in the same parent. Verified by exactly one new track of the same type directly after the source with the same parent and the same device count (deviceCount); returns ref of the copy (its name is Bitwig's). Needs recording/automation write off, at most {TRACK_WINDOW - 1} tracks in the whole-project window and, in a grouped project, every parent observed. An unattributed copy holds tracks.insert/tracks.group/tracks.duplicate until you inspect tracks.list and ack the hold id; never retry. A group or master target is unsupported_scope. The result carries source and deviceCount (root devices, same as the source)."
TRACKS_CONVERT_DESCRIPTION = "Convert one audio/instrument/hybrid track to another type (Bitwig's Convert to Hybrid/Audio/Instrument Track): to is hybrid, audio or instrument. The track keeps its UUID, so its ref stays valid (Bitwig may rename it, e.g. Inst 5 -> Hybrid 5). Hybrid keeps audio and note content. Bitwig refuses a conversion that would drop content: to audio needs no note clips, to instrument no audio clips (a hybrid track with both converts only to hybrid). The extension checks the track's clips first and returns not_applied (host_refused) with hasAudioClips, hasNoteClips and next, sending nothing. Bitwig's command acts on the selected track, so the extension selects the target natively, converts inside one transaction (one Undo step) and puts the user's track selection back; selectionRestored says whether that worked. Verified by the observed track type; a track already of that type is already_matched and nothing is sent. Version-gated native operation; needs recording/automation write off. No hold is placed (the type is read back directly): never retry unknown, read tracks.get. A group or master target is unsupported_scope. When selectionRestored is false the result adds selectionNote (the command selection remains; tell the user). A converted track's result carries type {before, after} (after null if the track changed); already_matched carries type as the current type string. Converting to hybrid is never refused for its clips."
TRACKS_UNGROUP_DESCRIPTION = "Dissolve one group track by its ref (Bitwig's Ungroup): its direct children move up into the group's parent at the group's place, in order, and the group track itself (with its devices) is removed. Nested groups stay groups. One Undo step (an outer native transaction) restores the group. Bitwig's operation selects the last moved child, so the extension puts the user's track selection back; selectionRestored says whether that worked. Verified by the group leaving the bank and every former child now having the group's parent, every other parent unchanged; waits up to timeoutMs for it; returns children (their refs) and parent. Needs recording/automation write off, the whole project in the track window, every parent observed (tracks.list tree.complete) and the group expanded (a collapsed group is not_ready: expand it in Bitwig first). Version-gated native operation. No hold is placed: never retry unknown, read tracks.list. parent is null for a group at top level. When selectionRestored is false the result adds selectionNote.."


SPECS: dict[str, ToolSpec] = {
    "tracks.list": ToolSpec(StatusArgs, TRACKS_LIST_DESCRIPTION, True, records="tracks", track_parents=True),
    "tracks.get": ToolSpec(
        TrackArgs,
        TRACKS_GET_DESCRIPTION,
        True,
        examples=({"target": EXAMPLE_TRACK},),
    ),
    "tracks.set": ToolSpec(
        TrackSetArgs,
        TRACKS_SET_DESCRIPTION,
        False,
        examples=(
            {"target": EXAMPLE_TRACK, "mute": True},
            {"target": EXAMPLE_TRACK, "color": "#ff8800", "monitorMode": "ON"},
            {"target": EXAMPLE_TRACK, "volume": {"display": "-6 dB"}, "pan": 0.5},
            {"target": EXAMPLE_TRACK, "pan": {"display": "-25 %"}, "expect": {"pan": 0.5}},
        ),
    ),
    "tracks.sends.set": ToolSpec(
        TrackSendSetArgs,
        TRACKS_SENDS_SET_DESCRIPTION,
        False,
        examples=(
            {"target": EXAMPLE_SEND, "value": 0.5},
            {"target": EXAMPLE_SEND, "value": {"display": "-12 dB"}, "enabled": True, "expect": {"value": 0.25}},
            {"target": EXAMPLE_SEND, "mode": "PRE"},
        ),
    ),
    "meters.get": ToolSpec(
        MetersGetArgs,
        METERS_GET_DESCRIPTION,
        True,
        examples=({}, {"targets": [EXAMPLE_TRACK], "windowMs": 1000}),
        records="tracks",
    ),
    "tracks.select": ToolSpec(TrackArgs, TRACKS_SELECT_DESCRIPTION, False, examples=({"target": EXAMPLE_TRACK},)),
    "tracks.insert": ToolSpec(
        TrackInsertArgs,
        TRACKS_INSERT_DESCRIPTION,
        False,
        examples=(
            {"type": "instrument", "name": "Agent Sketch"},
            {"type": "audio", "name": "Bass", "position": {"after": EXAMPLE_TRACK}},
            {"type": "effect", "name": "Verb", "position": {"before": EXAMPLE_OTHER}},
            {"file": "/samples/Kick.wav", "position": {"after": EXAMPLE_TRACK}},
        ),
        requires=PROJECT_READY + NOT_RECORDING,
        track_parents=True,
    ),
    "tracks.group": ToolSpec(
        TrackGroupArgs,
        TRACKS_GROUP_DESCRIPTION,
        False,
        examples=({"targets": [EXAMPLE_TRACK, EXAMPLE_OTHER], "name": "Drums"},),
        requires=PROJECT_READY + NOT_RECORDING,
        annotations=ADD,
        track_parents=True,
    ),
    "tracks.delete": ToolSpec(
        TrackArgs,
        TRACKS_DELETE_DESCRIPTION,
        False,
        examples=({"target": EXAMPLE_TRACK},),
        requires=PROJECT_READY + STOPPED,
        track_parents=True,
    ),
    "tracks.duplicate": ToolSpec(
        TrackArgs,
        TRACKS_DUPLICATE_DESCRIPTION,
        False,
        examples=({"target": EXAMPLE_TRACK},),
        requires=PROJECT_READY + NOT_RECORDING,
        track_parents=True,
    ),
    "tracks.convert": ToolSpec(
        TrackConvertArgs,
        TRACKS_CONVERT_DESCRIPTION,
        False,
        examples=({"target": EXAMPLE_TRACK, "to": "hybrid"},),
        requires=PROJECT_READY + NOT_RECORDING,
        annotations=SET,
    ),
    "tracks.ungroup": ToolSpec(
        TrackArgs,
        TRACKS_UNGROUP_DESCRIPTION,
        False,
        examples=({"target": {**EXAMPLE_TRACK, "name": "Drums"}},),
        requires=PROJECT_READY + NOT_RECORDING,
        annotations=REMOVE,
        track_parents=True,
    ),
}

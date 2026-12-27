from __future__ import annotations

import itertools
from typing import Annotated, Literal, Self

from pydantic import ConfigDict, Field, model_validator

from bitwig_agent.protocol.annotations import EDIT
from bitwig_agent.protocol.base import MAX_BEAT, STOPPED, StatusArgs, StrictModel, ToolSpec, omitted
from bitwig_agent.protocol.limits import DEVICE_WINDOW, LANE_POINTS, MAX_CURVE, POINT_BEAT_DIVISOR
from bitwig_agent.protocol.refs import AutomationParameterRef, ClipRef, TrackRef
from bitwig_agent.protocol.values import Expect, Normalized


def snap(beat: float) -> float:
    """The beat on the grid automation points are identified on, as the extension snaps it."""
    return round(beat * POINT_BEAT_DIVISOR) / POINT_BEAT_DIVISOR


class AutomationRange(StrictModel):
    start: float = Field(ge=0, le=MAX_BEAT)
    end: float = Field(ge=0, le=MAX_BEAT)

    def bounds(self) -> tuple[float, float]:
        return snap(self.start), snap(self.end)

    @model_validator(mode="after")
    def validate_order(self) -> Self:
        start, end = self.bounds()
        if start > end:
            raise ValueError("start must not exceed end")
        return self


class AutomationShift(StrictModel):
    range: AutomationRange = Field(
        description="Beats [start, end] to move, start < end. Steps at the edges preserve the lane outside. At beat 0 only the shifted value is written."
    )
    offset: float = Field(
        default=0,
        allow_inf_nan=False,
        description="Added to each displayed number in its base unit (dB, Hz, s, %; the number of automation.points.get display, kHz counts as 1000 Hz): -3 on a volume lane lowers it by 3 dB. Default 0.",
    )
    scale: float = Field(
        default=1,
        allow_inf_nan=False,
        description="Multiplies the displayed number before offset is added (0.5 halves -12 dB to -6 dB). Default 1.",
    )

    @model_validator(mode="after")
    def validate_range(self) -> Self:
        start, end = self.range.bounds()
        if start == end:
            raise ValueError("start must be less than end")
        return self


class AutomationClipPlace(StrictModel):
    start: float = Field(ge=0, le=MAX_BEAT, description="Beat (quarter note) where the clip starts on the arrangement.")
    length: float = Field(ge=1 / POINT_BEAT_DIVISOR, le=MAX_BEAT, description="Its length in beats.")


class AutomationScope(StrictModel):
    model_config = ConfigDict(json_schema_extra={"oneOf": [{"required": ["clip"]}, {"required": ["automationClip"]}]})

    clip: ClipRef = omitted(
        description="A note or audio clip on the target's track, as launcher.list or arranger.list read it: its own automation clip on the target's lane (a launcher clip's in the automation slot under it, an arranger clip's at exactly its place)."
    )
    automationClip: AutomationClipPlace = omitted(
        description="An arranger automation clip on the target's lane by its place, as automationClips of an arranger read lists it."
    )

    @model_validator(mode="after")
    def validate_one_scope(self) -> Self:
        if len({"clip", "automationClip"} & self.model_fields_set) != 1:
            raise ValueError("supply exactly one of clip or automationClip")
        return self


class AutomationPoint(StrictModel):
    beat: float = Field(
        ge=0,
        le=MAX_BEAT,
        description="Position in beats (quarter notes): from the arrangement start; with a launcher scope.clip from the clip start; with scope.automationClip or an arranger scope.clip in the automation clip's content beats (it plays at start + beat - playStart).",
    )
    value: Normalized = Field(
        description='The normalized 0..1 value a read returned, or {display: "800 Hz"} in the form the parameter displays (a bare number reads in the unit it shows).'
    )
    interpolation: Literal["linear", "hold"] = omitted(
        description="Omitted: linear for a new point and with range; without range an updated point keeps its interpolation."
    )
    curve: float = omitted(
        ge=-MAX_CURVE,
        le=MAX_CURVE,
        description="Bend of the segment from this point to the next, -1..1 (0 straight). Omitted: 0 for a new point and with range; without range an updated point keeps its curve.",
    )
    spread: float = omitted(
        ge=0,
        le=1,
        description="Range, normalized like value, in which the point lands anew on each pass (Bitwig's Spread); 0 none. Continuous lanes only. Omitted: 0 for a new point and with range; without range an updated point keeps its spread.",
    )


SCOPE_DESCRIPTION = "Omitted: the arranger lane. {clip}: that note or audio clip's own automation clip (launcher: under it; arranger: at its place). {automationClip: {start, length}}: that arranger automation clip on the lane."


class AutomationPointsGetArgs(StatusArgs):
    target: AutomationParameterRef
    scope: AutomationScope = omitted(description=SCOPE_DESCRIPTION)
    range: AutomationRange = omitted(
        description="Only list points with start <= beat <= end; lane.count and lane.pointsHash still cover the whole lane."
    )


class AutomationLanesListArgs(StatusArgs):
    target: TrackRef


class PointsExpect(Expect):
    pointsHash: str = Field(
        pattern=r"^[0-9a-f]{64}$", description="lane.pointsHash from a fresh automation.points.get."
    )


class AutomationPointsSetArgs(StatusArgs):
    model_config = ConfigDict(json_schema_extra={"oneOf": [{"required": ["points"]}, {"required": ["shift"]}]})

    target: AutomationParameterRef
    scope: AutomationScope = omitted(description=SCOPE_DESCRIPTION)
    points: Annotated[list[AutomationPoint], Field(max_length=LANE_POINTS)] = omitted(
        description="Points to write, beats non-decreasing (points at one beat, such as a step, in order), inside range if given. Points are identified by beat and order at that beat; a listed point updates the one in the same place. Required unless shift is given."
    )
    shift: AutomationShift = omitted(
        description="Instead of points and range: offset and/or scale the existing points of one beat range in the parameter's display unit, e.g. {range: {start: 32, end: 48}, offset: -3} lowers a volume lane by 3 dB there."
    )
    range: AutomationRange | Literal["all"] = omitted(
        description='Without range only the listed points are written and nothing is removed. {start, end}: the points with start <= beat <= end become exactly the listed ones. "all": the whole lane does.'
    )
    expect: PointsExpect = omitted(description="The lane's current pointsHash; a mismatch writes nothing.")

    @model_validator(mode="after")
    def validate_points(self) -> Self:
        if len({"points", "shift"} & self.model_fields_set) != 1:
            raise ValueError("supply exactly one of points or shift")
        if self.shift is not None:
            if "range" in self.model_fields_set:
                raise ValueError("shift carries its own range")
            return self
        beats = [snap(point.beat) for point in self.points]
        if any(b < a for a, b in itertools.pairwise(beats)):
            raise ValueError("point beats must be non-decreasing")
        if isinstance(self.range, AutomationRange):
            start, end = self.range.bounds()
            if any(not start <= b <= end for b in beats):
                raise ValueError("every point must lie inside range")
        return self


class AutomationClipsInsertArgs(StatusArgs):
    target: AutomationParameterRef
    scope: AutomationScope = Field(
        description="{clip}: create that note or audio clip's own automation clip (launcher: under it; arranger: at its place). {automationClip: {start, length}}: create an arranger automation clip there."
    )


# pointsHash of an empty or missing automation lane (SHA-256 of no points).
EMPTY_HASH = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
TRACK_VOLUME = {
    "kind": "parameter",
    "owner": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"},
    "id": "volume",
}
TRACK_PAN = {**TRACK_VOLUME, "id": "pan"}
FILTER_FREQUENCY = {
    "kind": "parameter",
    "owner": {"kind": "device", "track": TRACK_VOLUME["owner"], "index": 1, "name": "Filter"},
    "id": "CONTENTS/PID1a",
    "name": "Frequency",
}
MIDI_CC74 = {**TRACK_VOLUME, "id": "midi/1/cc/74"}
SEND_LEVEL = {
    "kind": "parameter",
    "owner": {"kind": "send", "track": TRACK_VOLUME["owner"], "index": 0, "name": "FX 1"},
    "id": "level",
}
GRID_CUTOFF = {
    "kind": "parameter",
    "owner": {
        "kind": "gridModule",
        "device": {"kind": "device", "track": TRACK_VOLUME["owner"], "index": 0, "name": "Poly Grid"},
        "id": "abcdef01-2345-6789-abcd-0123456789ab",
        "name": "F: lp",
    },
    "id": "CUTOFF",
}
TEMPO = {"kind": "parameter", "owner": {"kind": "transport"}, "id": "tempo"}
TIME_SIGNATURE = {**TEMPO, "id": "timeSignature"}
LAUNCHER_CLIP = {
    "kind": "clip",
    "track": TRACK_VOLUME["owner"],
    "slot": {"scene": {"kind": "scene", "index": 0, "name": None}},
    "name": "Bass",
}
ARRANGER_CLIP = {"kind": "clip", "track": TRACK_VOLUME["owner"], "lane": "main", "start": 16, "name": "Bass"}
AUTOMATION_POINTS_GET_DESCRIPTION = "Read the automation points of one parameter. target is a parameter ref as read: a track's volume or pan (tracks.get; any track, a group track's too, whose lanes live on its own channel), a send's level ({kind: parameter, owner: a send ref from tracks.get, id: level}), a MIDI lane of a track (tracks.get midiLanes, or written as id midi/<channel 1-16>/cc/<0-119>, midi/<channel>/pitchBend or midi/<channel>/pressure), a direct parameter of a device on the track or inside one of its chains (parameters.list), a float Grid module parameter (an owner gridModule ref as grid.export read it, id the parameter key), or a transport lane: owner {kind: transport}, id tempo, timeSignature, rootKey or scale (the project's own lanes); Remote Control and modulator refs are unsupported_scope. Without scope the arranger lane is read, with automationClips [{start, length, playStart, loopEnabled, loop {start, length}}] listing the arranger automation clips on it (Bitwig plays a clip instead of the lane over its range); scope {clip} reads a note or audio clip's own automation (clip automation, which moves with the clip and is copied with it between launcher and arranger): with a launcher clip ref from launcher.list the launcher automation clip under it (beats from the clip start), with an arranger clip ref from arranger.list the arranger automation clip at exactly its place (content beats, as for automationClip; a shorter automation clip inside it is reached with automationClip); the clip's track must be the parameter's; scope {automationClip: {start, length}} reads that arranger automation clip (beats are its content beats: a point at beat b plays at start + b - playStart while its loop is off; points outside its played content never play); transport lanes take no scope. Returns ref, lane {exists (the lane, or with scope the automation clip), count, pointsHash} for the whole lane (pass pointsHash as expect to automation.points.set) and points [{beat, value (normalized 0..1), display (the parameter's own text for value, e.g. \"128 bpm\", \"7/8\", \"D\", \"Minor\"), interpolation linear|hold, curve -1..1, spread 0..1 (normalized like value: the range in which Bitwig lets the point land anew on each pass, the Inspector's Spread; 0 none)}] in lane order (a step is several points at one beat) inside the optional range, as many as the message allows (pointsInRange counts them; truncated says more exist); lane.pointsHash is a SHA-256 over every point's beat, value, interpolation, curve and, only when not 0, spread (an empty or missing lane hashes to e3b0c442…b855); a step is several points at one beat, the last carrying the shape of the segment that follows; curve is the bend of the segment to the next point. A lane holds at most 65536 readable points. Beats are quarter notes. Time signature and option lanes (rootKey, scale, device list parameters) are stepped: their points always hold with curve 0. Boolean parameters are unsupported_scope. A MIDI lane's value is the message value: CC n/127 (display 0.0..127.0), pitch bend 0.5 centre (display -100 %..100 %); reading a missing MIDI lane never creates it (lane.exists false). Native read (version-gated); no selection."
AUTOMATION_POINTS_SET_DESCRIPTION = 'Write the automation points of one parameter (target and scope as automation.points.get). points [{beat, value, interpolation linear|hold, curve -1..1, spread 0..1}] have non-decreasing beats (a step is points at one beat in order, the last carrying the outgoing segment shape). Bitwig keeps only one point at beat 0. Writing multiple points there after beat snapping is unsupported_scope. The value is the normalized 0..1 value a read returned or {display: "800 Hz"}, which Bitwig\'s own text parser reads on that parameter, a bare number in the unit it shows (text it cannot read, or a number in another unit than the parameter shows, is unsupported_unit; past either end of its range is out_of_bounds; nothing is written). Points are identified by beat and order at that beat: omitted interpolation/curve/spread: without range a listed point keeps the value of the point in the same place (a new point: linear, 0, 0); with range they are linear, 0 and 0. Without range only the listed points are written and nothing is removed (at a beat holding several points list all of them, else an invalid_target error); range {start, end} makes the points with start <= beat <= end exactly the listed ones (they must lie inside it); range "all" does that for the whole lane; of two adjacent range writes the later owns the boundary beat. Points read by automation.points.get can be written back as {beat, value, interpolation, curve, spread}: the same request again is already_matched. expect.pointsHash, when given, must equal a fresh automation.points.get (else stale/target_changed with observed, nothing changed). Creates the lane when missing, a MIDI lane together with its MIDI parameter in the same Undo step ({display} values need the lane to exist: create it with normalized values first); with scope the automation clip must already exist (else target_not_found with next automation.clips.insert; a point write never creates it). Without scope a write never reaches behind an arranger automation clip, where Bitwig plays the clip instead of the lane: a range reaching into one, or a listed point strictly inside one, is refused as overlap (nothing written); write into the clip with scope automationClip. MIDI lanes send their messages into the track\'s device chain: plug-ins and MIDI-reading modulators follow them, Bitwig\'s own instruments ignore pitch bend from a lane. On a stepped lane (timeSignature, option lanes) points hold with curve 0 and no spread (linear, a curve or a spread is invalid_params), timeSignature takes {display: "7/8"} (also "3+3+2/8") or the value a read returned (any other normalized value is invalid_params), and an option lane takes the option label as {display: "D"} or {display: "Minor"} (a bare string is invalid_params) or a normalized value, which snaps to the nearest option; tempo takes {display: "128 bpm"} and stores only linear points with curve 0 and no spread (Bitwig turns hold, a curve or a spread into them there, so they are unsupported_scope; write a step as two points at one beat). An empty points list with a range clears it, leaving only Bitwig\'s own base point at beat 0, which counts as cleared. shift {range {start, end}, offset, scale} replaces points and range: the existing points with start <= beat <= end move to displayed number * scale + offset, the number the parameter displays in its base unit (dB, Hz, s, %), rounded to the display\'s digits first, written as text and read by Bitwig\'s own parser, so each moved point lands at the display\'s resolution (0.1 dB, 1 Hz) and offset 0 with scale 1 re-quantizes rather than doing nothing; values are clamped to the parameter\'s range (summary.clamped counts the clamped values written, edge points included; a point at -inf stays); only plain numbers in dB, %, Hz, s, st, ct, oct, bpm or degrees shift, any other display (a side such as 40 L, a name, a ratio) or text the parser does not read back is unsupported_scope; the lane outside the range is unchanged. At the start a step keeps the incoming value unless the range starts at beat 0, which has no incoming segment. At the end a step restores the outgoing value after the shifted point (an edge inside a hold or straight segment is split exactly, one inside a curved segment is invalid_params: move it onto a point), so the range starts and ends with a step. A range with no points inside is target_not_found (shift moves points, it does not draw) and a stepped lane unsupported_scope; shift obeys expect and the arranger-clip overlap rule like a range write. Returns summary {inserted, updated, removed, unchanged}. Written beats and range bounds snap to a 2^-20 beat grid and values to a 1e-9 grid, except coded values of a stepped lane, which are kept exactly (two beats that snap together form a step); points are compared on these grids, so a read written back with range "all", or an absolute write sent twice, is already_matched (a stale expect fails instead). A point updated by value alone keeps a spread set in Bitwig. A shift is relative: sending it twice moves twice, so guard it with expect. Boolean parameters are unsupported_scope. On a group track scope {clip} fails closed before anything is written: a clip ref on the group track is unsupported_scope, a clip on another track invalid_target, an empty group slot target_not_found; a launcher clip on another track than the parameter\'s is invalid_target. Result also carries previous {count, pointsHash}, laneCreated, verification native_readback, nativeUndo (true when something was written, false for already_matched), undoGroupingVerified:false. One native undoable edit, verified by reading the whole lane back (a mismatch is unknown, readback_mismatch); untouched points stay the same native objects. Needs stopped transport with recording/automation-write off. An unknown outcome refuses further automation writes (hold automation.quarantine, refused unresolved) until you inspect automation.points.get and ack the hold; never retry.'

AUTOMATION_LANES_LIST_DESCRIPTION = (
    "List the arranger automation lanes of one track (target a track ref; a group track's lanes live on its own channel), "
    "in Bitwig's order, so you find which parameters carry automation without reading every parameter. Returns ref and "
    "lanes [{target (the parameter ref automation.points.get takes unchanged: the track's volume or pan, a send's level, "
    f"a MIDI lane, or a direct parameter of a root device or a device inside a chain (indices 0..{DEVICE_WINDOW - 1}) "
    "on the track, or null), name (Bitwig's parameter name when "
    "readable, else null), count (points on the lane's arranger timeline), pointsHash (as automation.points.get returns "
    "it; null with pointsHashReason for a boolean lane or one over the read bound), automationClips (the number of arranger automation clips on the lane), reason (only when target is null)}] and verification native_readback. "
    f"A lane whose pointsHash is null has a boolean parameter or more points than automation.points.get reads ({LANE_POINTS}); "
    "it is still listed; whether its target maps does not depend on the hash. Also unmapped (target null with a reason): a track control other than volume, pan, a send level or a MIDI lane. Without the native binding the call fails native_unavailable, never an empty list. A lane whose "
    f"parameter this version does not map (a device inside a chain past index {DEVICE_WINDOW - 1}, a Remote Controls page, a modulator or a Grid module) "
    "is listed with target null and a reason, never dropped; sends outside the observed send window and devices outside "
    "the observed device window are not mapped either. Native read (version-gated); no selection."
)

AUTOMATION_CLIPS_INSERT_DESCRIPTION = "Create an automation clip of one parameter, so automation.points.set with that scope can write into it (target as automation.points.get; transport lanes have none). scope {clip} with a launcher clip: the launcher automation clip under it (the clip's track must be the parameter's), Bitwig's own Create Automation Clip: it follows its parent clip, taking its loop and play range, and starts with one linear point at beat 0 holding the parameter's current value (write range \"all\" to replace it); when the slot already holds one nothing is written (already_matched). scope {automationClip: {start, length}}: an arranger automation clip there, Bitwig's own Insert Clip on the lane: the lane's automation over that range is copied into the clip (the lane points inside it and the values at its edges; a flat or empty lane gives one hold point with the value there), and Bitwig removes the lane points inside it and adds lane points at its edges, so the lane outside plays as before; the clip's content starts at the bar line at or before start (playStart is the rest, loop off); a clip already at exactly that place is already_matched, one overlapping another automation clip is refused as overlap (nothing written). scope {clip} with an arranger clip ref: the same at exactly that clip's place, the automation clip that follows the clip (the clip's track must be the parameter's). The parameter's arranger lane is created first when missing (a MIDI lane together with its parameter), in the same Undo step. Changes no selection (selectionSideEffect none). One Undo removes the clip together with a lane it created. A clip ref on a group track is unsupported_scope. applied once the automation clip reads back, else unknown/readback_mismatch. Returns ref, scope, lane {exists, count, pointsHash} and points of the automation clip, automationClips (on the arranger), laneCreated, nativeUndo, undoGroupingVerified:false. Needs stopped transport with recording/automation-write off. An unknown outcome refuses further automation writes (hold automation.quarantine, refused unresolved) until you inspect automation.points.get and ack the hold; never retry."


SPECS: dict[str, ToolSpec] = {
    "automation.lanes.list": ToolSpec(
        AutomationLanesListArgs,
        AUTOMATION_LANES_LIST_DESCRIPTION,
        True,
        examples=({"target": TRACK_VOLUME["owner"]},),
        records="lanes",
    ),
    "automation.points.get": ToolSpec(
        AutomationPointsGetArgs,
        AUTOMATION_POINTS_GET_DESCRIPTION,
        True,
        examples=(
            {"target": TRACK_VOLUME},
            {"target": GRID_CUTOFF, "range": {"start": 0, "end": 16}},
            {"target": FILTER_FREQUENCY},
            {"target": MIDI_CC74},
            {"target": TIME_SIGNATURE},
            {"target": FILTER_FREQUENCY, "scope": {"clip": LAUNCHER_CLIP}},
            {"target": TRACK_VOLUME, "scope": {"automationClip": {"start": 32, "length": 16}}},
            {"target": MIDI_CC74, "scope": {"clip": ARRANGER_CLIP}},
            {"target": SEND_LEVEL},
        ),
    ),
    "automation.points.set": ToolSpec(
        AutomationPointsSetArgs,
        AUTOMATION_POINTS_SET_DESCRIPTION,
        False,
        annotations=EDIT,
        examples=(
            {"target": TRACK_PAN, "points": [{"beat": 0, "value": 0.5, "interpolation": "hold"}], "range": "all"},
            {"target": TRACK_VOLUME, "points": [{"beat": 8, "value": 0.7}, {"beat": 12, "value": 0.4}]},
            {
                "target": TRACK_VOLUME,
                "shift": {"range": {"start": 32, "end": 48}, "offset": -3},
                "expect": {"pointsHash": EMPTY_HASH},
            },
            {"target": FILTER_FREQUENCY, "shift": {"range": {"start": 0, "end": 16}, "scale": 0.5}},
            {
                "target": TRACK_VOLUME,
                "points": [
                    {"beat": 0, "value": 0.2, "interpolation": "linear"},
                    {"beat": 16, "value": 0.8, "interpolation": "linear"},
                ],
                "range": {"start": 0, "end": 16},
                "expect": {"pointsHash": EMPTY_HASH},
            },
            {
                "target": GRID_CUTOFF,
                "points": [
                    {"beat": 32, "value": 0.1, "interpolation": "linear"},
                    {"beat": 48, "value": 0.9, "interpolation": "hold"},
                ],
                "range": {"start": 32, "end": 64},
            },
            {
                "target": {**TRACK_VOLUME, "id": "midi/1/pitchBend"},
                "points": [{"beat": 0, "value": 0.5, "interpolation": "hold"}, {"beat": 4, "value": 0.75}],
                "range": "all",
            },
            {
                "target": FILTER_FREQUENCY,
                "points": [
                    {"beat": 32, "value": {"display": "420 Hz"}},
                    {"beat": 60, "value": {"display": "420 Hz"}, "curve": 0.6},
                    {"beat": 64, "value": {"display": "6.80 kHz"}, "interpolation": "hold"},
                ],
                "range": {"start": 32, "end": 64},
            },
            {
                "target": TEMPO,
                "points": [{"beat": 0, "value": {"display": "120 bpm"}}, {"beat": 64, "value": {"display": "128 bpm"}}],
            },
            {"target": TIME_SIGNATURE, "points": [{"beat": 32, "value": {"display": "7/8"}}]},
            {
                "target": FILTER_FREQUENCY,
                "scope": {"clip": LAUNCHER_CLIP},
                "points": [{"beat": 0, "value": 0.2}, {"beat": 4, "value": 0.8}],
                "range": "all",
            },
            {
                "target": TRACK_VOLUME,
                "scope": {"automationClip": {"start": 32, "length": 16}},
                "points": [{"beat": 0, "value": 0.3}, {"beat": 16, "value": 0.9}],
                "range": "all",
            },
            {
                "target": SEND_LEVEL,
                "scope": {"clip": ARRANGER_CLIP},
                "points": [{"beat": 0, "value": 0.0}, {"beat": 4, "value": {"display": "-6.0 dB"}}],
                "range": "all",
            },
            {
                "target": {**TRACK_VOLUME, "id": "midi/1/pitchBend"},
                "scope": {"clip": ARRANGER_CLIP},
                "points": [{"beat": 0, "value": 0.5}, {"beat": 2, "value": 1}],
                "range": "all",
            },
        ),
        requires=STOPPED,
    ),
    "automation.clips.insert": ToolSpec(
        AutomationClipsInsertArgs,
        AUTOMATION_CLIPS_INSERT_DESCRIPTION,
        False,
        examples=(
            {"target": FILTER_FREQUENCY, "scope": {"clip": LAUNCHER_CLIP}},
            {"target": MIDI_CC74, "scope": {"clip": ARRANGER_CLIP}},
            {"target": TRACK_VOLUME, "scope": {"automationClip": {"start": 32, "length": 16}}},
        ),
        requires=STOPPED,
    ),
}

from __future__ import annotations

from typing import Annotated, Literal, Self

from pydantic import Field, model_validator

from bitwig_agent.protocol.annotations import EDIT, STEER
from bitwig_agent.protocol.base import STOPPED, StatusArgs, StrictModel, ToolSpec, omitted
from bitwig_agent.protocol.launcher import ARRANGER_CLIP_REF, TRACK_REF
from bitwig_agent.protocol.limits import BATCH_ITEMS, TRACK_WINDOW
from bitwig_agent.protocol.refs import ArrangerClipRef, Beats, TrackRef


class ArrangerListArgs(StatusArgs):
    target: TrackRef = omitted(
        description="One track; omitted reads every audio/instrument/hybrid track in the window."
    )


ARRANGER_LIST_DESCRIPTION = (
    "Read the arranger clips on the main clip lane of one track (target) or, without target, of every "
    "audio/instrument/hybrid track in the track window, in track order and by start within a track: rows {ref, "
    "start, length, end, bar, name, kind (instrument|audio|other), muted, seed (nonzero 32-bit int, or null for "
    "Random; omitted where the host lacks the seed binding), loopEnabled, loop {start, length}, playStart, "
    "playStop}; the track is ref.track and ref is {kind: clip, track, lane: main, start, name}. The result also has "
    "count, markers [{ref, name, beat}] and markersComplete (the markers.list rows and its observationsComplete), "
    "tempo (bpm), timeSignature and window (the track window). Beats are quarter notes from the arrangement start; bar is 1 + start / bar "
    "length (fractional off the bar line; a bar is numerator * 4 / denominator beats), following the time signature changes on the transport's time signature "
    "lane (automation.points.get, owner {kind: transport}, id timeSignature) and else the current time signature "
    "(barSource says which: timeSignatureLane, currentTimeSignature, or currentTimeSignatureLaneUnread when the lane "
    "could not be read; a change off a bar line counts the bar before it fractionally); "
    "bar, tempo and timeSignature are null until observed. "
    "Automation clips and take/comp lanes are not listed. Native read, which needs a supported native binding (see status); no selection, no stopped transport needed. "
    "format=timeline returns a read-only tracks x bars text view with a clip legend in beats; it is never input."
)


class TimeRange(StrictModel):
    tracks: Annotated[list[TrackRef], Field(min_length=1, max_length=TRACK_WINDOW)] = Field(
        description="Audio/instrument/hybrid tracks from tracks.list; only their main clip lanes change."
    )
    start: Beats
    end: Beats

    @model_validator(mode="after")
    def validate_span(self) -> Self:
        if self.end <= self.start:
            raise ValueError("end must be after start")
        if len({track.id for track in self.tracks}) != len(self.tracks):
            raise ValueError("tracks lists each track once")
        return self


class ArrangerTimeArgs(StatusArgs):
    range: TimeRange
    op: Literal["insertSilence", "remove", "duplicate"] = Field(
        description="insertSilence: clips from start on move later by the range length; remove: clips inside the "
        "range are deleted and later ones move earlier; duplicate: clips inside the range are copied to end and "
        "later ones move later."
    )


ARRANGER_TIME_DESCRIPTION = (
    "Bitwig's arranger Time menu on a beat range of some tracks' main clip lanes: insertSilence (Insert Silence), "
    "remove (Remove Time) or duplicate (Duplicate Time). range.tracks lists each track once and range.end is after range.start. A clip that crosses "
    "range.start (or range.end, for remove and duplicate) is refused before anything changes (clips.split it "
    "first) as invalid_params; a track that is not audio, instrument or hybrid is unsupported_scope. insertSilence "
    "moves clips from start on later by end - start; remove deletes the clips inside [start, end) and moves later "
    "ones earlier; duplicate copies them to end and moves later ones later. The arranger time selection is set to the range and tracks, the command runs as Bitwig's own model "
    "call (no focus, one Undo step; a time selection that does not read back is not_applied/not_ready), then the previous time selection and clip selection are set back "
    "(selectionSideEffect restored or replaced; a selected clip the command deleted is left out), then the play "
    "position (positionSideEffect restored or moved). Verified by native readback of every listed track's clips against "
    "the expected starts, lengths and names, else unknown/readback_mismatch with arranger writes held; the result "
    "lists tracks [{track, clips}] with refs after the command. Cut and paste time use "
    "the clipboard and are not offered. Needs a stopped transport and a settled project; an unknown outcome refuses "
    "further arranger writes until you inspect arranger.list and ack the hold; never retry."
)


class SelectionRange(TimeRange):
    tracks: Annotated[list[TrackRef], Field(min_length=1, max_length=TRACK_WINDOW)] = Field(
        description="Audio/instrument/hybrid tracks whose main clip lanes the time selection covers."
    )


class ArrangerSelectionSetArgs(StatusArgs):
    clips: Annotated[list[ArrangerClipRef], Field(max_length=BATCH_ITEMS)] = omitted(
        description="Arranger clips (lane refs) to select, replacing the clip selection; [] clears it. The time "
        "selection is emptied first."
    )
    time: SelectionRange = omitted(description="A time selection over these tracks' lanes, [start, end).")

    @model_validator(mode="after")
    def validate_one(self) -> Self:
        if (self.clips is None) == (self.time is None):
            raise ValueError("give clips or time")
        return self


MODEL_SELECTION = (
    "This is the arranger editor's model selection over the main clip lanes of the window's "
    "audio/instrument/hybrid tracks. Bitwig's selection-based commands (menu functions, shortcuts, actions.invoke) run "
    "on the selection of the panel that has keyboard focus and do not use it, and the Inspector need not show it "
    "(6.1.10 native probe). Selection is not part of the project or its Undo history. The launcher is not covered: "
    "its public API selects one slot at a time and its selection is not read."
)
ARRANGER_SELECTION_GET_DESCRIPTION = (
    "Read the arranger clip selection and time selection, including what the user selected with the mouse: clips "
    "(each as arranger.list reads it, with its ref) and time ({tracks, start, end}, or null when no lane has one; "
    "lanesElsewhere counts time-selected lanes that are not main clip lanes, such as automation or take lanes); "
    "selectedElsewhere counts selected clips outside the main lanes. Read natively. " + MODEL_SELECTION
)
ARRANGER_SELECTION_SET_DESCRIPTION = (
    "Set the arranger clip selection (clips, replacing it; the time selection is emptied first, because Bitwig does "
    "not take a clip selection under a time selection) or the time selection (time {tracks, start, end}; Bitwig then "
    "empties the clip selection), then read both back as arranger.selection.get does: applied when the set selection "
    "reads back, else unknown/readback_mismatch with nothing held; inspect with arranger.selection.get. Do not combine "
    "it with a selection-based Bitwig command or actions.invoke: they act on the focused panel's selection, not this "
    "one. To edit clips use the selection-free methods (clips.transform, clips.pitch, clips.consolidate, clips.split, "
    "...), which take refs. " + MODEL_SELECTION
)

SPECS: dict[str, ToolSpec] = {
    "arranger.selection.get": ToolSpec(
        StatusArgs,
        ARRANGER_SELECTION_GET_DESCRIPTION,
        True,
        examples=({},),
    ),
    "arranger.selection.set": ToolSpec(
        ArrangerSelectionSetArgs,
        ARRANGER_SELECTION_SET_DESCRIPTION,
        False,
        examples=(
            {"clips": [ARRANGER_CLIP_REF]},
            {"time": {"tracks": [TRACK_REF], "start": 16, "end": 32}},
        ),
        annotations=STEER,
    ),
    "arranger.list": ToolSpec(
        ArrangerListArgs,
        ARRANGER_LIST_DESCRIPTION,
        True,
        examples=({}, {"target": TRACK_REF}),
        records="clips",
        views=("timeline",),
    ),
    "arranger.time": ToolSpec(
        ArrangerTimeArgs,
        ARRANGER_TIME_DESCRIPTION,
        False,
        examples=(
            {"range": {"tracks": [TRACK_REF], "start": 16, "end": 32}, "op": "insertSilence"},
            {"range": {"tracks": [TRACK_REF], "start": 16, "end": 32}, "op": "duplicate"},
        ),
        annotations=EDIT,
        requires=STOPPED,
    ),
}

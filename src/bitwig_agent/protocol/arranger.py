from __future__ import annotations

from typing import Annotated, Literal, Self

from pydantic import Field, model_validator

from bitwig_agent.protocol.annotations import EDIT
from bitwig_agent.protocol.base import STOPPED, StatusArgs, StrictModel, ToolSpec, omitted
from bitwig_agent.protocol.launcher import TRACK_REF
from bitwig_agent.protocol.refs import Beats, TrackRef

MAX_TIME_TRACKS = 16
"""How many tracks one arranger.time call takes."""


class ArrangerListArgs(StatusArgs):
    target: TrackRef = omitted(
        description="One track; omitted reads every audio/instrument/hybrid track in the window."
    )


ARRANGER_LIST_DESCRIPTION = (
    "Read the arranger clips on the main clip lane of one track (target) or, without target, of every "
    "audio/instrument/hybrid track in the track window, in track order and by start within a track: rows {ref, "
    "start, length, end, bar, name, kind (instrument|audio|other), loopEnabled, loop {start, length}, playStart, "
    "playStop}; the track is ref.track. The result also has markers [{ref, name, beat}], markersComplete, tempo "
    "(bpm), timeSignature and window. Beats are quarter notes from the arrangement start; bar is 1 + start / bar "
    "length (fractional off the bar line), following the time signature changes on the transport's time signature "
    "lane (automation.points.get, owner {kind: transport}, id timeSignature) and else the current time signature "
    "(barSource says which: timeSignatureLane, currentTimeSignature, or currentTimeSignatureLaneUnread when the lane "
    "could not be read; a change off a bar line counts the bar before it fractionally); "
    "bar, tempo and timeSignature are null until observed. "
    "Automation clips and take/comp lanes are not listed. Native read (inspected Bitwig 6.1.4 JAR); no selection. "
    "format=timeline returns a read-only tracks x bars text view with a clip legend in beats; it is never input."
)


class TimeRange(StrictModel):
    tracks: Annotated[list[TrackRef], Field(min_length=1, max_length=MAX_TIME_TRACKS)] = Field(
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
    "remove (Remove Time) or duplicate (Duplicate Time). Only the listed tracks change; a clip that crosses "
    "range.start (or range.end, for remove and duplicate) is refused before anything changes (clips.split it "
    "first). The arranger time selection is set to the range and tracks, the command runs as Bitwig's own model "
    "call (no focus, one Undo step), then the previous time selection and clip selection are set back "
    "(selectionSideEffect restored or replaced), then the play position the command moves (positionSideEffect "
    "restored or moved). Verified by native readback of every listed track's clips against "
    "the expected starts, lengths and names; the result lists each track's clips with refs. Cut and paste time use "
    "the clipboard and are not offered. Needs a stopped transport and a settled project; an unknown outcome refuses "
    "further arranger writes until you inspect arranger.list and ack the hold; never retry."
)


SPECS: dict[str, ToolSpec] = {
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
        summary="Insert silence, remove time or duplicate time over a beat range of the listed tracks (Bitwig's Time menu, one Undo step). Clips crossing the range edges are refused; read back natively. Needs a stopped transport.",
    ),
}

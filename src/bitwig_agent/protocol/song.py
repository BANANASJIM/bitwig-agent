from __future__ import annotations

import re
from typing import Annotated, Literal, Self

from pydantic import Field, field_validator, model_validator

from bitwig_agent.protocol.base import StatusArgs, StrictModel, ToolSpec, long_timeout, omitted
from bitwig_agent.protocol.sections import Beat

MAX_NAMED_TRACKS = 64
BAR_SPAN = re.compile(r"\d{1,5}(-\d{1,5})?")
MAX_BAR = 65536

TrackName = Annotated[str, Field(min_length=1, max_length=256)]
Bar = Annotated[int, Field(ge=-MAX_BAR, le=MAX_BAR)]


class BarSpan(StrictModel):
    from_: Bar = Field(alias="from", description="The first song bar.")
    to: Bar = Field(description="The last song bar.")

    @model_validator(mode="after")
    def validate_order(self) -> Self:
        if self.to < self.from_:
            raise ValueError("bars to must not be before from")
        return self


class SongViewArgs(StatusArgs):
    timeoutMs: int = long_timeout()
    level: Literal[0, 1, 2] = omitted(
        description="0: the song map (tempo, meter, key, sections, tracks); 1 (default): plus the bar grid; 2: plus each "
        "track's notes bar by bar. Levels are cumulative."
    )
    bars: str | BarSpan = omitted(
        description='Song bars to show in the bar grid: "33-48", "7" or {from, to} (bar 1 starts at originBeat). A '
        "range past the song is clamped (barsClamped); one outside it is invalid_params."
    )
    tracks: Annotated[list[TrackName], Field(min_length=1, max_length=MAX_NAMED_TRACKS)] = omitted(
        description="Only these tracks (exact names) in the bar grid's layers; the song map and the chords stay whole."
    )
    maxNotes: int = omitted(
        ge=1,
        le=100000,
        description="Level 2: the most notes shown (default 2000). Past it the result is cut at a bar line and "
        "truncated {shown, total, nextBars} names the bars left out; narrow with bars and tracks.",
    )
    originBeat: Beat = omitted(
        description="The project beat where song bar 1 starts (default 0; 4 for a one-bar 4/4 lead-in, which is then "
        "bar 0)."
    )

    @field_validator("bars")
    @classmethod
    def validate_bars(cls, value: str | BarSpan) -> str | BarSpan:
        if isinstance(value, str):
            if not BAR_SPAN.fullmatch(value):
                raise ValueError('bars is "A-B", "A" or {from, to}')
            first, _, last = value.partition("-")
            if last and int(last) < int(first):
                raise ValueError("bars to must not be before from")
        return value


SONG_VIEW_DESCRIPTION = (
    "The open project as one bar-anchored, deterministic view, read only (tracks.list, arranger.list, notes.get of each "
    "arranger instrument clip, devices.list, the transport tempo and time-signature lanes, project.key.get; nothing "
    "is written or selected). Level 0 is the song map: tempo (and tempo changes), time signature, originBeat, the "
    "declared key (project.key.get) and the estimated key (project.harmony), sections (cue markers as bars, length "
    "and power-of-two multiple from project.phrases) and every track (type, group parent, mute, drums). Level 1 adds "
    "the bar grid: equal neighbouring bars merged into ranges with the section, the layers that sound (each with its "
    "track ref and the clip refs that sound in the range) and per bar the chord (name, Roman numeral, bass degree "
    "from project.harmony) and onsets per beat (project.density). Level 2 adds each track's notes bar by bar "
    "(beat from the bar start, pitch, duration, velocity, chance and velocitySpread when set) with the clip ref, "
    "content beat and loop pass each note comes from (alias is unknown: Bitwig lists no pattern identity) and the "
    "notes off the 1/64 grid under offGrid; maxNotes cuts at a bar line (truncated.nextBars). Muted tracks are shown and flagged (mute), while "
    "the chords and onsets leave them out. Bars come from originBeat and the song's one time signature. Nothing "
    "unreadable is shown as empty: an element that could not be read is {unknown: reason} and listed in "
    "source.unknown with the read, reason and next; source.complete says whether every read was whole. A failing "
    "tracks.list or arranger.list is an error carrying that read's next. source.viewHash is the SHA-256 of the "
    "canonical JSON of the view: the same project state gives the same hash. The reads are not atomic: a project "
    "edited meanwhile can tear the view, so compare viewHash before and after when it matters. format=text is the "
    "read-only text view; it is never input, write with the refs in the JSON."
)

SPECS: dict[str, ToolSpec] = {
    "song.view": ToolSpec(
        SongViewArgs,
        SONG_VIEW_DESCRIPTION,
        True,
        examples=({}, {"level": 0}, {"level": 2, "bars": "5-8", "tracks": ["Lead"], "originBeat": 4}),
        host=False,
        views=("text",),
        summary="The open project as one bar-anchored, deterministic read-only view: song map (tempo, meter, "
        "declared and estimated key, sections, tracks) and the bar grid (section, layers with clip refs, chord, "
        "onsets per bar) and, at level 2, each track's notes bar by bar (maxNotes cuts at a bar line), with "
        "source.unknown for anything unreadable and a viewHash. Paged by bars and tracks; format=text is the text view.",
    ),
}

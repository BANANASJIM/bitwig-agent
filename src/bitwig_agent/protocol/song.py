from __future__ import annotations

import json
import re
from typing import Annotated, Any, Literal, Self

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
    "read-only text view; it is never input, write with the refs in the JSON. format=intent is the view as an intent "
    "document (help song.intent), for what the level shows: the song map, at level 1 the layers and chords, at level 2 the exact notes."
)

SPECS: dict[str, ToolSpec] = {
    "song.view": ToolSpec(
        SongViewArgs,
        SONG_VIEW_DESCRIPTION,
        True,
        examples=({}, {"level": 0}, {"level": 2, "bars": "5-8", "tracks": ["Lead"], "originBeat": 4}),
        host=False,
        views=("text", "intent"),
        summary="The open project as one bar-anchored, deterministic read-only view: song map (tempo, meter, "
        "declared and estimated key, sections, tracks) and the bar grid (section, layers with clip refs, chord, "
        "onsets per bar) with source.unknown for anything unreadable and a viewHash. Paged by bars and tracks.",
    ),
}


# --- intent v1 (decision 0010): the document song.diff compares with the view and format=intent emits ---

INTENT_VERSION = 1
BAR_KEY = re.compile(r"-?\d{1,5}(-\d{1,5})?")
PITCH_NAME = re.compile(r"[A-G](#|b)?-?\d")
KEY_SPEC = re.compile(r"[A-G](#|b)?:[a-z_]+")
SECTION_BARS = re.compile(r"-?\d{1,5}(-\d{1,5})?")
MAX_INTENT_ENTRIES = 4096

Source = Annotated[str, Field(min_length=1, max_length=256)]
Pitch = Annotated[int, Field(ge=0, le=127)] | Annotated[str, Field(pattern=PITCH_NAME.pattern)]
BarKey = Annotated[str, Field(pattern=BAR_KEY.pattern, max_length=16)]
IntervalBeats = Annotated[float, Field(ge=0, le=65536)]
Range = Annotated[list[float], Field(min_length=2, max_length=2)]
IntRange = Annotated[list[int], Field(min_length=2, max_length=2)]


INTENT_EXAMPLE = {
    "intent": INTENT_VERSION,
    "timeline": {"originBeat": 4},
    "song": {"bpm": 150, "timeSignature": "4/4", "key": "F:ionian", "bars": 8},
    "sections": [{"name": "verse", "bars": "1-4"}, {"name": "pre", "bars": "5-8"}],
    "tracks": {"Lead": {"kind": "instrument"}, "Drums": {"kind": "instrument", "drums": True}},
    "bars": {"5-8": {"layers": ["Drums", "Lead"]}, "1": {"chord": "F"}},
    "notes": {
        "Lead": {
            "exact": {"5": [{"beat": 0, "pitch": 69, "duration": 1}]},
            "rules": {"7-8": {"scale": "F:ionian", "range": [65, 84], "onsetsPerBar": [4, 8], "grid": "1/16"}},
        }
    },
}


def ordered(pair: list[float] | list[int]) -> list[float] | list[int]:
    if pair[0] > pair[1]:
        raise ValueError("a range is [low, high]")
    return pair


class IntentModel(StrictModel):
    source: Source | None = omitted(
        description='Where the target comes from ("Aiobahn p50", "user"); the diff echoes it.'
    )


class IntentTimeline(StrictModel):
    originBeat: Beat = omitted(description="The project beat where song bar 1 starts (as song.view originBeat).")


class IntentSong(IntentModel):
    bpm: float | None = omitted(gt=0, le=999, description="Tempo, compared within 0.01.")
    timeSignature: str | None = omitted(pattern=r"\d{1,2}/\d{1,2}", description='Such as "4/4".')
    key: str | None = omitted(pattern=KEY_SPEC.pattern, description='The declared key, "F:ionian".')
    bars: int | None = omitted(ge=0, le=MAX_BAR, description="Song length in whole bars.")


class IntentSection(IntentModel):
    name: str = Field(min_length=1, max_length=256, description="The cue marker name.")
    bars: str = Field(pattern=SECTION_BARS.pattern, description='Song bars the section covers, "5-8" or "5".')


class IntentTrack(IntentModel):
    kind: str | None = omitted(
        min_length=1,
        max_length=32,
        description="The track type as song.view shows it, any case (instrument, group, ...).",
    )
    drums: bool | None = omitted(description="Whether it is a drum machine track.")
    role: str | None = omitted(max_length=256, description="A free label, never checked.")


class IntentBar(IntentModel):
    layers: Annotated[list[TrackName], Field(max_length=MAX_INTENT_ENTRIES)] = omitted(
        description="The complete set of tracks that sound in these bars."
    )
    chord: str | None = omitted(
        min_length=1,
        max_length=64,
        description='A chord symbol ("F", "Dm7", "Bb/D"): its tones against the bar\'s chord.',
    )


class IntentNote(StrictModel):
    beat: float = Field(ge=0, le=65536, description="From the bar start, 0-based.")
    pitch: Pitch = Field(description="MIDI number, or a scientific name where 60 is C4 (Bitwig's UI shows 60 as C3).")
    duration: float = Field(gt=0, le=65536, description="Beats.")
    velocity: int | None = omitted(ge=0, le=127, description="Checked only when given.")
    channel: int | None = omitted(ge=0, le=15, description="Default: any.")


class IntentRule(IntentModel):
    scale: str | None = omitted(pattern=KEY_SPEC.pattern, description="Every pitch class in the mode.")
    range: IntRange | None = omitted(description="[lowest, highest] MIDI pitch.")
    onsetsPerBar: IntRange | None = omitted(description="[min, max] note onsets in each bar.")
    grid: str | None = omitted(pattern=r"1/\d{1,3}", description='Every onset on this grid, such as "1/16".')
    operators: Literal["none"] | None = omitted(description="none: no chance or velocitySpread on any note.")

    @field_validator("range", "onsetsPerBar")
    @classmethod
    def validate_order(cls, value: list[int] | None) -> list[int] | None:
        return value if value is None else ordered(value)  # type: ignore[return-value]


class IntentNotes(StrictModel):
    exact: dict[BarKey, list[IntentNote]] = omitted(
        max_length=MAX_INTENT_ENTRIES, description="Per bar, the complete note list of that track in that bar."
    )
    rules: dict[BarKey, IntentRule] = omitted(
        max_length=MAX_INTENT_ENTRIES, description="Per bar or range: constraints."
    )


class IntentParameter(StrictModel):
    device: str | int = Field(description="A device by name or chain position.")
    name: str | None = omitted(max_length=256, description="The parameter name.")
    id: str | None = omitted(max_length=256, description="The parameter id.")


class IntentAutomation(IntentModel):
    parameter: IntentParameter
    bars: str = Field(pattern=SECTION_BARS.pattern)
    direction: Literal["rise", "fall", "flat"] | None = omitted()
    range: Range | None = omitted(description="Normalized [low, high].")

    @field_validator("range")
    @classmethod
    def validate_order(cls, value: list[float] | None) -> list[float] | None:
        return value if value is None else ordered(value)  # type: ignore[return-value]


class IntentDevice(StrictModel):
    name: str = Field(min_length=1, max_length=256)


class IntentSidechain(StrictModel):
    device: str = Field(min_length=1, max_length=256)
    from_: TrackName = Field(alias="from", description="The source track.")


class IntentMix(IntentModel):
    devices: Annotated[list[IntentDevice], Field(max_length=MAX_INTENT_ENTRIES)] = omitted(
        description="An ordered subsequence of the chain."
    )
    automation: Annotated[list[IntentAutomation], Field(max_length=MAX_INTENT_ENTRIES)] = omitted()
    sidechain: IntentSidechain | None = omitted()


class IntentEnergy(IntentModel):
    section: str = Field(min_length=1, max_length=256)
    vsSection: str = Field(min_length=1, max_length=256)
    deltaLu: Range = Field(description="[low, high] loudness difference in LU.")

    @field_validator("deltaLu")
    @classmethod
    def validate_order(cls, value: list[float]) -> list[float]:
        return ordered(value)  # type: ignore[return-value]


class IntentTolerance(StrictModel):
    onsetBeats: float | None = omitted(ge=0, le=4)
    durationBeats: float | None = omitted(ge=0, le=16)
    velocity: int | None = omitted(ge=0, le=127)
    parameter: float | None = omitted(ge=0, le=1)


class Intent(StrictModel):
    """An intent document: every field but `intent` is optional, and an absent field is no expectation."""

    intent: Literal[1] = Field(description="The schema version.")
    timeline: IntentTimeline | None = omitted()
    song: IntentSong | None = omitted()
    sections: Annotated[list[IntentSection], Field(max_length=MAX_INTENT_ENTRIES)] = omitted(description="Level 0.")
    tracks: dict[TrackName, IntentTrack] = omitted(max_length=MAX_INTENT_ENTRIES, description="Level 0, by track name.")
    bars: dict[BarKey, IntentBar] = omitted(max_length=MAX_INTENT_ENTRIES, description="Level 1, by bar or range.")
    notes: dict[TrackName | Literal["*"], IntentNotes] = omitted(
        max_length=MAX_INTENT_ENTRIES, description='Level 2, by track name ("*": every track).'
    )
    mix: dict[TrackName, IntentMix] = omitted(max_length=MAX_INTENT_ENTRIES, description="Level 3, by track name.")
    energy: Annotated[list[IntentEnergy], Field(max_length=MAX_INTENT_ENTRIES)] = omitted(
        description="Needs a render: relative loudness between sections."
    )
    tolerance: IntentTolerance | None = omitted(description="Defaults for this document; the code holds none.")


def intent_schema() -> dict[str, Any]:
    return Intent.model_json_schema(by_alias=True)


INTENT_HELP = (
    "An intent is the JSON document an agent writes before building and song.diff compares with song.view: "
    '{"intent": 1} plus any of timeline, song, sections, tracks, bars, notes, mix, energy and tolerance, each '
    "optional (an absent field is no expectation; unknown fields are invalid_params). Tracks are matched by name. "
    'Bar keys are song bars, "5" or "5-8" (bar 1 starts at timeline.originBeat). Notes are the ordinary note '
    "records with beat 0-based from the bar start; pitch is a MIDI number or a name where 60 is C4 (Bitwig's UI "
    "shows 60 as C3). An exact bar is the track's complete note list for that bar; rules (scale, range, "
    "onsetsPerBar, grid, operators) say what a generative build must satisfy instead of notes. Any target may "
    "carry a source, echoed by the diff. song.view format=intent emits the open project as such a document, to "
    "lock what is good. Example: "
    + json.dumps(INTENT_EXAMPLE, separators=(",", ":"))
    + " JSON schema: "
    + json.dumps(intent_schema(), separators=(",", ":"), sort_keys=True)
)

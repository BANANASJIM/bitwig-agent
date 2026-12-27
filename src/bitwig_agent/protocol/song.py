from __future__ import annotations

import json
import re
from typing import Annotated, Any, Literal, Self

from pydantic import AfterValidator, Field, field_validator, model_validator

from bitwig_agent.protocol.analysis import RUN_ID
from bitwig_agent.protocol.annotations import READ
from bitwig_agent.protocol.audio import audio_path, wav_path
from bitwig_agent.protocol.base import (
    SNAPSHOT_FILE_DESCRIPTION,
    LocalPath,
    Nonempty,
    StatusArgs,
    StrictModel,
    ToolSpec,
    long_timeout,
    omitted,
    validate_local_path,
)
from bitwig_agent.protocol.sections import Beat

TIME_SIGNATURE = re.compile(r"^[1-9][0-9]?(?:\+[1-9][0-9]?)*/[1-9][0-9]?(?:,[1-9][0-9]?)?$")
MAX_NAMED_TRACKS = 64
BAR_SPAN = re.compile(r"(-?\d{1,5})(?:-(-?\d{1,5}))?")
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


def check_bars(value: str | BarSpan) -> str | BarSpan:
    if isinstance(value, str):
        match = BAR_SPAN.fullmatch(value)
        if not match:
            raise ValueError('bars is "A-B", "A" or {from, to}')
        first, last = match.groups()
        if last is not None and int(last) < int(first):
            raise ValueError("bars to must not be before from")
    return value


def check_bar_key(value: str) -> str:
    check_bars(value)
    return value


class SongViewArgs(StatusArgs):
    timeoutMs: int = long_timeout()
    level: Literal[0, 1, 2, 3] = omitted(
        description="0: the song map (tempo, meter, key, sections, tracks); 1 (default): plus the bar grid; 2: plus each "
        "track's notes bar by bar; 3: plus the mix (fader, pan, sends, devices with bypass and sidechain source, "
        "automation shape per section). Levels are cumulative."
    )
    bars: str | BarSpan = omitted(
        description='Song bars to show in the bar grid: "33-48", "7" or {from, to} (bar 1 starts at originBeat). A '
        "range past the song is clamped (barsClamped); one outside it is invalid_params."
    )
    tracks: Annotated[list[TrackName], Field(min_length=1, max_length=MAX_NAMED_TRACKS)] = omitted(
        description="Only these tracks (exact names) in the bar grid's layers and the mix; the song map and the chords "
        "stay whole."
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
    file: LocalPath = omitted(description=SNAPSHOT_FILE_DESCRIPTION)

    @field_validator("bars")
    @classmethod
    def validate_bars(cls, value: str | BarSpan) -> str | BarSpan:
        return check_bars(value)


SONG_VIEW_DESCRIPTION = (
    "The open project (or a saved project.read JSON file with file, offline with no host) as one bar-anchored, deterministic view, read only (tracks.list, arranger.list, notes.get of each "
    "arranger instrument clip, devices.list, the transport tempo and time-signature lanes, project.key.get; nothing "
    "is written or selected). Level 0 is the song map: tempo (and tempo changes), time signature, originBeat, the "
    "declared key (project.key.get) and the estimated key (project.harmony), sections (cue markers as bars, length "
    "and power-of-two multiple from project.phrases), markers (every cue marker with its beat and ref, also one that is no section such as an End marker at or after the song end) and every track (type, group parent, mute, drums). Level 1 adds "
    "the bar grid: equal neighbouring bars merged into ranges with the section, the layers that sound (each with its "
    "track ref and the clip refs that sound in the range) and per bar the chord (name, Roman numeral, bass degree "
    "from project.harmony) and onsets per beat (project.density). Level 2 adds each track's notes bar by bar "
    "(beat from the bar start, pitch, duration, velocity, chance and velocitySpread when set) with the clip ref, "
    "content beat and loop pass each note comes from (alias is unknown: Bitwig lists no pattern identity) and the "
    "notes off the 1/64 grid under offGrid; maxNotes cuts at a bar line (truncated.nextBars). Level 3 adds mix, per "
    "track: volume, pan and sends (tracks.get), the root devices with bypass (devices.list enabled, falling back to devices.get when omitted) and sidechain components "
    "with their source (devices.sidechain.get), and each automation lane's shape per section (direction rise, fall or "
    "flat, start, end, min, max, ramp into the section's end, from automation.lanes.list and automation.points.get; "
    "a lane cut at the read's cap or without a parameter ref is {unknown}). Muted tracks are shown and flagged (mute), while "
    "the chords and onsets leave them out. Bars come from originBeat and the song's one time signature. Nothing "
    "unreadable is shown as empty: an element that could not be read is {unknown: reason} and listed in "
    "source.unknown with the read, reason and next; source.complete says whether every read was whole. A failing "
    "tracks.list or arranger.list is an error carrying that read's next. source.viewHash is the SHA-256 of the "
    "canonical JSON of the view: the same project state gives the same hash. The reads are not atomic: a project "
    "edited meanwhile can tear the view, so compare viewHash before and after when it matters. format=text is the "
    "read-only text view; it is never input, write with the refs in the JSON. format=intent is the view as an intent "
    "document (help song.intent), for what the level shows: the song map, at level 1 the layers and chords, at level 2 the exact notes, at level 3 the "
    "mixer volume, pan and sends, device names, sidechain sources and automation shapes (device, track and send parameters). "
    "Details. Bar 1 starts at originBeat with one meter (the first time signature of the transport lane; changes are listed under source.unknown). "
    "Layers: a track sounds by its notes (instrument track) or its clips; silent bars before bar 1 (a lead-in) are left out; bars past the song are clamped (barRange {from, to, songBars [first, last bar of the song], clamped}) and tracks narrows only the layers, not chords and onsets. "
    "Notes: a note belongs to the bar it starts in, beat 0-based from that bar's start, pitch MIDI with 60 = C4 in text (Bitwig's UI shows C3), contentBeat is the beat inside the clip content that notes.set addresses; a fix in looped content changes every pass and a fix in an aliased clip other clips too; a clip whose notes.get failed is listed in its track's unknown, never as no notes; text view lines are |bar| pitch@beat:duration with !velocity unless 100, ?chance, ~spread, beats counted from 1. "
    "Mix: devices is the root chain [{name, ref, type, index, bypass, sidechains}] (bypass is devices.list's enabled inverted, falling back to devices.get only when a row omits enabled; sidechains carry ref, label, kind, kinds, writable, source, sourceName); a lane's unknown is the failed read's message, truncated (automation.points.get returned fewer points than the lane counts) or no_parameter_ref; a chain, bypass, sidechain or lane list that could not be read is {unknown: reason} and listed in source.unknown; a failing tracks.get is the error it answered. "
    "Fail closed: a chord is {unknown: unsupported_platform} when the analysis extra is missing, and a layer whose clip notes could not be read, with nothing else of the track sounding, is {unknown: 'notes'}; a clip read only in part still contributes its notes and chords and sets source.complete false with partialClips; source.unknown [{element, method, reason, next?}]; source.complete is false when any read was cut or unknown (partialClips, an unobserved lane, ramps or meter changes the model does not follow). "
    "Determinism: tracks in tracks.list order, clips by start, notes by (start, channel, pitch); no randomness or clock; viewHash hashes sorted-key canonical JSON with floats at nine decimals; source.reads {total, byMethod} counts the acquisition's reads. "
    "format=intent locks only what the level shows and what is readable (an unknown layer, a track whose notes are unknown, an unknown chord or a chord symbol that does not read back to the same tones is left out), carries no tolerances, and a windowed view gives a windowed skeleton; when cut at maxNotes it carries truncated {shown, total, nextBars} and those bars carry no expectation; chords are symbols such as Dm, Bb, Dm/F; it is a starting point to edit, not a write. "
    "Offline: with file, reads are replayed from the saved project.read JSON (one page or a list of pages) with no host; reads absent from the file (such as project.key.get, or devices.get at level 3) appear as {unknown: 'not_in_file'} unless present in the file, and a missing or unusable backbone or mixer read is invalid_file."
)

SPECS: dict[str, ToolSpec] = {
    "song.view": ToolSpec(
        SongViewArgs,
        SONG_VIEW_DESCRIPTION,
        True,
        examples=(
            {},
            {"level": 0},
            {"level": 2, "bars": "5-8", "tracks": ["Lead"], "originBeat": 4},
            {"file": "/home/me/project-read.json"},
        ),
        host=False,
        views=("text", "intent"),
    ),
}


# --- intent v1 (decision 0010): the document song.diff compares with the view and format=intent emits ---

INTENT_VERSION = 1
BAR_KEY = re.compile(r"^-?\d{1,5}(--?\d{1,5})?$")
PITCH_NAME = re.compile(r"^[A-G](#|b)?-?\d$")
KEY_SPEC = re.compile(r"^[A-G](#|b)?:[a-z_]+$")
DB_STRING = re.compile(r"^[ \t]*(?:[+-]?\d+(?:\.\d+)?|-[ \t]*(?:[iI][nN][fF]|∞))[ \t]*[dD][bB][ \t]*$")
SECTION_BARS = BAR_KEY
MAX_INTENT_ENTRIES = 4096

Source = Annotated[str, Field(min_length=1, max_length=256)]
Pitch = Annotated[int, Field(ge=0, le=127)] | Annotated[str, Field(pattern=PITCH_NAME.pattern)]
BarKey = Annotated[str, Field(pattern=BAR_KEY.pattern, max_length=16), AfterValidator(check_bar_key)]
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
    timeSignature: str | None = omitted(pattern=TIME_SIGNATURE.pattern, description='Such as "4/4" or "3+3+2/8".')
    key: str | None = omitted(pattern=KEY_SPEC.pattern, description='The declared key, "F:ionian".')
    bars: int | None = omitted(ge=0, le=MAX_BAR, description="Song length in whole bars.")


class IntentSection(IntentModel):
    name: str = Field(min_length=1, max_length=256, description="The cue marker name.")
    bars: Annotated[
        str,
        Field(pattern=SECTION_BARS.pattern, description='Song bars the section covers, "5-8" or "5".'),
        AfterValidator(check_bar_key),
    ]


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
    grid: str | None = omitted(pattern=r"^1/\d{1,3}$", description='Every onset on this grid, such as "1/16".')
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


class IntentLevel(StrictModel):
    db: float | None = omitted(ge=-120, le=24, description="Target level in dB.")
    value: float | None = omitted(ge=0, le=1, description="Target normalized level 0..1.")

    @model_validator(mode="after")
    def validate_unit(self) -> Self:
        if (self.db is None) == (self.value is None):
            raise ValueError("give db or value, not both")
        return self


LevelTarget = Annotated[float, Field(ge=-120, le=24)] | Annotated[str, Field(pattern=DB_STRING.pattern)] | IntentLevel


class IntentSend(StrictModel):
    name: Nonempty | None = omitted(description="Send name or destination effect track name.")
    target: Nonempty | None = omitted(description="Destination effect track name.")
    level: LevelTarget | None = omitted(
        description="Send level: normalized 0..1, dB (<0 or >1), '-12 dB'/'-inf dB', or {db|value}."
    )
    enabled: bool | None = omitted(description="Whether the send is enabled.")
    preFader: bool | None = omitted(description="Whether the send is pre-fader.")

    @model_validator(mode="after")
    def validate_send(self) -> Self:
        if (self.name is None) == (self.target is None):
            raise ValueError("give name or target on a send, not both")
        if self.level is None and self.enabled is None and self.preFader is None:
            raise ValueError("a send needs level, enabled or preFader")
        return self


class IntentParameter(StrictModel):
    device: str | int | None = omitted(
        description="A device by name or chain position; omit for track-owned or send parameters."
    )
    send: str | int | None = omitted(
        description="A send by name, destination effect track name, or index for send-level automation."
    )
    name: str | None = omitted(max_length=256, description="The parameter name.")
    id: str | None = omitted(max_length=256, description="The parameter id.")

    @model_validator(mode="after")
    def validate_owner(self) -> Self:
        if self.device is not None and self.send is not None:
            raise ValueError("give device or send, not both")
        if self.device is None and self.send is None and self.name is None and self.id is None:
            raise ValueError("a track parameter needs name or id")
        return self


class IntentAutomation(IntentModel):
    parameter: IntentParameter
    bars: Annotated[str, Field(pattern=SECTION_BARS.pattern), AfterValidator(check_bar_key)]
    direction: Literal["rise", "fall", "flat"] | None = omitted(
        description="The lane's value at the end of the bars against its value at their start, within tolerance.parameter."
    )
    range: Range | None = omitted(description="Normalized [low, high]: the lane's lowest and highest value there.")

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
    volume: LevelTarget | None = omitted(
        description="Track fader level: normalized 0..1, dB (<0 or >1), '-6 dB'/'-inf dB', or {db|value}."
    )
    pan: Annotated[float, Field(ge=-1, le=1)] | None = omitted(
        description="Track pan position: -1 (left) .. 0 (centre) .. 1 (right)."
    )
    sends: dict[TrackName, LevelTarget] | Annotated[list[IntentSend], Field(max_length=MAX_INTENT_ENTRIES)] | None = (
        omitted(description="Track sends: {name: level} or [{name|target, level?, enabled?, preFader?}].")
    )
    devices: Annotated[list[IntentDevice], Field(max_length=MAX_INTENT_ENTRIES)] = omitted(
        description="An ordered subsequence of the chain."
    )
    automation: Annotated[list[IntentAutomation], Field(max_length=MAX_INTENT_ENTRIES)] = omitted()
    sidechain: IntentSidechain | None = omitted(
        description="Single sidechain expectation; mutually exclusive with sidechains."
    )
    sidechains: Annotated[list[IntentSidechain], Field(min_length=1, max_length=MAX_INTENT_ENTRIES)] = omitted(
        description="Multiple sidechain expectations on this track; mutually exclusive with sidechain."
    )

    @model_validator(mode="after")
    def validate_sidechains(self) -> Self:
        if self.sidechain is not None and self.sidechains is not None:
            raise ValueError("give sidechain or sidechains, not both")
        return self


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
    levelDb: float | None = omitted(ge=0, le=48)
    pan: float | None = omitted(ge=0, le=2)


class IntentTruncated(StrictModel):
    """Set by song.view format=intent when the view was cut at a bar line (maxNotes): the lock is partial."""

    shown: int = Field(ge=0, description="Notes locked.")
    total: int = Field(ge=0, description="Notes in the view's span.")
    nextBars: str = Field(max_length=16, description="The bars left out of notes.exact: no expectation there.")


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
        description="Relative integrated loudness between sections in LU; compared when song.diff receives audioPath or analyzeTreeRun."
    )
    tolerance: IntentTolerance | None = omitted(description="Defaults for this document; the code holds none.")
    truncated: IntentTruncated | None = omitted(
        description="A partial lock: the export was cut at a bar line, so the bars in nextBars are not expected "
        "(absent means no expectation; the diff ignores this field). Export again with bars/maxNotes to lock them."
    )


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
    "carry a source, echoed by the diff. mix, by track name: volume (normalized 0..1, dB, '-6 dB' or {db|value}), "
    "pan (-1..1), sends ({name: level} or [{name|target, level?, enabled?, preFader?}]), devices (names, an ordered subsequence of the root "
    "chain), sidechain ({device, from}) or sidechains ([{device, from}]), and automation ({parameter: {device or send or track id/name, name or id}, bars, direction rise|fall|flat, range [lowest, highest] normalized}: the lane's first and "
    "last value give the direction, its lowest and highest the range, within tolerance.parameter). energy ([{section, vsSection, deltaLu: [low, high]}]) compares section integrated LUFS differences when song.diff receives audioPath or analyzeTreeRun. song.view format=intent emits the open project as such a document, to "
    "lock what is good. Example: "
    + json.dumps(INTENT_EXAMPLE, separators=(",", ":"))
    + " JSON schema: "
    + json.dumps(intent_schema(), separators=(",", ":"), sort_keys=True)
)


# --- song.diff ---

DEFAULT_FINDINGS = 100


class SongDiffArgs(StatusArgs):
    timeoutMs: int = long_timeout()
    intent: Intent = Field(description="The intent document (help song.intent); the CLI takes --intent @intent.json.")
    levels: Annotated[list[Literal[0, 1, 2, 3]], Field(min_length=1, max_length=4)] = omitted(
        description="Which levels to compare (default [0, 1, 2, 3]): 0 the song map, 1 the bar grid (layers, chords), "
        "2 the notes, 3 the mix (volume, pan, sends, devices, sidechains, automation). energy is compared when audioPath or analyzeTreeRun is passed and tracks is not set, else listed under summary.notCompared."
    )
    bars: str | BarSpan = omitted(
        description='Only findings in these song bars: "33-48", "7" or {from, to} (bar 1 starts at originBeat).'
    )
    tracks: Annotated[list[TrackName], Field(min_length=1, max_length=MAX_NAMED_TRACKS)] = omitted(
        description="Only findings about these tracks (exact names)."
    )
    originBeat: Beat = omitted(
        description="The project beat where song bar 1 starts; default the intent's timeline.originBeat, else 0."
    )
    limit: int = omitted(ge=1, le=1000, description=f"Findings per page (default {DEFAULT_FINDINGS}).")
    offset: int = omitted(ge=0, le=1000000, description="Findings to skip; the result's truncated.nextOffset.")
    file: LocalPath = omitted(description=f"{SNAPSHOT_FILE_DESCRIPTION} Mutually exclusive with viewFile.")
    viewFile: LocalPath = omitted(
        description="A saved song.view JSON result to compare against instead of the open project: no host is needed. "
        "Mutually exclusive with file."
    )
    audioPath: Nonempty = omitted(
        description="Absolute .wav/.flac master render for intent.energy section loudness comparisons. Mutually exclusive with analyzeTreeRun."
    )
    offsetBeats: Beat = omitted(
        description="Project beat at second 0 of audioPath (default 0). Applies only with audioPath."
    )
    analyzeTreeRun: Annotated[str, Field(pattern=RUN_ID)] = omitted(
        description="A finished project.analyzeTree runId whose rendered master stem supplies intent.energy section loudness measurements. Mutually exclusive with audioPath."
    )
    cacheDir: Nonempty = omitted(
        description="Absolute analyze-tree cache directory for analyzeTreeRun (default $XDG_CACHE_HOME/bitwig-agent/analyze-tree)."
    )

    @field_validator("bars")
    @classmethod
    def validate_bars(cls, value: str | BarSpan) -> str | BarSpan:
        return check_bars(value)

    @field_validator("audioPath")
    @classmethod
    def validate_audio_path(cls, value: str) -> str:
        return audio_path(value)

    @field_validator("cacheDir")
    @classmethod
    def validate_cache_dir(cls, value: str) -> str:
        validate_local_path(value)
        return value

    @model_validator(mode="after")
    def validate_sources(self) -> Self:
        if self.file is not None and self.viewFile is not None:
            raise ValueError("file and viewFile are mutually exclusive")
        if self.audioPath is not None and self.analyzeTreeRun is not None:
            raise ValueError("audioPath and analyzeTreeRun are mutually exclusive")
        if self.cacheDir is not None and self.analyzeTreeRun is None:
            raise ValueError("cacheDir requires analyzeTreeRun")
        if self.offsetBeats is not None and self.audioPath is None:
            raise ValueError("offsetBeats requires audioPath")
        return self


SONG_DIFF_DESCRIPTION = (
    "Compare an intent document (help song.intent) with the open project as song.view reads it (or offline from a saved project.read JSON snapshot with file, or a saved song.view JSON result with viewFile, mutually exclusive, with no host), for levels 0-3, "
    "and return typed findings; read only, nothing is written, and a suggestion is never sent. One acquisition "
    "feeds the comparison (the same reads as song.view, each once). Every comparator is one row of a table: "
    "song.bpm (within 0.01), timeSignature and bars (exact), song.key against the declared key (project.key.get; "
    "the estimated key is shown alongside, never a finding), sections (a cue marker with that name at the start "
    "bar), tracks (kind, drums), bars.layers (the complete set of sounding tracks per bar), bars.chord (the "
    "symbol's tones contained in the bar's chord tones and the same bass, from project.harmony), notes.exact (the "
    "track's complete note list in a bar: a note matches on channel, pitch and an onset within tolerance.onsetBeats, "
    "then duration and, when given, velocity within their tolerances; the rest is missing or extra) and notes.rules "
    "(scale, range, onsetsPerBar, grid, operators), mix.volume (dB or normalized float, within tolerance.levelDb or tolerance.parameter), mix.pan (-1..1, within tolerance.pan), mix.sends (level, enabled, preFader), mix.devices (an ordered subsequence of the root chain by name), "
    "mix.sidechain / mix.sidechains (the named device has a sidechain fed by the track), mix.automation (a device, track or send parameter's "
    "lane over the bars: direction by its first and last value, range by its lowest and highest, within "
    "tolerance.parameter; no lane or no points is missing) and energy (relative integrated LUFS between sections when audioPath or analyzeTreeRun is given). A document with no tolerance compares exactly: the code holds "
    "no defaults. Findings: {id, level, kind, path, bar, expected, actual, tolerance, source, refs, suggestion}, "
    "kind one of missing, extra, different, unknown (the actual could not be read: never a pass, never a failure, "
    "never a suggestion, never retried) or ambiguous (two tracks share a name: refs of both, never a guess). A rule "
    "finding names the rule and the offending notes. suggestion is {calls: [{method, params}], verify, affects, "
    "cost} built only from refs read in this call and validated against the protocol model of each call (pass "
    "calls to batch as written, or null where no single call fixes it: a missing track, a chord, a scale); affects "
    "lists the bars a looped or aliased edit changes. A suggestion that cannot be made well-formed, or might change "
    "data it does not name or cannot take effect, is null with suggestionNote. Suggestions for a missing device or "
    "lane read devices.catalog by name or parameters.list of the device (listed under lookups). The result: summary {total, byLevel, differences, unknown, viewHash, complete, notCompared?}, "
    "findings (ordered by level, bar, id; paged by limit and offset with truncated {shown, total, nextOffset}) and "
    "the view's source. After applying suggestions, run song.diff again: the loop is closed when it has no findings "
    "left or the rest are intent questions. "
    "Details. bars and tracks only narrow which findings are reported; energy is compared when audioPath or analyzeTreeRun is supplied without a tracks filter (else listed under summary.notCompared) and a mix left out of levels is listed under summary.notCompared; a mix raises the view to level 3; originBeat defaults to the intent's timeline.originBeat, else 0. "
    "Comparators: a section after the song's end is unknown (the view lists only sections inside the song); tracks match by name (a name no track has is one missing finding L0.track.<name>, a name two tracks share one ambiguous finding with candidates; neither is compared further); mix.devices: a missing name is missing, one not after the device matched before it is different, extra devices are allowed; mix.sidechain: no device of that name is missing, a source set to another track is different; mix.automation compares the lane's value at the start and end of the bars (rise/fall beyond tolerance.parameter, else flat) and its lowest and highest, at the metric's four decimals; no lane or a lane without points is missing, a lane the view could not shape is unknown; flats are written Bb, Dm/F; note onsets are paired by an optimal assignment per pitch and channel. Where intent entries overlap (exact notes and rules alike) a named track beats \"*\", then the narrower bar key wins. Without a tolerance the comparison is exact to float noise; bpm is the one fixed rule (0.01). "
    "Findings also carry the comparator's fields (missing/extra names for layers, rule for rules, reason for unknown, provenance, suggestionNote, suggestedBy); source echoes the intent target's. A clip that could not be read whole (notes.get incomplete, partialClips, or failed) makes the notes, layers and chords of the bars it overlaps unknown. "
    "Suggestions are built only from refs and values read in this call and nothing is sent: the calls are project.key.set, markers.insert (markers.delete first for a marker at the wrong bar; not at a beat where another section already starts), notes.set (addressed by clip ref and content beat; a range with pitches and no notes deletes an extra note; chance/velocitySpread null clears an operator), clips.insert (one clip for a bar no clip lies under, carried by the first missing note of the bar; the others say suggestedBy) and, at level 3, devices.insert (after the device matched before it or at start, with the one devices.catalog row named exactly so), devices.sidechain.set (the one writable sidechain component, expect the current source, source kind kept when the component accepts it, else the first of post_fader, pre_fader, track_notes it accepts) and automation.points.set (a linear point at the first bar and a hold point a tick before the next bar line, replacing the points in range, expect.pointsHash of the lane; a missing lane is addressed by its parameters.list ref). There is none for a missing track, layer, chord or a rule other than operators, nor for a note whose clip holds no note in that bar. A suggestion is withheld, with suggestionNote, when it cannot be made well-formed, when the edited clip's content equals another clip's (aliasCandidates; fix by clips.transform makeUnique and diff again), when a delete would take another note (another channel, or muted) at the same beat and pitch, when a note or longer duration would cross the end of a loop pass, and at level 3 for a device inserted after one that is missing too or into a full 16-device window, a catalog or parameter list that does not name exactly one row, a lane with automation clips, a missing range, a flat direction over a range spanning values, a sidechain component not writable or ambiguous, and a track that would feed itself. A note is placed through the clip's play start and loop passes, and affects lists every bar that content sounds in. "
    "Offline: with file, reads and lookups replay from the saved project.read JSON with no host; with viewFile, the saved song.view JSON is compared directly (its level must cover the intent, an explicit originBeat must match, and for level 1+ a windowed barRange fails closed with invalid_file unless bars stays within the covered range or extends only past an already-covered song edge), clip-placement edit suggestions are withheld and level 3 automation comparisons on present lanes report unknown with reason not_in_file."
)

SPECS["song.diff"] = ToolSpec(
    SongDiffArgs,
    SONG_DIFF_DESCRIPTION,
    True,
    examples=(
        {"intent": {"intent": 1, "song": {"bpm": 150}}},
        {"intent": INTENT_EXAMPLE, "levels": [0, 1, 2], "bars": "5-8", "tracks": ["Lead"]},
        {"intent": {"intent": 1, "song": {"bpm": 150}}, "file": "/home/me/project-read.json"},
        {"intent": {"intent": 1, "song": {"bpm": 150}}, "viewFile": "/home/me/song-view.json"},
    ),
    host=False,
)


# --- song.beatRelay ---

DEFAULT_RELAY_FINDINGS = 20
DEFAULT_RELAY_POSITIONS = 16
RELAY_GRID_STEPS = {"1/4": 1, "1/8": 2, "1/12": 3, "1/16": 4, "1/24": 6}  # grid cells per beat
DEFAULT_RELAY_GRID = "1/16"
DEFAULT_TOLERANCE_BEATS = 0.125
DEFAULT_LOOKBACK_BARS = 4
DEFAULT_STEADY_SHARE = 0.75
DEFAULT_MIN_RUN = 2
DEFAULT_MIN_VELOCITY = 1


class SongBeatRelayArgs(StatusArgs):
    timeoutMs: int = long_timeout()
    tracks: Annotated[list[TrackName], Field(min_length=1, max_length=MAX_NAMED_TRACKS)] = Field(
        description="The tracks that carry the beat (hats, kick, snare, perc, ...): exact names, or a track id where "
        "two tracks share a name. A name or track given twice is refused."
    )
    bars: str | BarSpan = omitted(
        description='Song bars to report findings in: "33-48", "7" or {from, to}; bars past the song are cut to it. '
        "Default: the whole song. The relay is found over the whole song either way; a finding is listed when its "
        "window meets these bars."
    )
    grid: Literal["1/4", "1/8", "1/12", "1/16", "1/24"] = omitted(
        description=f"The grid an onset is placed on (default {DEFAULT_RELAY_GRID}; 1/12 and 1/24 are triplet "
        "eighths and sixteenths). A grid that does not divide the bar evenly is refused with the grids that do."
    )
    originBeat: Beat = omitted(description="The project beat where song bar 1 starts (default 0, as song.view).")
    file: LocalPath = omitted(description=SNAPSHOT_FILE_DESCRIPTION)
    stems: dict[TrackName, str] = omitted(
        description="Per track (a name only one track has, or a track id), a stem WAV rendered from project beat 0: "
        "every run of that track counts the onsets audio.analyze finds in the run's window, each onset moved to its "
        "first sample (hits mode) and counted when that frame lies in the window's frames, start included, end not."
    )
    event: str = omitted(description="Only the finding with this id (ids stay the same across bars, paging and rank).")
    toleranceBeats: float = omitted(
        ge=0,
        le=1,
        description=f"An onset farther than this from the nearest grid position is off the grid and not counted "
        f"(default {DEFAULT_TOLERANCE_BEATS}: swung sixteenths stay on the grid).",
    )
    minVelocity: int = omitted(
        ge=1,
        le=127,
        description=f"Notes softer than this (ghost notes) do not count as sounding (default {DEFAULT_MIN_VELOCITY}).",
    )
    lookbackBars: int = omitted(
        ge=2,
        le=64,
        description=f"A position's usual coverage is its coverage in this many previous bars (default {DEFAULT_LOOKBACK_BARS}).",
    )
    steadyShare: float = omitted(
        gt=0,
        le=1,
        description=f"A position is expected when at least this share of the previous bars covered it (default {DEFAULT_STEADY_SHARE}).",
    )
    minRun: int = omitted(
        ge=1,
        le=1024,
        description=f"Consecutive expected positions without an onset that make a finding (default {DEFAULT_MIN_RUN}).",
    )
    limit: int = omitted(ge=1, le=1000, description=f"Findings per page (default {DEFAULT_RELAY_FINDINGS}).")
    offset: int = omitted(ge=0, le=1000000, description="Findings to skip; the result's truncated.nextOffset.")
    positionLimit: int = omitted(
        ge=1,
        le=1000,
        description=f"Positions per run in missedAt and soundingAt (default {DEFAULT_RELAY_POSITIONS}).",
    )
    positionOffset: int = omitted(
        ge=0, le=1000000, description="Positions to skip in missedAt and soundingAt; their truncated.nextOffset."
    )

    @field_validator("bars")
    @classmethod
    def validate_bars(cls, value: str | BarSpan) -> str | BarSpan:
        return check_bars(value)

    @field_validator("stems")
    @classmethod
    def validate_stems(cls, value: dict[str, str]) -> dict[str, str]:
        for path in value.values():
            wav_path(path)
        return value


SONG_BEAT_RELAY_DESCRIPTION = (
    "Who sounds on each beat, and where a steadily covered beat goes uncovered: the beat relay of the named beat tracks. "
    "Read only, over the notes song.view reads (or a saved project.read file); nothing is written or rendered. "
    "The relay is found over the whole song, from the bar of the first onset to the song end (analyzed); bars only "
    "chooses which findings are listed, so the same finding has the same id, window and counts in any bars. "
    "Every onset of a named track (a note start, softer than minVelocity left out) is snapped to the nearest grid "
    "position, half a position to the later one; one farther than toleranceBeats is off the grid and not counted. "
    "Per track, tracks[] gives onsets, offGrid, merged (onsets that share a position with another) and maxSnapErrorBeats "
    "(offGrid 0 alone does not prove the notes sit on the grid). Each position in the bar learns its usual coverage from "
    "the same position in the previous lookbackBars bars: it is expected when at least steadyShare of them had an onset. "
    "A run is minRun or more expected positions in a row without an onset; while it is open the expectation comes from the "
    "bars before it, so a long stop is one run, and afterwards from the real history again, short misses included. This "
    "runs for the union of the tracks (none of them sounds where together they usually do) and for each track alone. A "
    "clip whose notes were read only in part (source.partialClips) is unknown: never a miss, and it ends a run "
    "(endedBy unknown). Runs whose windows overlap are one finding: {id, rank, from, to (bar:beat of the first and last "
    "missed position, beats counted from 1), startBeat, endBeat (the window, half open, holding every missed position), "
    "stopped [{track, ref, missed, steadiness, onsets (note starts in its window), priorOnsetsPerBar (in the lookbackBars "
    "bars before), runs}] (tracks that broke their own pattern), "
    "union [run] (positions no track covered), continued [{track, onsets}], sounding {before (tracks with an onset from "
    "beforeFromBeat, lookbackBars bars before the window, to its start), beforeFromBeat, during (tracks with an onset in "
    "the window)}, steadiness, score, context {everythingStopped (no named track has an onset in the window), resumesAt "
    "(null unless every run resumed), markers [{name, beat, relation: starts at | ends at | inside}], otherTracksSounding}}. "
    "A run is {from, to, startBeat, endBeat (until the next covered expected position, an unknown stretch or the song "
    "end: endedBy resume | unknown | end), missed, steadiness, resumesAt, clips [{ref, startBeat, endBeat, contentBeat, loopPass}] (what notes.get target=ref "
    "reads) or emptyStretch {clipBefore, clipAfter} (no clip under the run: no notes to look for; union runs have neither), "
    "missedAt and soundingAt (paged with "
    "positionLimit and positionOffset; soundingAt: positions with an onset in the window where none was expected, which "
    "tells a shift or a thinner pattern from a stop), audio {startSeconds, endSeconds, onsets, audioEndsAt when the stem "
    "ends inside the window, mappingCaveats (tempo ramps or meter changes the beat-to-seconds map does not follow)} or "
    "{skipped} when stems are given (no_tempo without a project tempo)}. score = steadiness x share of named tracks that "
    "stopped (one when only the union stopped) x the most missed positions, highest first; the call does not decide "
    "whether a finding is a broken fill or a deliberate rest. A track without any onset is listed under silentTracks "
    "unless its notes were not all read. Muted tracks are not read (a named muted track is invalid_params). A file that "
    "lacks a notes, tracks or arranger read, or holds one as an error, is invalid_file with details.missing."
)

SPECS["song.beatRelay"] = ToolSpec(
    SongBeatRelayArgs,
    SONG_BEAT_RELAY_DESCRIPTION,
    True,
    examples=(
        {"tracks": ["Hats", "Kick", "Snare"]},
        {"tracks": ["Hats", "Kick", "Snare"], "bars": "9-16", "grid": "1/8", "minRun": 3},
        {"tracks": ["Hats", "Kick"], "file": "/home/me/project-read.json"},
    ),
    host=False,
    annotations=READ,
)

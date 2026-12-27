from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal
from pathlib import PurePath
from typing import Annotated, Any, Literal, NamedTuple, Self, get_args

from pydantic import Discriminator, Field, Tag, field_validator, model_validator

from bitwig_agent.protocol.annotations import EDIT, RETRIGGER, STEER
from bitwig_agent.protocol.arranger import TimeRange
from bitwig_agent.protocol.base import (
    ENGINE,
    MAX_BEAT,
    NOT_RECORDING,
    PROJECT_READY,
    STOPPED,
    Nonempty,
    ReasonError,
    StatusArgs,
    StrictModel,
    ToolSpec,
    drop_default,
    long_timeout,
    omitted,
    validate_local_path,
)
from bitwig_agent.protocol.launcher import (
    ARRANGER_CLIP_REF,
    CLIP_REF,
    SCENE_REF,
    SLOT_REF,
    TRACK_REF,
    ScheduledArgs,
)
from bitwig_agent.protocol.limits import (
    BATCH_ITEMS,
    BEAT_GRID,
    BEAT_GRID_LABEL,
    DURATION_RESOLUTION,
    DURATION_RESOLUTION_DIVISOR,
    LONG_DEFAULT_TIMEOUT_MS,
    MAX_CLIP_BEATS,
    MAX_SLICES,
)
from bitwig_agent.protocol.refs import (
    ArrangerClipRef,
    Beats,
    ClipRef,
    LauncherClipRef,
    SceneRef,
    SlotRef,
    TrackRef,
    tag,
)
from bitwig_agent.protocol.sampler import DIVISIONS_MAX as SAMPLER_DIVISIONS
from bitwig_agent.protocol.values import Expect

MAX_ARRANGER_CLIP_BEATS = 65536
MIN_EVENT_TEMPO, MAX_EVENT_TEMPO = 20, 9999
"""Bitwig's Set Event Tempo clamps its tempo to this range."""
MAX_GAIN_DB = 24
MAX_CLIP_NAME = 128
MIDI_SUFFIXES = (".mid", ".midi")


def is_midi(path: str) -> bool:
    """Whether clips.import reads the file as a Standard MIDI File client-side."""
    return PurePath(path).suffix.lower() in MIDI_SUFFIXES


COLOR = r"^#[0-9a-fA-F]{6}$"


NOTE_RESOLUTION = Decimal(1) / DURATION_RESOLUTION_DIVISOR


def canonical(value: float) -> Decimal:
    """A beat or duration as Bitwig stores it: the nearest multiple of 1/1048576 beat, half a step rounding up.

    The exact binary value is rounded, as the extension's Math.round(value * 2^20) does.
    """
    return (Decimal(value) / NOTE_RESOLUTION).quantize(Decimal(1), rounding=ROUND_HALF_UP) * NOTE_RESOLUTION


def plain(value: Decimal) -> str:
    return format(value.normalize(), "f")


Channel = Annotated[int, Field(ge=0, le=15, description="MIDI channel 0..15; omitted means 0.")]
CHORD_TOLERANCE = 0.125
NoteBeat = Annotated[float, Field(ge=0, le=MAX_BEAT, description="Onset in beats from the clip start.")]
Pitch = Annotated[int, Field(ge=0, le=127)]
Velocity = Annotated[int, Field(ge=1, le=127, description="MIDI velocity 1..127.")]
Duration = Annotated[float, Field(ge=DURATION_RESOLUTION, le=MAX_CLIP_BEATS)]


Unit = Annotated[float, Field(ge=0, le=1)]
Bipolar = Annotated[float, Field(ge=-1, le=1)]
Occurrence = Literal[
    "always",
    "first",
    "not_first",
    "prev",
    "not_prev",
    "prev_channel",
    "not_prev_channel",
    "prev_key",
    "not_prev_key",
    "fill",
    "not_fill",
]


def nullable(description: str) -> Any:
    """Absent keeps the note's value; explicit null turns the feature off (an expression back to neutral)."""
    return Field(default=None, json_schema_extra=drop_default, description=description)


class Repeat(StrictModel):
    """Repeats (ratchets). Omitted members keep an enabled repeat's values without range and are 0 with range;
    turning repeats on needs count."""

    count: Annotated[int, Field(ge=-127, le=127)] = omitted(
        description="Repeats: positive adds that many after the note (Bitwig shows count + 1); negative is Bitwig's "
        "rate-based repeat; 0 is off."
    )
    curve: Bipolar = omitted(description="Timing curve of the repeats -1..1.")
    velocityEnd: Bipolar = omitted(description="Velocity change toward the last repeat -1..1.")
    velocityCurve: Bipolar = omitted(description="Curve of that velocity change -1..1.")


class Recurrence(StrictModel):
    """Plays only on some passes of a cycle of loop passes."""

    length: int = Field(ge=1, le=8, description="Loop passes in the cycle, 1..8.")
    mask: list[bool] = Field(min_length=1, max_length=8, description="Per pass of the cycle, whether the note plays.")

    @model_validator(mode="after")
    def validate_mask(self) -> Self:
        if len(self.mask) != self.length:
            raise ValueError(
                f"recurrence.mask has {len(self.mask)} entries for length {self.length}: give one per pass"
            )
        return self


class NoteFeatures(StrictModel):
    """Operators and expressions of a note: present means on, null means off; notes.get lists only those not at default."""

    chance: Unit | None = nullable("Chance 0..1 that the note plays (Bitwig rolls it per loop pass); 1 or null: off.")
    velocitySpread: Unit | None = nullable("Random velocity range 0..1 around velocity; null: 0.")
    releaseVelocity: Annotated[int, Field(ge=0, le=127)] | None = nullable("Note-off velocity 0..127; null: 100.")
    repeat: Repeat | None = nullable("Repeats {count, curve, velocityEnd, velocityCurve}; null: off.")
    recurrence: Recurrence | None = nullable("Recurrence {length 1..8, mask}; null: off.")
    occurrence: Occurrence | None = nullable(
        "Play condition: always, first, not_first, prev, not_prev, prev_channel, not_prev_channel, prev_key, "
        "not_prev_key, fill, not_fill; null: off."
    )
    muted: bool | None = nullable("A muted note does not play; null: false.")
    timbre: Bipolar | None = nullable("Expression at the note start -1..1; native only; null: 0.")
    pressure: Unit | None = nullable("Expression at the note start 0..1; native only; null: 0.")
    pan: Bipolar | None = nullable("Expression at the note start -1..1; native only; null: 0.")
    gain: Unit | None = nullable("Expression at the note start 0..1 (0.5 = 0 dB); native only; null: 0.5.")
    transpose: Annotated[float, Field(ge=-96, le=96)] | None = nullable(
        "Expression at the note start in semitones -96..96; native only; null: 0. Heard only where the instrument "
        "pitches the note: a Sampler sample or zone with keyTracking off, or a slice picked by key, ignores it "
        "(devices.sampler.set, devices.sampler.zones.set)."
    )


class ClipNoteFields(StrictModel):
    beat: NoteBeat
    pitch: Pitch
    velocity: Velocity
    duration: Duration
    channel: Channel = omitted()


class ClipNote(NoteFeatures, ClipNoteFields):
    """One note as notes.get reads it and clips.insert writes it."""


class NotePatchFields(StrictModel):
    beat: NoteBeat
    pitch: Pitch
    velocity: Velocity = omitted(description="Required for a new note; omitted keeps an existing note's velocity.")
    duration: Duration = omitted(description="Required for a new note; omitted keeps an existing note's duration.")
    channel: Channel = omitted()


class NotePatch(NoteFeatures, NotePatchFields):
    """One listed note of notes.set: a note at (channel, pitch, beat) gets the fields given; a new one needs all."""


class NoteUpdate(NoteFeatures):
    """Fields applied to every note the range matches; the note's other fields stay."""

    velocity: Velocity = omitted(
        description="Set every matched note to this velocity (before velocityScale and velocityAdd)."
    )
    velocityScale: Annotated[float, Field(gt=0, le=16)] = omitted(
        description="Multiply each matched note's velocity, after velocity (result rounded, kept within 1..127)."
    )
    velocityAdd: Annotated[int, Field(ge=-126, le=126)] = omitted(
        description="Add to each matched note's velocity, after velocityScale (result kept within 1..127)."
    )
    pitchShift: Annotated[int, Field(ge=-127, le=127)] = omitted(
        description="Transpose each matched note by this many semitones; the result must stay within 0..127."
    )

    @model_validator(mode="after")
    def validate_update(self) -> Self:
        if not self.model_fields_set:
            raise ValueError("update names no field")
        return self


class Span(NamedTuple):
    position: int
    channel: int
    pitch: int
    beat: Decimal  # as Bitwig stores it: what every rule judges
    shown: Decimal  # as requested: what messages show
    end: Decimal | None  # as Bitwig stores it, None when the duration is omitted
    requested_end: Decimal  # what messages show (the onset when the duration is omitted)


def spans(notes: list[Any]) -> list[Span]:
    out = []
    for index, note in enumerate(notes):
        beat = canonical(note.beat)
        duration = None if note.duration is None else Decimal(str(note.duration))
        out.append(
            Span(
                index,
                note.channel or 0,
                note.pitch,
                beat,
                Decimal(str(note.beat)),
                None if duration is None else beat + canonical(note.duration),
                Decimal(str(note.beat)) + (duration or 0),
            )
        )
    return out


class NoteRange(StrictModel):
    start: NoteBeat
    end: Annotated[float, Field(ge=DURATION_RESOLUTION, le=MAX_BEAT)]
    pitches: Annotated[list[Pitch], Field(min_length=2, max_length=2)] = omitted(
        description="[low, high], both included: only these pitches belong to the range."
    )

    @model_validator(mode="after")
    def validate_bounds(self) -> Self:
        if canonical(self.end) <= canonical(self.start):
            raise ValueError("range.end must be at least 1/1048576 beat after range.start")
        if self.pitches is not None and self.pitches[0] > self.pitches[1]:
            raise ValueError("range.pitches is [low, high] with low <= high")
        return self


RANGE_DESCRIPTION = (
    '"all" (the whole clip, outside the loop too) or {start, end, pitches?}: notes whose onset lies in '
    "[start, end) and whose pitch lies in pitches [low, high] (default all)."
)
Range = Annotated[
    Annotated[NoteRange, Tag("bounds")] | Annotated[Literal["all"], Tag("all")],
    Discriminator(lambda value: "all" if isinstance(value, str) else "bounds"),
    Field(description=RANGE_DESCRIPTION),
]


def range_problem(at: str, span: Span, range_: NoteRange) -> str | None:
    start, end = canonical(range_.start), canonical(range_.end)
    shown_start, shown_end = Decimal(str(range_.start)), Decimal(str(range_.end))
    if span.beat < start:
        return (
            f"{at} beat {plain(span.shown)} is before range.start {plain(shown_start)}: move it inside, or lower "
            "range.start"
        )
    if span.beat >= end:
        return (
            f"{at} beat {plain(span.shown)} is outside range [{plain(shown_start)}, {plain(shown_end)}): move it "
            f"inside, or raise range.end above {plain(span.shown)}"
        )
    if range_.pitches is not None and not range_.pitches[0] <= span.pitch <= range_.pitches[1]:
        low, high = range_.pitches
        return (
            f"{at} pitch {span.pitch} is outside range.pitches [{low}, {high}]: move it inside, or widen range.pitches"
        )
    return None


def length_problem(at: str, span: Span, length: Decimal) -> str | None:
    stored = canonical(float(length))
    if span.end is None or span.end <= stored:
        return None
    if span.beat >= stored:
        return f"{at} starts at beat {plain(span.shown)}, at or past the clip length {plain(length)}"
    return (
        f"{at} ends at beat {plain(span.requested_end)}, past the clip length {plain(length)}: shorten it to duration <= "
        f"{plain(length - span.shown)}"
    )


def collision_problems(listed: list[Span], field: str) -> list[tuple[int, str]]:
    """Repeated notes, then listed notes that start before an earlier one on the same channel and pitch ends."""
    found = []
    cells: dict[tuple[int, int, Decimal], int] = {}
    for span in listed:
        first = cells.setdefault((span.channel, span.pitch, span.beat), span.position)
        if first != span.position:
            found.append(
                (
                    span.position,
                    f"{field}[{span.position}] repeats the channel, beat and pitch of {field}[{first}]: remove one",
                )
            )
    holders: dict[tuple[int, int], Span] = {}  # per channel and pitch, the note seen so far that ends last
    for span in sorted(listed, key=lambda s: (s.beat, s.position)):
        row = (span.channel, span.pitch)
        holder = holders.get(row)
        if holder is not None and holder.end is not None and holder.beat != span.beat and holder.end > span.beat:
            found.append(
                (
                    span.position,
                    f"{field}[{span.position}] starts at beat {plain(span.shown)} before {field}[{holder.position}] on pitch "
                    f"{span.pitch} ends at beat {plain(holder.requested_end)}: shorten {field}[{holder.position}] to "
                    f"duration <= {plain(span.shown - holder.shown)}",
                )
            )
        if span.end is not None and (holder is None or holder.end is None or span.end > holder.end):
            holders[row] = span
    return found


REPEAT_OFF = "repeat is off on this note: give repeat.count to turn it on"


def repeat_without_count(note: Any) -> bool:
    """A repeat that turns repeats on (a new note, or any listed note under a range) and names no count."""
    repeat = getattr(note, "repeat", None)
    return repeat is not None and "count" not in repeat.model_fields_set


def note_violations(notes: list[Any], field: str, length: Decimal | None = None, range_: Any = None) -> list[str]:
    """Every rule the listed notes break on their own, in request order, with the extension's texts.

    Rules that need the clip (overlap with an unlisted note, a new note without velocity or duration) are the
    extension's.
    """
    listed = spans(notes)
    found: list[tuple[int, str]] = []
    for span in listed:
        at = f"{field}[{span.position}]"
        problems = (
            f"{at} {REPEAT_OFF}" if range_ is not None and repeat_without_count(notes[span.position]) else None,
            length_problem(at, span, length) if length is not None else None,
            range_problem(at, span, range_) if isinstance(range_, NoteRange) else None,
        )
        found += [(span.position, text) for text in problems if text]
    found += collision_problems(listed, field)
    return [text for _, text in sorted(found, key=lambda item: item[0])]


def refuse_violations(field: str, found: list[str]) -> None:
    if found:
        noun = "problem" if len(found) == 1 else "problems"
        raise ValueError(f"{field}: {len(found)} {noun}, nothing was written: " + "; ".join(found))


def require_location(target: Any, location: type, method: str, label: str) -> None:
    if not isinstance(target, location):
        raise ReasonError("unsupported_scope", f"{method} takes a {label} clip in this version")


class InsertLoop(StrictModel):
    length: int = Field(ge=1, le=MAX_CLIP_BEATS, description="Loop length and playback stop of the new clip.")


class SetLoop(StrictModel):
    start: Beats = omitted(description="Arranger clip only: the loop start, in clip time.")
    length: Annotated[float, Field(ge=BEAT_GRID, le=MAX_CLIP_BEATS)] = omitted(
        description="Loop length; on a launcher clip the play stop moves to the new loop end."
    )

    @model_validator(mode="after")
    def validate_loop(self) -> Self:
        if not self.model_fields_set:
            raise ValueError("loop names start or length")
        return self


class ArrangerDestination(StrictModel):
    track: TrackRef
    start: Beats


def _destination_tag(value: Any) -> str:
    return "slot" if (value.get("kind") if isinstance(value, dict) else getattr(value, "kind", None)) else "arranger"


Destination = Annotated[
    Annotated[SlotRef, Tag("slot")] | Annotated[ArrangerDestination, Tag("arranger")], Discriminator(_destination_tag)
]
"""Where a clip lands: a launcher slot, or a track at a time on the arranger timeline."""


class ClipTargetArgs(StatusArgs):
    target: LauncherClipRef


class ClipsLaunchArgs(ScheduledArgs):
    target: LauncherClipRef


class AnyClipTargetArgs(StatusArgs):
    target: ClipRef = Field(description="A launcher clip (slot ref) or an arranger clip (lane ref).")


class ClipRecordArgs(StatusArgs):
    target: SlotRef


class ClipInsertArgs(StatusArgs):
    # Without the native binding the notes are written window by window: with notes the call waits longer.
    timeoutMs: int = long_timeout()
    to: Destination
    name: str = Field(min_length=1, max_length=MAX_CLIP_NAME)
    loop: InsertLoop = omitted(description="Launcher slot only: the loop length.")
    length: Annotated[float, Field(ge=BEAT_GRID, le=MAX_ARRANGER_CLIP_BEATS)] = omitted(
        description="Arranger position only: the clip length."
    )
    notes: Annotated[list[ClipNote], Field(min_length=1)] = omitted(
        description="The new clip's notes, in the record notes.get reads; they must fit the length."
    )

    @model_validator(mode="before")
    @classmethod
    def notes_wait_longer(cls, data: Any) -> Any:
        if isinstance(data, dict) and data.get("notes") and "timeoutMs" not in data:
            return {**data, "timeoutMs": LONG_DEFAULT_TIMEOUT_MS}
        return data

    @model_validator(mode="after")
    def validate_shape(self) -> Self:
        launcher = isinstance(self.to, SlotRef)
        supplied = self.model_fields_set
        if launcher and ("loop" not in supplied or "length" in supplied):
            raise ValueError("a launcher slot takes loop:{length}, not length")
        if not launcher and ("length" not in supplied or "loop" in supplied):
            raise ValueError("an arranger position takes length, not loop")
        if "notes" in supplied:
            length = Decimal(str(self.loop.length if launcher else self.length))
            refuse_violations("notes", note_violations(self.notes, "notes", length))
            refuse_violations(
                "notes",
                [f"notes[{i}] {REPEAT_OFF}" for i, note in enumerate(self.notes) if repeat_without_count(note)],
            )
        return self


ImportStretch = Literal["sync", "neutral", "raw"]


class ClipImportArgs(StatusArgs):
    to: SlotRef
    path: Nonempty
    timeoutMs: int = long_timeout()
    stretch: ImportStretch = omitted(
        description="Audio only: how Bitwig stretches the file, as a drop with a modifier picks it. sync: Sync to "
        "Project, stretched to the project tempo from the tempo Bitwig detects in the file; neutral: Original speed "
        "[neutral], stretching on at the file's own speed; raw: Original speed [Raw], never changes speed. Omitted: "
        "the Dashboard's Audio Import Stretch behavior (Sync to Project unless changed)."
    )

    @model_validator(mode="after")
    def validate_path(self) -> Self:
        validate_local_path(self.path)
        return self


def _import_tag(value: Any) -> str:
    kind = value.get("kind") if isinstance(value, dict) else getattr(value, "kind", None)
    return kind if kind in {"slot", "clip"} else "arranger"


ImportDestination = Annotated[
    Annotated[SlotRef, Tag("slot")] | Annotated[ArrangerDestination, Tag("arranger")] | Annotated[ClipRef, Tag("clip")],
    Discriminator(_import_tag),
]


class ClipImportPlacedArgs(ClipImportArgs):
    to: ImportDestination = Field(  # type: ignore[assignment]
        description="An empty launcher slot (slot ref), {track, start}: the arranger timeline of that track at start "
        "(beats), or (MIDI file only) a clip ref: that clip's notes become the file's."
    )
    track: Annotated[int, Field(ge=0)] = omitted(
        description="MIDI file only: the index of the file's track to import (required when several have notes)."
    )
    tempo: bool = omitted(
        description="MIDI file only: true also sets the project tempo and time signature to the file's first ones."
    )

    @model_validator(mode="after")
    def validate_midi(self) -> Self:
        if not is_midi(self.path) and (
            self.model_fields_set & {"track", "tempo"} or not isinstance(self.to, SlotRef | ArrangerDestination)
        ):
            raise ValueError("track, tempo and a clip ref in to are for a .mid/.midi file only")
        if is_midi(self.path) and self.stretch is not None:
            raise ValueError("stretch is for an audio file only")
        return self


class LoopExpect(StrictModel):
    length: float


NextActionName = Literal[
    "stop",
    "return_to_arrangement",
    "return_to_previous_clip",
    "play_next",
    "play_previous",
    "play_first",
    "play_last",
    "play_random",
    "play_other",
    "round_robin",
    "play_first_in_block",
    "play_last_in_block",
    "play_random_in_block",
    "play_other_in_block",
    "round_robin_in_block",
    "play_first_in_previous_block",
    "play_random_in_previous_block",
    "play_first_in_next_block",
    "play_random_in_next_block",
    "play_first_in_other_block",
    "play_random_in_other_block",
]
"""Bitwig's Next Action functions (Inspector: Next Action), by the host's own wire names."""
NEXT_ACTION_NAMES: tuple[str, ...] = get_args(NextActionName)


class ClipExpect(Expect):
    """The current values readable without selecting the clip: color and the launch fields are not."""

    name: str = omitted()
    length: float = omitted()
    loop: LoopExpect = omitted()
    nextAction: NextActionName = omitted()
    nextActionEnabled: bool = omitted()
    nextActionLinkToLoop: bool = omitted()
    nextActionLoopCount: int = omitted()
    nextActionDelay: float = omitted()


NEXT_ACTION = (
    "nextAction",
    "nextActionEnabled",
    "nextActionLinkToLoop",
    "nextActionLoopCount",
    "nextActionDelay",
)
LAUNCH = ("launchQuantization", "launchMode", "useLoopStartAsQuantizationReference")
GROOVE = ("shuffle", "accent")
LAUNCHER_ONLY = ("color", *NEXT_ACTION, *LAUNCH)
ARRANGER_ONLY = ("length", "loopEnabled", "muted")
SETTINGS = ("name", "loop", "seed", *GROOVE, *ARRANGER_ONLY, *LAUNCHER_ONLY)


class ClipSetArgs(StatusArgs):
    target: ClipRef
    name: Annotated[str, Field(min_length=1, max_length=MAX_CLIP_NAME)] = omitted()
    color: Annotated[str, Field(pattern=COLOR)] = omitted(
        description='"#rrggbb"; Bitwig may store it one step off per channel (applied, the stored color is reported) or snap it further (unknown/readback_mismatch).'
    )
    length: Annotated[float, Field(ge=BEAT_GRID, le=MAX_ARRANGER_CLIP_BEATS)] = omitted(
        description="Arranger clip only: the timeline length; the start stays."
    )
    loop: SetLoop = omitted(description="Launcher clip: {length}. Arranger clip: {start?, length?}.")
    loopEnabled: bool = omitted(description="Arranger clip only: loop on or off.")
    muted: bool = omitted(
        description="Arranger clip only: mute or unmute the whole clip, as Bitwig's Mute does; arranger.list reads it."
    )
    seed: Annotated[int, Field(ge=-2147483648, le=2147483647)] | None = nullable(
        description="Deterministic PRNG seed for note operators (Chance, Spread, Repeats): nonzero 32-bit signed "
        "integer, or null for Random (Bitwig's default; 0 is refused). Native, no selection; needs a stopped "
        "transport."
    )
    shuffle: bool = omitted(description="The clip follows the project groove's shuffle. Selects the clip.")
    accent: Unit = omitted(
        description="The clip's accent amount, normalized 0..1 as the API reports it (a new clip reads 0.5). Selects the clip."
    )
    nextAction: NextActionName = omitted(
        description="Bitwig's Next Action function: stop, return_to_arrangement, return_to_previous_clip (Return to Last Clip), play_next/previous/first/last/random/other, round_robin, and the clip block ones (play_first/last/random/other_in_block, round_robin_in_block, play_first/random_in_previous/next/other_block)."
    )
    nextActionEnabled: bool = omitted()
    nextActionLinkToLoop: bool = omitted()
    nextActionLoopCount: Annotated[int, Field(ge=1, le=64)] = omitted()
    nextActionDelay: Annotated[float, Field(ge=0, le=MAX_BEAT)] = omitted()
    launchQuantization: Nonempty = omitted(
        description="One of the host's own options, listed in the result's options.launchQuantization. Selects the clip."
    )
    launchMode: Nonempty = omitted(
        description="One of the host's own options, listed in the result's options.launchMode. Selects the clip."
    )
    useLoopStartAsQuantizationReference: bool = omitted(
        description="Quantize the launch to the clip's loop start. Selects the clip."
    )
    expect: ClipExpect = omitted()

    @model_validator(mode="after")
    def validate_settings(self) -> Self:
        supplied = self.model_fields_set
        if not supplied & set(SETTINGS):
            raise ValueError("supply at least one clip setting")
        if self.seed == 0:
            raise ValueError(
                "seed 0 is Bitwig's Random (unset) sentinel; pass null for Random or a nonzero 32-bit integer for a "
                "fixed seed"
            )
        expected = self.expect.model_fields_set if self.expect is not None else set()
        if isinstance(self.target, ArrangerClipRef):
            wrong = [key for key in LAUNCHER_ONLY if key in supplied] + [
                f"expect.{key}" for key in expected & {*LAUNCHER_ONLY, "loop"}
            ]
            hint = (
                "an arranger clip takes name, length, muted, seed, loop {start, length}, loopEnabled, shuffle and "
                "accent"
            )
        else:
            wrong = [key for key in ARRANGER_ONLY if key in supplied] + [
                f"expect.{key}" for key in expected & {"length"}
            ]
            if self.loop is not None and self.loop.model_fields_set != {"length"}:
                wrong.append("loop.start" if "start" in self.loop.model_fields_set else "loop without length")
            hint = "a launcher clip takes loop:{length}"
        if wrong:
            raise ReasonError("unsupported_scope", f"{', '.join(wrong)} cannot be set on this clip: {hint}")
        return self


class ClipDeleteArgs(StatusArgs):
    target: ClipRef


class ArrangerRange(StrictModel):
    range: TimeRange


class TimelineStart(StrictModel):
    start: Beats = Field(description="Where each clip lands on its own track's arranger timeline (beats).")


def _source_tag(value: Any) -> str:
    return tag(value) or "range"


def _copy_destination_tag(value: Any) -> str:
    kind = value.get("kind") if isinstance(value, dict) else getattr(value, "kind", None)
    if kind:
        return str(kind)
    has_track = "track" in value if isinstance(value, dict) else getattr(value, "track", None) is not None
    return "arranger" if has_track else "timeline"


CopySource = Annotated[
    Annotated[LauncherClipRef, Tag(LauncherClipRef.TAG)]
    | Annotated[ArrangerClipRef, Tag(ArrangerClipRef.TAG)]
    | Annotated[SceneRef, Tag(SceneRef.TAG)]
    | Annotated[ArrangerRange, Tag("range")],
    Discriminator(_source_tag),
]
CopyDestination = Annotated[
    Annotated[SlotRef, Tag("slot")]
    | Annotated[ArrangerDestination, Tag("arranger")]
    | Annotated[SceneRef, Tag("scene")]
    | Annotated[TimelineStart, Tag("timeline")],
    Discriminator(_copy_destination_tag),
]


class ClipCopyArgs(StatusArgs):
    from_: CopySource = Field(
        alias="from",
        description="A launcher clip (slot ref), an arranger clip (lane ref), a scene (scene ref: its clips onto "
        "the arranger) or {range: {tracks, start, end}} (that part of the arranger into one scene).",
    )
    to: CopyDestination = Field(
        description="A slot ref or {track, start} for a clip; {start} for a scene; a scene ref for a range."
    )
    alias: bool = omitted(
        description="Arranger clip onto its own track's timeline only: true makes the copy an alias (same pattern; "
        "editing one edits both)."
    )

    @model_validator(mode="after")
    def validate_route(self) -> Self:
        clip = isinstance(self.from_, LauncherClipRef | ArrangerClipRef)
        if clip == isinstance(self.to, SceneRef | TimelineStart) or (
            not clip and isinstance(self.from_, SceneRef) != isinstance(self.to, TimelineStart)
        ):
            raise ValueError("a clip copies to a slot or {track, start}, a scene to {start}, a range to a scene ref")
        slot = isinstance(self.to, SlotRef)
        if (
            isinstance(self.from_, ArrangerClipRef)
            and isinstance(self.to, SlotRef)
            and self.from_.track.id != self.to.track.id
        ):
            raise ReasonError(
                "unsupported_scope",
                "An arranger clip copies into a slot of its own track in this version; copy it onto the other "
                "track's timeline first (to {track, start}), then into a slot there.",
            )
        if self.alias is not None and (slot or not isinstance(self.from_, ArrangerClipRef)):
            raise ReasonError(
                "unsupported_scope",
                "alias takes an arranger clip (from: lane ref) copied onto a timeline (to {track, start})",
            )
        if (
            self.alias
            and isinstance(self.from_, ArrangerClipRef)
            and isinstance(self.to, ArrangerDestination)
            and self.from_.track.id != self.to.track.id
        ):
            raise ReasonError(
                "unsupported_scope",
                "alias:true copies onto the source clip's own track only; Bitwig does not share a pattern across "
                "tracks. Copy without alias onto the other track.",
            )
        return self


class ArrangerMove(StrictModel):
    start: Beats
    track: TrackRef = omitted(description="Another track to move the clip to; omitted keeps its own track.")


class ClipMoveArgs(StatusArgs):
    target: ClipRef
    to: ArrangerMove

    @model_validator(mode="after")
    def validate_location(self) -> Self:
        require_location(self.target, ArrangerClipRef, "clips.move", "arranger")
        return self


class ClipTransposeArgs(AnyClipTargetArgs):
    semitones: int = Field(ge=-48, le=48)

    @model_validator(mode="after")
    def validate_semitones(self) -> Self:
        if self.semitones == 0:
            raise ValueError("semitones must be nonzero")
        return self


QuantizeGrid = Literal["1/2", "1/4", "1/8", "1/16", "1/32"]


class ClipQuantizeArgs(AnyClipTargetArgs):
    amount: float = Field(gt=0, le=1)
    grid: QuantizeGrid = omitted(
        description="Arranger audio clips: the grid transients move toward; default Bitwig's own (1/16)."
    )
    sensitivity: Unit = omitted(
        description="Arranger audio clips: 0..1, higher finds more transients; default Bitwig's own (1)."
    )

    @model_validator(mode="after")
    def validate_audio_settings(self) -> Self:
        if (self.grid is not None or self.sensitivity is not None) and not isinstance(self.target, ArrangerClipRef):
            raise ReasonError("unsupported_scope", "grid and sensitivity take an arranger audio clip")
        return self


class ClipOp(NamedTuple):
    """A clips.transform op Bitwig runs as its own command on the selected clip, under launcher or arranger focus."""

    action: str
    """The Bitwig action id."""
    verified_by: dict[str, str]
    """By clip kind it takes (notes, audio): notes (the clip's notes changed), reversed (every audio event's sample
    range swapped), normalized (the audio events' gain changed; unchanged is outcome sent), unique (the clip's pattern
    is used by it alone; already so is already_matched with nothing sent) or none (outcome sent)."""
    arranger: bool = False
    """Whether it also takes arranger clips (run under arranger focus on the arranger's clip selection)."""


CLIP_OPS: dict[str, ClipOp] = {
    "reverse": ClipOp("reverse", {"notes": "notes", "audio": "reversed"}),
    "reversePattern": ClipOp("reverse_pattern", {"notes": "notes"}),
    "legato": ClipOp("legato", {"notes": "notes"}, arranger=True),
    "quantizeToKey": ClipOp("quantize_to_key", {"notes": "notes"}, arranger=True),
    "makeUnique": ClipOp("make_unique", {"notes": "unique", "audio": "unique"}),
    "mergeDuplicatePatterns": ClipOp("merge_duplicate_patterns", {"notes": "none", "audio": "none"}),
    "normalize": ClipOp("normalize", {"audio": "normalized"}),
    "autoFade": ClipOp("auto_fade", {"audio": "none"}),
    "resetFades": ClipOp("reset_fades", {"audio": "none"}),
}
"""The native clips.transform ops (the bundle's clipOps, which the extension dispatches from)."""
SET_PROJECT_TEMPO = "setProjectTempo"
SET_PROJECT_TEMPO_NOTE = (
    "Set Project Tempo temporarily overrides tempo automation, as in Bitwig (the result's note says so)."
)
TRANSFORM_OPS = ("doubleContent", SET_PROJECT_TEMPO, *CLIP_OPS)
NATIVE_ARRANGER_OPS = ("makeUnique", "reverse")
"""Ops an arranger clip takes through a native model call on the clip, not a Bitwig command under focus."""


def bundle_clip_ops() -> dict[str, Any]:
    return {
        name: {
            "action": op.action,
            "verifiedBy": op.verified_by,
            "arranger": op.arranger,
            "arrangerNative": name in NATIVE_ARRANGER_OPS,
        }
        for name, op in CLIP_OPS.items()
    }


def _ops_taking(kind: str) -> str:
    return ", ".join(name for name, op in CLIP_OPS.items() if kind in op.verified_by)


ARRANGER_OPS = tuple(name for name, op in CLIP_OPS.items() if op.arranger)


class ClipTransformArgs(StatusArgs):
    targets: Annotated[list[ClipRef], Field(min_length=1, max_length=BATCH_ITEMS)]
    op: str = Field(json_schema_extra={"enum": list(TRANSFORM_OPS)})

    @field_validator("op")
    @classmethod
    def validate_op(cls, value: str) -> str:
        if value not in TRANSFORM_OPS:
            raise ValueError(f"op must be one of {', '.join(TRANSFORM_OPS)}")
        return value

    @model_validator(mode="after")
    def validate_arranger(self) -> Self:
        if self.op == SET_PROJECT_TEMPO:
            if len(self.targets) != 1:
                raise ValueError("setProjectTempo takes one target")
            return self
        arranger = [isinstance(t, ArrangerClipRef) for t in self.targets]
        if any(arranger) and not all(arranger):
            raise ValueError("targets are all launcher clips or all arranger clips")
        if self.op not in ARRANGER_OPS + NATIVE_ARRANGER_OPS and any(arranger):
            raise ReasonError(
                "unsupported_scope",
                f"{self.op} takes launcher clips only; arranger clips take "
                f"{', '.join(ARRANGER_OPS + NATIVE_ARRANGER_OPS)}",
            )
        return self


MAX_PITCH_SEMITONES = 48
CENTS = 100


class ClipPitchArgs(StatusArgs):
    target: ClipRef = Field(description="An audio clip: launcher (slot ref) or arranger (lane ref).")
    semitones: int = omitted(ge=-MAX_PITCH_SEMITONES, le=MAX_PITCH_SEMITONES, description="Whole semitones to add.")
    cents: int = omitted(ge=1 - CENTS, le=CENTS - 1, description="Cents to add, with semitones or alone.")

    @model_validator(mode="after")
    def validate_shift(self) -> Self:
        if not (self.semitones or self.cents):
            raise ValueError("give a nonzero semitones or cents")
        return self


class ClipDuplicateArgs(ClipTargetArgs):
    alias: bool = omitted(description="true: the copy is an alias of the clip (Bitwig's Duplicate as Alias).")


SliceBy = Literal["onset", "bar", "1/2", "1/4", "1/8", "1/16", "1/32"]


class ClipSliceArgs(StatusArgs):
    target: ClipRef = Field(description="An audio clip: launcher (slot ref) or arranger (lane ref); inPlace: arranger.")
    to: Literal["drumMachine", "multisample", "slicedSampler", "inPlace"]
    by: SliceBy = omitted(
        description="Cut at transients (onset) or on a grid (bar, 1/2 .. 1/32); drumMachine/multisample/inPlace default 1/8. slicedSampler: the Sampler's Onsets mode, or Beats of that length (bar: a whole note) on the sample's own detected tempo; default Divisions 8."
    )
    sensitivity: Unit = omitted(description="With by onset: 0..1, higher finds more transients; default 1.")
    maxSlices: int = omitted(
        ge=1, le=MAX_SLICES, description=f"drumMachine/multisample: keep the first slices only; default {MAX_SLICES}."
    )
    divisions: int = omitted(
        ge=1,
        le=SAMPLER_DIVISIONS,
        description="slicedSampler only: the Sampler's Divisions mode, this many equal slices.",
    )

    @model_validator(mode="after")
    def validate_slice(self) -> Self:
        if self.to == "slicedSampler":
            if self.maxSlices is not None:
                raise ValueError(
                    "slicedSampler takes no maxSlices: the Sampler has no slice limit (use divisions or by)"
                )
        elif self.divisions is not None:
            raise ValueError("divisions goes with slicedSampler")
        if self.divisions is not None and self.by is not None:
            raise ValueError("divisions goes without by")
        if self.to == "inPlace":
            if not isinstance(self.target, ArrangerClipRef):
                raise ReasonError("unsupported_scope", "inPlace takes an arranger clip")
            if self.maxSlices is not None:
                raise ValueError("inPlace takes no maxSlices")
        if self.sensitivity is not None and self.by != "onset":
            raise ValueError("sensitivity goes with by onset")
        return self


class ClipStretchArgs(StatusArgs):
    target: ClipRef = Field(
        description="An audio clip; tempo detected or project: launcher (slot ref), a BPM: launcher or arranger."
    )
    tempo: Literal["detected", "project"] | Annotated[float, Field(ge=MIN_EVENT_TEMPO, le=MAX_EVENT_TEMPO)] = Field(
        description=f"detected, project, or a fixed tempo in BPM ({MIN_EVENT_TEMPO:g}..{MAX_EVENT_TEMPO:g})."
    )
    keepEnd: bool = omitted(
        description="With a BPM: true (Bitwig's default) keeps each event's audio end, so its length in beats "
        "changes; false keeps its length in beats as far as its audio reaches."
    )

    @model_validator(mode="after")
    def validate_stretch(self) -> Self:
        if isinstance(self.tempo, str):
            if isinstance(self.target, ArrangerClipRef):
                raise ReasonError("unsupported_scope", "tempo detected or project takes a launcher clip")
            if self.keepEnd is not None:
                raise ValueError("keepEnd goes with a tempo in BPM")
        return self


FadeShape = Literal["slope", "sCurve"]
MAX_FADE_LEVEL = 4
"""The highest fade level checked natively: a gain of 4 reads back and shows +12.0 dB in the Inspector."""
FADE_GUIDE = "https://www.bitwig.com/userguide/latest/the_inspector_panel_on_arranger_clips#fade_section"
"""The arranger clip Inspector's Fade section, which these fields are."""


class Fade(StrictModel):
    length: float = omitted(
        ge=0,
        le=MAX_ARRANGER_CLIP_BEATS,
        description="Length in beats; 0 is no fade. Fade in plus fade out fit the clip.",
    )
    shape: FadeShape = omitted(description="The curve: slope (linear) or sCurve.")
    level: float = omitted(
        ge=0,
        le=MAX_FADE_LEVEL,
        description="The linear gain at the fade's midpoint: 1 (the default) is the Inspector's 0.0 dB, 0.5 is -6 dB, "
        "2 is +6 dB, 0 is -inf dB.",
    )


class ClipFadesSetArgs(StatusArgs):
    target: ArrangerClipRef = Field(description="An arranger audio clip (lane ref).")
    in_: Fade = omitted(alias="in", description="The fade in; omitted fields are kept.")
    out: Fade = omitted(description="The fade out; omitted fields are kept.")

    @model_validator(mode="after")
    def validate_fields(self) -> Self:
        if not any(f is not None and f.model_fields_set for f in (self.in_, self.out)):
            raise ValueError("give in or out at least one of length, shape or level")
        return self


class ClipGainArgs(AnyClipTargetArgs):
    deltaDb: int = Field(
        ge=-MAX_GAIN_DB, le=MAX_GAIN_DB, description="Whole dB, nonzero; relative to the current gain."
    )

    @model_validator(mode="after")
    def validate_delta(self) -> Self:
        if self.deltaDb == 0:
            raise ValueError("deltaDb must be nonzero")
        return self


class NotesGetArgs(AnyClipTargetArgs):
    # Without the native binding a read binds one window per beat (about 0.2 s each).
    timeoutMs: int = long_timeout(LONG_DEFAULT_TIMEOUT_MS)
    range: Range = omitted(description="Limits the notes returned; default the whole clip. " + RANGE_DESCRIPTION)


class NotesGetVoiceArgs(NotesGetArgs):
    voice: Literal["top", "bottom"] = omitted(
        description="Only the highest or lowest note of each chord (a chord: onsets within chordTolerance), in the "
        "record notes.set takes. A single note is its own top and bottom. Pitch ties are all kept and listed in "
        "voice.ties."
    )
    chordTolerance: Annotated[float, Field(gt=0, le=MAX_BEAT)] = omitted(
        description=f"Needs voice. Beats within which onsets form one chord; default {CHORD_TOLERANCE} (a 32nd)."
    )

    @model_validator(mode="after")
    def validate_voice(self) -> Self:
        if self.chordTolerance is not None and self.voice is None:
            raise ValueError("chordTolerance needs voice")
        return self


class NotesSetArgs(AnyClipTargetArgs):
    timeoutMs: int = long_timeout(LONG_DEFAULT_TIMEOUT_MS)
    notes: list[NotePatch] = omitted(
        description="Without range: written in place (inserted or updated), nothing removed. With range: the notes "
        "of the range become exactly these."
    )
    range: Range = omitted()
    update: NoteUpdate = omitted(
        description="Needs range, no notes. Applies these fields to every existing note of the range in one write; "
        "the range's other notes and the matched notes' other fields stay. Result summary.matched counts them."
    )

    @model_validator(mode="after")
    def validate_notes(self) -> Self:
        if self.update is not None:
            if self.notes is not None or "range" not in self.model_fields_set:
                raise ValueError("update takes range and no notes: it changes the notes of that range")
            return self
        if self.notes is None:
            raise ValueError("notes is required without update")
        if "range" not in self.model_fields_set and not self.notes:
            raise ValueError('notes is empty: give range (e.g. "all") to clear that range, or list notes to write')
        refuse_violations("notes", note_violations(self.notes, "notes", range_=self.range))
        return self


class ClipConsolidateArgs(StatusArgs):
    targets: Annotated[list[ArrangerClipRef], Field(min_length=2, max_length=BATCH_ITEMS)] = Field(
        description="Distinct arranger clips (lane refs) of one track."
    )

    @model_validator(mode="after")
    def validate_targets(self) -> Self:
        if len({t.track.id for t in self.targets}) > 1:
            raise ReasonError("unsupported_scope", "consolidate clips of one track per call")
        if len({(t.start, t.name) for t in self.targets}) < len(self.targets):
            raise ValueError("targets must be distinct")
        return self


class ClipSplitArgs(StatusArgs):
    target: ArrangerClipRef
    at: list[Beats] = Field(
        min_length=1,
        max_length=BATCH_ITEMS,
        description="Arranger beats, increasing, each strictly inside the clip.",
    )

    @model_validator(mode="after")
    def validate_at(self) -> Self:
        if any(b <= a for a, b in zip(self.at, self.at[1:], strict=False)):
            raise ValueError("at must be strictly increasing")
        return self


CLIPS_GET_DESCRIPTION = (
    "Read exact launcher clip timing, Next Action and seed settings of one clip: loop {length}, play and loop starts, "
    "nextAction fields and seed (nonzero 32-bit int, or null for Random; omitted where the host lacks the seed "
    "binding), in the shape clips.set writes. Source-bound native model access; no cursor selection. "
    "launchQuantization, launchMode and useLoopStartAsQuantizationReference are not read back here (they need the clip selected): "
    "the per-field outcomes of clips.set are their evidence. Launcher timing (playStart, playStop, loop start) and "
    "loopEnabled are read-only; clips.set writes the loop length, and playback stop then follows it (loop start plus length). Arranger clips are read with "
    "arranger.list. Requires a supported native binding (see status). Readback is not playback or persistence proof."
)
NOTE_RULES = (
    "A note is {beat, pitch, velocity 1..127, duration, channel (omitted = 0)}, the record notes.get reads, plus "
    "operators (chance, velocitySpread, releaseVelocity, repeat, recurrence, occurrence, muted) and note expressions "
    "(timbre, pressure, pan, gain, transpose; native path only), listed only when on or not default. Beats and "
    "durations are compared as Bitwig stores them (1/1048576 beat). No two notes on one channel, pitch and beat; no "
    "overlap on one channel and pitch. Every broken rule is refused at once, each with its index and a fix, and "
    "nothing is written. An expression is the value at the note's start: a write sets the point at time 0 and leaves "
    "later points, and a note that notes.set changes is written as a new note, so a multi-point expression curve "
    "drawn on it keeps only its start value (unchanged notes keep theirs). Without the native note binding an "
    "expression field is not_applied/native_unavailable before anything is selected. "
)
NOTE_PATHS = (
    "With the native note binding (a host status lists in supportedBitwig) the write is one Undo step (undo=one_step) and is read back "
    "natively without selecting anything (exact=true, verification=native_readback). Without it the public API "
    f'writes note by note: onsets and range bounds on the {BEAT_GRID_LABEL}-beat grid, a range inside the loop (not "all"), '
    "one onset per cell, one Undo step each (undo=per_note; per_step when a written note carries operators; none when no note is written), a write whose "
    "read the deadline cannot cover (about 0.25 s per beat) is unknown/deadline with nothing written (raise "
    "timeoutMs, up to 60000), the clip "
    "selected and read back through its note grid (exact=false, verification=api_readback). "
)
CLIPS_INSERT_DESCRIPTION = (
    "Create a named MIDI clip in an EMPTY launcher slot (to: a slot ref from launcher.list, scene included; loop "
    "{length} sets loop length and playback stop) or on an instrument track's arranger timeline (to {track, "
    "start}, length; refused on overlap, never overwrites). Optional notes are written in the same call and must "
    "fit the length. "
    + NOTE_RULES
    + "Launcher: the note result is noteWrite, in notes.set's shape. "
    + NOTE_PATHS
    + "Returns the new clip's ref. A launcher create without the native binding reports undo=per_step (create, length, name, stop, then one step per note). A launcher create is applied only when the requested name, loop length and playback "
    "stop (set to loop.length) read back; it configures no Next Action. Without the native binding a create that is "
    "not observed, or does not read back as asked, writes no notes (noteWrite not_attempted); with it, one not "
    "observed or not read back reports noteWrite not_read_back. An arranger create needs a stopped transport and a settled project and is one Undo step with "
    "its notes, read back natively (one new clip at the start, length and name; every note with its operators and "
    "expressions); an unknown one refuses further arranger writes until you inspect arranger.list and ack. An "
    "unobserved create is outcome unknown (reason not_observed): inspect, then ack the hold; never retry."
)
CLIPS_IMPORT_DESCRIPTION = (
    "Import a local audio or clip file into an EMPTY launcher slot (to: a slot ref). Occupied slots reject; no "
    "overwrite option. path must be absolute and normalized, without URI, shell/path expansion or control "
    "characters. The host checks file existence/readability and refuses a .mid/.midi file (unsupported_scope): "
    "Bitwig's own MIDI import adds a track per MIDI track and asks about tempo in a modal dialog. Outcome applied reports only "
    "an observed slot content transition (verification api_readback, requestedFileVerified:false), not file identity or decoded audio verification; the slot is checked empty immediately before the insertion, but the API has no atomic conditional insertion, so an external edit after that check remains a race; Bitwig reads the whole file "
    "first, so a long file needs a longer timeoutMs (the transition is awaited until the deadline). An unobserved insertion is "
    "outcome unknown and holds the slot until you inspect it and ack the hold; never retry it. Bitwig stretches an "
    "audio file as its Dashboard Stretch behavior says (Sync to Project by default: a 13.3 s crash came in as 14 "
    "beats, stretched from the tempo Bitwig detected) unless stretch picks sync, neutral or raw, as a drop with a "
    "modifier does. Where the native readback binds, the result's audio {events: [{stretchMode, beats, seconds, "
    "tempo}]} reads what the new clip's audio events became: tempo is the event's own tempo (null for a warped "
    "event, which has beat markers); beats over seconds shows the stretch. A stretch the host cannot drop natively "
    "is native_unavailable, nothing sent."
)
CLIPS_IMPORT_MIDI = (
    " A .mid/.midi file is read client-side (Standard MIDI File, any type) and one of its tracks is written as notes: "
    "track names the file's track by index (needed when several hold notes; the refusal lists tracks {index, name, "
    "notes}). to a slot or {track, start}: clips.insert makes a new clip named after the MIDI track (else the file), "
    "in whole bars of the file's first time signature; to a clip ref (launcher or arranger): notes.set replaces that "
    "clip's notes (range all). Note rules: a note runs to its note-off; of notes starting together on one channel and "
    "pitch the longest stays (dropped counts the rest and zero-length notes), an earlier overlapping note ends where "
    "the next starts (shortened). Only notes are imported: controllers, pitch bend and program changes are not. "
    "tempo=true then sets the project tempo and time signature to the file's first (transport.set; later tempo "
    "changes are listed in file.tempos, not written). No other track, scene or setting changes and no dialog opens. "
    "Result: ref, file {name, track {index, name, notes, dropped, shortened}, meter, tempos} and entries (clip or "
    "notes, then tempo); an unknown step is held as its own call holds it, never retried."
)
CLIPS_IMPORT_ARRANGER = (
    " to {track, start} puts the file on that track's arranger timeline at start (beats): the API has no arranger "
    "insertion point, so it is imported into the track's first empty launcher slot, copied to the timeline with "
    "clips.copy (any overlap is refused) and deleted from the slot with clips.delete; entries has one step each "
    "(three Undo steps). An arranger clip covering start on the track's main lane (arranger.list; an error there "
    "fails the call, nothing written) is refused (overlap) before anything is written; a copy refused otherwise "
    "still deletes the slot clip, so nothing is left. Otherwise the first step that does not succeed stops the rest "
    "and next names a launcher clip left behind. Needs an empty slot on the track (else limit_reached: add a "
    "scene) and what "
    "clips.copy needs: a stopped transport, recording/automation-write off and a settled project. Returns ref and "
    "clip of the arranger clip and file {name, seconds}: the name a clip made from the file gets and "
    "the audio's length (null for MIDI, or without the optional audio extra), to compare with the clip. Bitwig may "
    "rename the track after the file once the call returns, so track refs in the result can carry the old name: "
    "a later write with it is target_changed with current; re-read with tracks.list. stretch goes to the slot "
    "import, and audio is that import's readback."
)
ARRANGER_CURSOR = (
    "the clip is selected alone in the arranger (read back natively) and Bitwig's arranger cursor clip must be "
    "observed on it before anything is sent (else not_applied/not_ready); afterwards the previous arranger clip "
    "selection is set back: selectionSideEffect restored or replaced, then the play position the selection moves: "
    "positionSideEffect restored or moved. Arranger writes need a stopped transport and a "
    "settled project; an unknown outcome refuses further arranger writes until you inspect arranger.list and ack."
)
CLIPS_SET_DESCRIPTION = (
    "Set the supplied fields of ONE existing clip; each fields entry has its own outcome and expect compares bare "
    "current values first (stale/target_changed with observed). Launcher clip: name, color (#rrggbb; Bitwig may store it "
    "one 8-bit step off per channel, which is applied and reports the stored color; a larger snap is "
    "unknown/readback_mismatch), loop {length} (also moves the play stop), Next Action fields "
    "(nextAction: any of Bitwig's 21 Next Action functions, e.g. play_next, play_random, return_to_arrangement, round_robin_in_block; "
    "nextActionEnabled, nextActionLinkToLoop, nextActionLoopCount, nextActionDelay (the Next Action Time when not linked to the loop); "
    "native, no selection), seed (nonzero 32-bit signed integer for a deterministic note-operator PRNG seed, or null for Random; "
    "0 is refused; native, no selection; clips.get reads it), launchQuantization, launchMode, useLoopStartAsQuantizationReference (select the clip; "
    "options lists the host's own values) and shuffle, accent (the clip's groove: select the clip); clips.get does not report "
    "the launch and groove fields, the per-field outcomes are the evidence. Release actions and the ALT launch settings are "
    "not available. nextActionLoopCount counts loop passes while linked to the loop; Next Action times are beats. "
    "Only fields that differ from the readback are written (else already_matched); a launch field is applied only "
    "when its new value was reported and read back, else unknown (not_observed/readback_mismatch). A field the clip "
    "kind does not take is invalid_params/unsupported_scope. Arranger clip: name, length (the start stays; overlap is refused), "
    "muted (the whole clip is silent while true, notes untouched; one native Undo step, read back from the clip), "
    "seed (nonzero 32-bit signed integer for a fixed note-operator PRNG seed, or null for Random; 0 is refused; one native Undo step, read back from the clip; arranger.list reads it), "
    "and loop {start, length}, loopEnabled (arranger.list reads them), shuffle and accent (read back from the cursor clip) "
    "through the arranger cursor clip (play start "
    "and stop are not written: Bitwig's cursor-clip setters do not set them in clip time): "
    + ARRANGER_CURSOR
    + " Next Action, seed and launch fields need a stopped, non-recording transport. Paths run in the order next action and seed, launch, clip; the first that does "
    "not succeed stops the rest (not_applied, not_reached). An arranger set needs a settled project and a stopped transport. Result: outcome (the worst of the fields), fields {requested, observed?, outcome, reason?} per field, options "
    "(when launch fields ran) and the clip's new ref; an arranger clip is located on its lane by start and name "
    "(no clip starting there: stale/target_not_found; another name: target_changed with current). Never retry unknown."
)
AUTOMATION_FOLLOW = "A clip's automation clips (the arranger automation clips inside its span on every automation lane that follows on the arranger: Global Automation Behavior Follow and the lane's When parent is edited, as Bitwig's own editing decides) go along: the result's automationClips lists each one read back (place and points), {from, to} where it landed or {from, deleted: true}, and those crossing the clip's edges, which stay, as {from, crossing: true}; [] when none follow. "
CLIPS_DELETE_DESCRIPTION = (
    (
        "Delete one clip (launcher or arranger). Needs a stopped transport, recording/automation-write off and the clip "
        "idle (else unsafe_state); an arranger delete also needs a settled project; the result has no ref. Verified by the slot being empty (launcher) or the clip absent from the lane (arranger). An arranger delete also deletes the clip's automation clips, in the same Undo step. "
    )
    + AUTOMATION_FOLLOW
    + (
        "An unobserved "
        "delete is outcome unknown and holds that slot until you inspect it and ack the hold; never retry."
    )
)
ARRANGER_STRUCTURE = (
    "Arranger writes select nothing (selectionSideEffect none), need a stopped transport and a settled project, and "
    "an unknown outcome refuses further arranger writes until you inspect arranger.list and ack the hold; never retry."
)
CLIPS_COPY_DESCRIPTION = (
    (
        "Copy an occupied launcher clip (from) to another empty slot of the same track (to: a slot ref) or onto the same "
        "track's arranger timeline (to {track, start}; Bitwig's copy of launcher clips, any overlap is refused). "
        "Slot to slot works only within 16 scenes of the source (else unsupported_scope: copy via an empty slot within 16 "
        "scenes, or notes.get + clips.insert {notes} for MIDI clips); a taken target slot is target_exists. A copy onto "
        "the arranger is a unique copy, not an alias, as long as the clip's arrangement length. Returns the new clip's "
        "ref; nameChanged {from, to} is reported if the host renames a slot copy. Needs a stopped transport, recording/automation-write off; arranger "
        "writes also need a settled project. An unobserved copy is outcome unknown and holds that slot; never retry. "
        "An arranger clip (from: lane ref) copies onto any audio/instrument/hybrid track's timeline at to.start (a note "
        "clip needs an instrument or hybrid track, an audio clip an audio or hybrid track; any overlap is `overlap`, a wrong track "
        "kind unsupported_scope, both before anything changes), in "
        "one Undo step. Verified by native readback: one new clip at to.start with the source's length and name, and "
        "pattern identity: a copy gets its own pattern (editing it leaves the source alone); alias:true shares the "
        "source's pattern (aliasOf in the result; pattern {clips} counts the clips using the copy's pattern) and works on the source clip's own track only (another to.track is "
        "unsupported_scope before anything changes: Bitwig does not share a pattern across tracks). On its own track the copy takes the clip's automation clips along in the same Undo step (a copy of each, its own pattern, or an alias with alias:true; one that would land on another automation clip is refused as overlap before anything changes); a copy onto another track gets none and the source keeps them ({from, copied: false}). "
    )
    + AUTOMATION_FOLLOW
    + (
        "An arranger clip copies into an empty slot of its own track (to: a "
        "slot ref; another track is unsupported_scope, a taken slot target_exists, a scene the project does not have "
        "target_not_found, all before anything changes), "
        "in one Undo step, without the clipboard and selecting nothing: Bitwig's copy of arranger clips into the launcher, "
        "read back natively (the slot holds a clip of the source's name, kind and length; the copy's loop is on). An "
        "unknown copy into a slot holds that slot until you inspect launcher.list and ack the hold. A scene (from: scene "
        "ref) copies onto the arranger (to {start}): each of its clips on an audio/instrument/hybrid track lands at start "
        "on its own track's timeline, each as long as the scene's longest clip (Bitwig's rule; any overlap over that length "
        "on any track is `overlap`; an empty scene is target_not_found), one Undo "
        "step, read back natively per track (clips[] per track {ref, clip}); a held slot is unresolved; launcher automation clips under them come along as "
        "arranger automation clips on their lanes (automation.points.get lists them). A part of the arranger (from {range: {tracks, "
        "start, end}}) copies into one scene (to: scene ref): each listed track's clips in the range become one launcher "
        'clip as long as the range (several clips make one, named ""), a track with nothing in range gets none (clips[] per track {track, ref, clip}, ref/clip null for it) '
        "; a clip crossing start or end is invalid_params (clips.split it first); every listed track's slot in that "
        "scene must be empty (target_exists), at least one track must have a clip in range and the scene must exist "
        "(else target_not_found), or nothing is written; one Undo step, read back natively; an unknown outcome holds those slots. No "
        "scene is ever added. " + ARRANGER_STRUCTURE
    )
)
CLIPS_MOVE_DESCRIPTION = (
    "Move one arranger clip to to.start, on its own track or on to.track; the length is kept and an overlap with "
    "another clip is `overlap`; touching ends are allowed. Same track: one native undoable edit verified by native readback; already_matched "
    "when it is already there. Another track (a note clip needs an instrument or hybrid track, an audio clip an "
    "audio or hybrid track): in one Undo step the clip appears on to.track at to.start with its content (not the "
    "source's pattern, so an alias is not known to stay an alias) and leaves its own track, read back natively; the "
    "result's ref is the new one and previous the clip's record before the move ({ref, start, length, end, name, "
    "kind, ...}, as for a same-track move); the old ref is then target_not_found. On its own track the move takes the clip's automation clips along in the same Undo "
    "step (one that would land on another automation clip is refused as overlap before anything changes); a clip "
    "that has automation clips is not moved onto another track (unsupported_scope, nothing changes). "
    + AUTOMATION_FOLLOW
    + ARRANGER_STRUCTURE
)
CLIPS_RECORD_DESCRIPTION = (
    "Start recording into one launcher slot (Bitwig's slot record button), by slot ref from launcher.list. The "
    "track must be observed armed (tracks.set arm=true), else unsafe_state with nothing sent; the slot may be empty "
    "or hold a clip (Bitwig records over it or overdubs as its own settings say). It never starts the transport: "
    "with the transport stopped the recording stays queued (sent) until transport.set playing=true starts it; "
    "launcher.stop {target: the track} cancels a queued recording. What arrives is whatever the track's input "
    "(tracks.routing.get) carries; nothing checks that sound or notes arrive. End it with launcher.stop {target: the "
    "track} or transport.set playing=false. Needs an active engine. Result: ref (the slot ref), recordingState and "
    "slot; a queued recording shows recordingQueued:true in launcher.list. Outcome applied: the slot was observed recording; sent: recording is "
    "queued (launch quantization, or a stopped transport); unknown: neither was observed, never retry blindly. Allowed while recording or automation write is on."
)

CLIPS_LAUNCH_DESCRIPTION = (
    "Launch an existing launcher clip. Can start playback and produce audio. With Global Record on (transport.set "
    "arrangerRecordEnabled) the launch is recorded into the arranger. Outcome applied means the clip was observed "
    "playing, not that audio is heard. Queued playback returns outcome sent; observe launcher.list before dependent "
    "edits. Needs an active engine; allowed while recording. With at it starts exactly on that beat (see at), read back there. Missing "
    "queue/playback observation returns outcome unknown (reason not_observed): stop the writer, never blindly retry."
)
CLIPS_TRANSPOSE_DESCRIPTION = (
    "Transpose every note of every channel of one launcher clip by semitones (-48..48, nonzero; no observed loop "
    "note may leave MIDI 0..127). Selects the clip in the host UI. Reads the whole loop in one 1/32-1/16 window, so "
    "needs a loop <=32 beats with notes (else unverifiable_clip/no_notes, nothing changed). Verified by every onset "
    "cell of every channel having moved with velocity and duration kept. Never retried: an unobserved outcome is unknown and "
    "holds that slot until you inspect it and ack the hold. Arranger clip: every note of every channel moves, verified "
    "by native readback (each note moved by semitones, nothing else changed; compared {notesBefore, notesAfter}); "
    "needs notes in the clip; " + ARRANGER_CURSOR
)
CLIPS_QUANTIZE_DESCRIPTION = (
    "Quantize the notes of every channel of one launcher clip: amount >0..1 morphs note starts between original (0) and the "
    "host's own quantize grid (1), a Bitwig setting not settable here. Selects the clip. Same loop limits as "
    "clips.transpose. Verified by unchanged onset count, pitches and loop length with at least one cell moved "
    "(this comparison cannot see moves within a cell). At amount 1, no visible movement is unknown/not_observed "
    "without a hold. Compare notes.get beats before and after a single edit when both reads have exact=true. "
    "A single read cannot prove movement. Below amount 1 an unobserved outcome holds the slot. Never retry an "
    "unknown edit. Arranger clip: verified by native "
    "readback (same notes by channel, pitch, velocity and duration, at least one start moved); amount 1 with nothing "
    "moved is unknown/not_observed without a hold (compared {notesBefore, notesAfter}); "
    + ARRANGER_CURSOR
    + " Arranger audio clip: Bitwig's Quantize Audio without its dialog, in one Undo step: beat markers on the "
    "clip's transients move toward grid (default 1/16) by amount, detected with sensitivity (default 1); the other "
    "Quantize Audio settings are Bitwig's defaults. The project's Quantize Audio settings are used for the call and "
    "put back right after it, also when the call fails (settingsSideEffect restored, changed with settingsChanged "
    "naming the properties, or unknown). Selects nothing and leaves the arranger selection as it is. Verified by the "
    "clip's beat markers read back natively once Bitwig has computed them (compared: markersBefore, markersAfter); "
    "nothing changed is unknown/not_observed without a hold at any amount (probably already quantized to this grid); "
    "markers Bitwig has not finished by the deadline hold arranger writes. grid and sensitivity take an audio clip "
    "(a note clip is unsupported_scope); launcher audio clips are not supported."
)
NATIVE_COMMAND = (
    "Bitwig's own command runs on the clip it selects. Keyboard focus is moved to the Clip Launcher and read back "
    "before anything is selected: a launcher that is not shown (or a dialog holding focus) is not_applied/not_ready "
    "with nothing selected or sent; show the Clip Launcher in the Arrange view. Then the clip is selected and the "
    "command sent; afterwards the previous focus and launcher cursor clip are put back: focusSideEffect restored or "
    "launcher, selectionSideEffect restored or replaced, about the launcher cursor clip only: a previous multi-clip "
    "selection is replaced by the cursor clip alone. Bitwig "
    "versions status lists in supportedBitwig only. Each command is one Bitwig Undo step."
)
ARRANGER_COMMAND = (
    "An arranger note clip target runs the same way under arranger focus (arranger audio clips are refused: Bitwig "
    "ran the command on the previously selected clip): focus moves to the arranger timeline "
    "(focusSideEffect restored or arranger), the clip is selected alone in the arranger's clip selection and read "
    "back, and the previous arranger clip selection is set back afterwards (selectionSideEffect restored or "
    "replaced), then the play position the selection moves (positionSideEffect restored or moved). While the "
    "arranger holds a time selection, only the first arranger command is taken; the next is not_applied/not_ready "
    "until a clip click clears it. Arranger writes need a stopped transport and a settled project."
)
CLIPS_TRANSFORM_DESCRIPTION = (
    "Apply op to each clip of targets in order (1..1024 clips, all launcher or all arranger). doubleContent doubles the loop and repeats the content "
    "(launcher clips; selects the clip; verified by the loop length doubled and the first half unchanged). The other ops are Bitwig "
    "commands: note clips take " + _ops_taking("notes") + "; audio clips take " + _ops_taking("audio") + ". "
    "Verified by the clip's notes changed (native readback, compared counts) for note-clip reverse, reversePattern, "
    "legato and quantizeToKey; audio-clip reverse by every audio event's sample start and end read back swapped "
    "(compared {events}); normalize by the audio events' gain read back changed (gainDb {before, after}: every gain "
    "point of every event; 0 dB is unity), and when it reads back unchanged (already normalized, or Bitwig did not "
    "run it: nothing else tells them apart) the entry is sent; launcher makeUnique by the clip's pattern read back "
    "as its own (pattern {clips: 1}), already_matched with nothing selected or sent when it is not shared. autoFade, "
    "resetFades and mergeDuplicatePatterns are sent (not read back). reverse and normalize on an audio clip without "
    "audio events are not_applied/unsupported_scope with nothing sent; reverse on an arranger note clip without "
    "notes is not_applied/no_notes. A clip of a kind the op does not take is "
    "not_applied/unsupported_scope. "
    "Arranger clips take "
    + ", ".join(ARRANGER_OPS)
    + " (as Bitwig commands), and makeUnique and reverse as native calls on the clip, nothing selected or focused, "
    "one Undo step each: makeUnique is verified by the clip's pattern changing and no longer being shared (pattern "
    "{clips} in the result; a clip whose pattern is not shared is already_matched); reverse takes note and audio "
    "clips, mirrors only the clip's content (not automation over it) and is verified by the notes reading back "
    "mirrored in the clip's loop or play range, or every audio event's sample range swapped. "
    + NATIVE_COMMAND
    + " "
    + ARRANGER_COMMAND
    + " setProjectTempo takes one audio clip, launcher or arranger, and sets the project tempo to the clip's tempo "
    "(Bitwig's Set Project Tempo, the clip's own BPM, which Set Event Tempo does not change), without a selection "
    "or focus; one Undo step, verified by the transport tempo reading back (api_readback, tempo {from, to}); "
    "a clip without a tempo of its own (copied from an arranger range) is not_applied/unsupported_scope; "
    "already_matched only when the project already has exactly that tempo, stopped and without tempo automation; "
    "unobserved, it is unknown with nothing held: inspect "
    "transport.get, never retry. "
    + SET_PROJECT_TEMPO_NOTE
    + " Every target is checked before any is written; one stale target refuses the whole batch (entries). Then it "
    "writes in order and stops at the first entry that is not applied, already_matched or sent (later entries "
    "not_applied, not_reached); a batch whose deadline passes between entries returns the entries done so far and "
    "the rest not_reached. Result {outcome, entries:[...]}, one entry per target; an entry that ran carries op, ref and, for Bitwig "
    "commands, actions (the action ids invoked); an entry not reached holds only outcome not_applied and reason not_reached. An unobserved verified op is unknown and holds the slot; never retry."
)
CLIPS_DUPLICATE_DESCRIPTION = (
    "Duplicate one launcher clip in place with Bitwig's Duplicate (alias:true: Duplicate as Alias); Bitwig puts the "
    "copy in a slot below. Verified by a clip of the same name appearing in an empty slot of the track's 16-scene "
    "window (created lists the new refs) and by its pattern, read back natively: an alias uses the source clip's "
    "pattern (aliasOf names the source), a plain copy a pattern of its own; pattern {clips} counts the clips that "
    "use the copy's pattern. A copy whose pattern is not as asked is unknown/readback_mismatch. Bitwig does nothing when the slot below is occupied, so that is refused "
    "(target_exists), as is a clip in the window's last row (outside_window). "
    + NATIVE_COMMAND
    + " An unobserved duplicate is unknown and holds the slot; never retry."
)
CLIPS_SLICE_DESCRIPTION = (
    "Slice one audio clip into a new instrument track, as Bitwig's Slice to Drum Machine / Slice to Multisample do "
    "without their dialog. to:drumMachine makes a Drum Machine with a pad (Slice N, holding a Sampler) per slice; "
    "to:multisample a Sampler holding the slices; both add a note clip, one note per slice from C1 (36) in slice "
    "order, that replays the clip: in the clip's scene for a launcher clip, at the clip's start for an arranger "
    "clip. The track is added after the last main track. No selection, focus or dialog settings are used; "
    "the slices cut the clip's audio as recorded (Bitwig's slice-unwarped mode) on its beats. Verified by the new "
    "track, named by its id, and its note clip read back natively: track and clip are their refs (the note clip has "
    "an empty name), slices the note clip's note count. One Bitwig Undo step. Arranger clips need a stopped "
    "transport. Refused before anything is sent: the project not ready, recording or automation write on, a full "
    "track window (outside_window). Bitwig versions in status supportedBitwig only. "
    "to:slicedSampler makes the track with a Sampler holding the clip's audio, sliced as Bitwig's Slice to sliced "
    "Sampler slices it (Divisions 8, keys from C1) or in the Sampler slicing mode asked for: by onset is its Onsets "
    "mode (sensitivity), by bar or 1/2 .. 1/32 its Beats mode at that length (bar: a whole note) on the sample's own "
    "detected tempo, divisions its Divisions mode (1..64 equal slices); no maxSlices. With it comes the note clip, one "
    "note per slice on its key at the slice's start, at velocity 127, without Bitwig's bounce; device is the Sampler's ref, slicing "
    "its slicing settings (as devices.sampler.get reads them) and slices its slice count, read back with the note "
    "clip's notes; applied only when the note clip holds that many notes and, if slicing settings were asked for, they read back as asked (default slicing "
    "is not read back and the result has no slicing), else unknown/readback_mismatch with the slot (launcher) or arranger writes (arranger) held "
    "(inspect devices.sampler.get and notes.get). It makes two Undo steps: the track with its sliced Sampler, then the note clip, planned once the "
    "slice count stands still (Bitwig analyses a fresh file for a few seconds); slices that do not settle by the "
    "deadline leave the track without a note clip, unknown/not_observed. Slices on keys above 127 (from the 93rd) "
    "get no note; slices counts the notes. Change the slicing later with "
    "devices.sampler.slicing.set. It takes a clip with one audio event "
    "(several are refused, unsupported_scope); in a warped event each slice's note starts where its beat markers "
    "put that second of the audio, and the Sampler plays the slice at the sample's own speed. drumMachine, multisample and "
    "slicedSampler are track factories: while one or another track creation runs, "
    "tracks.insert, tracks.group, tracks.duplicate and these slices are refused (busy); while one is unattributed, "
    "refused (unresolved). An unobserved one is unknown and holds the slot (arranger: arranger writes) and the track "
    "factories: inspect tracks.list; never retry."
    " to:inPlace (arranger clips only) is Bitwig's Slice in Place without its dialog, an arranger write and not a "
    "track factory: the clip is cut into clips on its own lane, by onset or on the arranger's grid lines (a cut falls "
    "on the line, not a step from the clip's start), with no slice limit; no new track and no dialog settings. A note "
    "grid with no line strictly inside the clip is refused (invalid_params) before anything is sent. Verified by "
    "reading the lane back: the clips that now cover the clip's span end to end, as clips ({ref, start, length} in "
    "time order) and slices (their count). Onset slices can be very short, such as a sliver of a few thousandths of a "
    "beat when the first transient lies just after the clip's start: check each length. One Bitwig Undo step. Nothing "
    "cut (no onset found, or no bar line inside) is unknown/not_observed without a hold and adds no Undo step. Bitwig "
    "empties the arranger clip selection as it slices; the user's selection and play position are put back afterwards "
    "(selectionSideEffect, positionSideEffect). An unread slice in place is unknown and holds arranger writes: "
    "inspect arranger.list (the method's inspect field names tracks.list, which cannot vary by to)."
)
CLIPS_STRETCH_DESCRIPTION = (
    "Set one audio clip's tempo. A tempo in BPM is Bitwig's Set Event Tempo on a launcher or arranger clip, without "
    "the dialog, a selection or focus: every audio event of the clip plays at that fixed tempo; keepEnd true (the "
    "default, as in Bitwig) keeps each event's audio end, so its length in beats changes, false keeps its length as far "
    "as its audio reaches. One "
    "Undo step; verified by native readback of each event's tempo (eventTempo before and after; float, within 0.01): "
    "a warped event (beat markers, as an imported or bounced clip has) has no one tempo before (null) and must play at "
    "the fixed tempo after. eventLength gives each event's length in beats before and after. "
    "Non-finite readings appear as null. A changed event count or any missing tempo or length after the write "
    "leaves the outcome unknown (readback_mismatch). "
    "A clip that is not audio or has no audio events is not_applied/unsupported_scope; a launcher clip is held and "
    "arranger writes are "
    "refused while an unobserved result is unknown; never retry. On arranger clips it needs a stopped transport. "
    "detected (Bitwig's Detect Event Tempo) and project (Set Event to current Project Tempo) are launcher clip "
    "commands with outcome sent: nothing to read back; listen or capture to check. " + NATIVE_COMMAND
)
CLIPS_FADES_SET_DESCRIPTION = (
    "Set one arranger audio clip's clip-level fade in and fade out, as the arranger clip Inspector's Fade section "
    f"does ({FADE_GUIDE}), without a selection or focus: length in beats (0: no fade), shape (slope or sCurve) and "
    "level (the linear gain at the fade's midpoint; the Inspector shows it in dB). Omitted fields are kept. Fade in "
    "plus fade out may not exceed the clip's length, kept fades included (Bitwig would shorten them): out_of_bounds, "
    "nothing sent. Level defaults to 1; lengths are compared on Bitwig's "
    "1/1048576-beat grid. One "
    "Undo step; verified by native readback of both fades, fades:{before, after}, and clipLength; fades already as "
    "requested are already_matched with nothing written. A clip that is not audio is not_applied/unsupported_scope. "
    "Launcher clips are not taken: Bitwig does not play clip fades on them. Fades that do not read back are unknown "
    "and hold arranger writes; inspect arranger.list and ack, never retry. Needs a stopped transport."
)
CLIPS_CONSOLIDATE_DESCRIPTION = (
    "Consolidate arranger clips of one track into one clip, Bitwig's Consolidate (User Guide, Clip Functions: "
    "'merges all selected clips (on a track by track basis) into single, contiguous clips'; Ctrl+J), without a "
    "selection or focus: the new clip spans the first target's start to the last target's end and holds their notes "
    "or audio as they play; gaps stay silent, and any other clip inside that span is consolidated into it too "
    "(listed in replaced). One Undo step. Verified by reading the lane back: exactly one new clip over that span and "
    "every target gone; clip (and ref) is the new clip {ref, start, length}, replaced the clips it took the place of. Bitwig "
    "selects the new clip; the user's arranger clip selection and the play position are put back afterwards "
    "(selectionSideEffect, positionSideEffect). Note and audio clips. Like Bitwig's own Consolidate (User Guide, "
    "Operator Functions) it prints note operators into fixed notes: a clip with a fixed Seed (a recorded one) has its "
    "Chance and Spread printed, Recurrence and Occurrence results are flattened, Repeats are kept; for note clips "
    "baked lists the operator keys (chance, velocitySpread, recurrence, occurrence, ...) the replaced notes carried "
    "and no note of the new clip does, with a warning when it is "
    "not empty (notes.set the source notes back to keep them). baked is a lower bound: an operator some notes of the "
    "new clip keep is not listed even when other notes lost it; compare notes.get of the new clip with the source "
    "notes to see each note. A result that does not read back is unknown "
    "and holds arranger writes: inspect arranger.list and ack, never retry. Needs a stopped transport."
)
CLIPS_PITCH_DESCRIPTION = (
    "Shift the pitch of one audio clip, launcher or arranger, by semitones plus cents (relative, not idempotent): "
    "every point of every audio event's Pitch expression moves by the shift, as Bitwig's Transpose functions move "
    "it (User Guide, Audio Event Functions), here also by cents; an event without a Pitch point gets one at 0 first. "
    "No selection or focus; one Undo step. Verified by native readback of every point (events: per event its "
    "stretchMode, audible and pitch {before, after} in semitones). Bitwig keeps pitch within -96..96 semitones: a shift that "
    "would take a point outside is out_of_bounds, nothing sent. Pitch is heard only in stretch modes that play it: "
    "raw and repitch store it but do not play it (User Guide, Inspecting Audio Clips): such an event has audible "
    "false and the result's note says so; the result's shift is the applied shift. A clip that is not audio or has no audio events is not_applied/"
    "unsupported_scope. A shift that does not read back, or a failure after some events were shifted (they stay "
    "shifted until Undo), is unknown and holds the launcher slot or arranger writes; "
    "inspect and ack, never retry. Note clips: clips.transpose."
)
CLIPS_GAIN_DESCRIPTION = (
    "Change one audio clip's gain by deltaDb (whole dB, nonzero, relative, not idempotent), launcher or arranger. "
    "Verified by native readback of every audio event's gain curve: each point moved by deltaDb, Bitwig's clip gain "
    "clamped at +18.06 dB (gainDb {before, after}: every point of every event, 0 dB is unity). A gain that reads back "
    "otherwise is unknown/readback_mismatch, one that does not change unknown/not_observed; both hold the slot "
    "(arranger: arranger writes). A gain the clamp or silence leaves as it is is already_matched with nothing selected "
    "or sent; a clip without audio events is not_applied/unsupported_scope. An arranger clip gets the gain change "
    "Bitwig's Gain commands make on each event, by the whole deltaDb in one Undo step, with no selection or focus. A "
    "launcher clip is composed of Bitwig's Gain +6dB/+1dB (or -6dB/-1dB) commands, listed in actions. " + NATIVE_COMMAND
)
CLIPS_SPLIT_DESCRIPTION = (
    "Split one arranger clip at each beat of at (arranger time, increasing, each strictly inside the clip): Bitwig's "
    "Split on the arranger time selection, set to each point on the clip's lane in turn; no focus moves. All cuts are "
    "one Undo step (not verified as one: undoGroupingVerified false). A point outside the clip or not increasing is "
    "invalid_params with nothing sent. Verified by native readback: the lane holds one more clip per point, starting at each point, "
    "and created lists the refs of the clips from the first point on (the clip keeps its ref). The arranger time "
    "selection and clip selection are set back afterwards (selectionSideEffect restored or replaced), then the play "
    "position the split moves (positionSideEffect restored or moved). Needs a "
    "stopped transport and a settled project; an unknown outcome refuses further arranger writes until you inspect "
    "arranger.list and ack."
)
ARRANGER_NOTES = (
    "Arranger clip (lane ref): read and written natively in the same record and range rule, nothing selected; "
    "Bitwig versions in status supportedBitwig only (else not_applied/native_unavailable). "
)
NOTES_GET_HOST_DESCRIPTION = (
    "Read the notes of one clip: every note of every channel, in the record notes.set and clips.insert "
    "take, sorted by beat then pitch; channel is omitted when 0. range ({start, end, pitches?}) only limits the "
    "output. Operators and expressions appear only when on or not default. Result: ref, loop, count (notes in the range), complete (false when the response cap cut the list: "
    "at most 131072 notes, and note JSON of at most 16 MiB less 64 KiB, which notes with many operators reach first; read the rest by range; on the public path also past the loop end or out of time, with incompleteReason), exact "
    "and notes. exact=true: read natively (Bitwig versions in status supportedBitwig), no selection, onsets "
    f"exact. exact=false: the public note grid, read on the {BEAT_GRID_LABEL}-beat write grid (onsetResolution {BEAT_GRID}), one "
    "onset per cell, the clip selected (a failure after that is unknown); expressions are not read (unreadFields). format=grid returns the same notes as a "
    "read-only pitch x step text view with off-grid onsets listed exactly; it is never input: write with notes.set. "
    + ARRANGER_NOTES
)
NOTES_GET_DESCRIPTION = NOTES_GET_HOST_DESCRIPTION + (
    " voice (top|bottom) keeps only that note of each chord (onsets within chordTolerance beats, default "
    f"{CHORD_TOLERANCE}), still in the record notes.set takes: read, change a field, write back, and only those "
    "notes change. A pitch tie keeps every tied note; the result adds voice {voice, chordTolerance, chords, ties "
    "[{pitch, beats}]}, and count is the notes kept."
)
NOTES_SET_DESCRIPTION = (
    "Write the notes of one clip. Without range: each listed note is written in place (identity: channel, "
    "pitch, beat; inserted when absent, given fields updated when present) and nothing is removed. With range "
    '("all" or {start, end, pitches?}): the notes whose onset lies in it become exactly the listed ones (notes:[] '
    "clears it); every listed note must lie in it. The recipe for removing or moving notes: notes.get the range, "
    "edit the list, notes.set the same range. null turns an operator off (an expression back to neutral). An omitted "
    "operator or expression keeps the note's value without range; with range a listed note is the whole note "
    "(unnamed operators off, expressions neutral; omitted velocity and duration still kept; so writing back what "
    "notes.get read restores the range, but a list read with a field projection resets what it dropped). A new note needs "
    "velocity and duration; a listed note may not "
    "overlap a note left in place, and every written note must end within the clip loop. "
    "update (with range, no notes) instead patches the notes already in the range: {velocity, velocityScale, "
    "velocityAdd, pitchShift, operators and expressions as a note record}; summary.matched counts them. Native "
    "path only (else native_unavailable); a pitchShift beyond 0..127, onto a note outside the range or into overlap "
    "with a note that stays, or two range notes landing on one channel, pitch and beat, is invalid_params and "
    "refuses the whole update; a range matching nothing, or an update that changes nothing, is already_matched. A "
    "write changes the clip's stored notes, so every loop or alias clip sharing that content changes with it. "
    + NOTE_RULES
    + NOTE_PATHS
    + "Result: outcome (already_matched when nothing differs, so a replay converges), summary {inserted, updated, "
    "removed, unchanged; unchanged counts listed notes that already matched}, undo (none when nothing differs), "
    "exact, count (notes in the clip after the write, native). A native readback that differs from the plan is "
    "unknown/readback_mismatch with mismatch {missing, unexpected} (at most 16 notes each). Never retry unknown: "
    "notes.get first. "
    + ARRANGER_NOTES
    + "An arranger write needs a stopped transport and a settled project; an unknown one refuses further arranger "
    "writes until you inspect arranger.list and ack."
)
_NOTE = {"beat": 0, "pitch": 60, "velocity": 90, "duration": 1}


SPECS: dict[str, ToolSpec] = {
    "clips.get": ToolSpec(ClipTargetArgs, CLIPS_GET_DESCRIPTION, True, examples=({"target": CLIP_REF},)),
    "clips.insert": ToolSpec(
        ClipInsertArgs,
        CLIPS_INSERT_DESCRIPTION,
        False,
        examples=(
            {"to": SLOT_REF, "loop": {"length": 4}, "name": "Sketch"},
            {
                "to": SLOT_REF,
                "loop": {"length": 4},
                "name": "Sketch",
                "notes": [{"beat": 0, "pitch": 60, "velocity": 90, "duration": 1}],
            },
            {"to": {"track": TRACK_REF, "start": 16}, "length": 16, "name": "Verse"},
            {
                "to": SLOT_REF,
                "loop": {"length": 1},
                "name": "Hats",
                "notes": [
                    {
                        "beat": 0.5,
                        "pitch": 42,
                        "velocity": 80,
                        "duration": 0.25,
                        "chance": 0.7,
                        "repeat": {"count": 2, "curve": 0, "velocityEnd": -0.3, "velocityCurve": 0},
                        "recurrence": {"length": 4, "mask": [False, False, False, True]},
                    }
                ],
            },
        ),
        requires=PROJECT_READY + NOT_RECORDING,
    ),
    "clips.import": ToolSpec(
        ClipImportPlacedArgs,
        CLIPS_IMPORT_DESCRIPTION + CLIPS_IMPORT_ARRANGER + CLIPS_IMPORT_MIDI,
        False,
        examples=(
            {"to": SLOT_REF, "path": "/absolute/path/audio.wav"},
            {"to": SLOT_REF, "path": "/absolute/path/crash.wav", "stretch": "raw"},
            {"to": {"track": TRACK_REF, "start": 8}, "path": "/absolute/path/audio.wav"},
            {"to": SLOT_REF, "path": "/absolute/path/song.mid", "track": 1, "tempo": True},
        ),
        requires=PROJECT_READY + NOT_RECORDING,
        wire=ClipImportArgs,
        wire_description=CLIPS_IMPORT_DESCRIPTION,
    ),
    "clips.set": ToolSpec(
        ClipSetArgs,
        CLIPS_SET_DESCRIPTION,
        False,
        examples=(
            {"target": CLIP_REF, "name": "Verse", "loop": {"length": 8}, "color": "#ff8800"},
            {
                "target": CLIP_REF,
                "nextAction": "play_next",
                "nextActionEnabled": True,
                "nextActionLinkToLoop": True,
                "nextActionLoopCount": 1,
                "nextActionDelay": 0,
            },
            {"target": CLIP_REF, "launchQuantization": "1/4", "useLoopStartAsQuantizationReference": True},
            {"target": ARRANGER_CLIP_REF, "length": 8},
            {"target": ARRANGER_CLIP_REF, "muted": True},
            {"target": ARRANGER_CLIP_REF, "seed": 42},
            {"target": CLIP_REF, "seed": None},
            {"target": ARRANGER_CLIP_REF, "shuffle": True, "accent": 0.7},
            {"target": ARRANGER_CLIP_REF, "loopEnabled": True, "loop": {"start": 0, "length": 4}},
        ),
    ),
    "clips.delete": ToolSpec(
        ClipDeleteArgs, CLIPS_DELETE_DESCRIPTION, False, examples=({"target": CLIP_REF},), requires=STOPPED
    ),
    "clips.copy": ToolSpec(
        ClipCopyArgs,
        CLIPS_COPY_DESCRIPTION,
        False,
        examples=(
            {"from": CLIP_REF, "to": SLOT_REF},
            {"from": CLIP_REF, "to": {"track": TRACK_REF, "start": 0}},
            {"from": ARRANGER_CLIP_REF, "to": {"track": TRACK_REF, "start": 80}, "alias": True},
            {"from": ARRANGER_CLIP_REF, "to": SLOT_REF},
            {"from": SCENE_REF, "to": {"start": 64}},
            {"from": {"range": {"tracks": [TRACK_REF], "start": 64, "end": 72}}, "to": SCENE_REF},
        ),
        requires=NOT_RECORDING,
    ),
    "clips.move": ToolSpec(
        ClipMoveArgs,
        CLIPS_MOVE_DESCRIPTION,
        False,
        examples=(
            {"target": ARRANGER_CLIP_REF, "to": {"start": 32}},
            {"target": ARRANGER_CLIP_REF, "to": {"track": TRACK_REF, "start": 64}},
        ),
        requires=STOPPED,
    ),
    "clips.launch": ToolSpec(
        ClipsLaunchArgs,
        CLIPS_LAUNCH_DESCRIPTION,
        False,
        examples=({"target": CLIP_REF}, {"target": CLIP_REF, "at": 32}),
        requires=ENGINE,
        annotations=RETRIGGER,
    ),
    "clips.record": ToolSpec(
        ClipRecordArgs,
        CLIPS_RECORD_DESCRIPTION,
        False,
        examples=({"target": SLOT_REF},),
        requires=ENGINE,
        annotations=EDIT,
    ),
    "clips.transpose": ToolSpec(
        ClipTransposeArgs,
        CLIPS_TRANSPOSE_DESCRIPTION,
        False,
        examples=({"target": CLIP_REF, "semitones": -2}, {"target": ARRANGER_CLIP_REF, "semitones": 12}),
        annotations=EDIT,
    ),
    "clips.quantize": ToolSpec(
        ClipQuantizeArgs,
        CLIPS_QUANTIZE_DESCRIPTION,
        False,
        examples=(
            {"target": CLIP_REF, "amount": 0.5},
            {"target": ARRANGER_CLIP_REF, "amount": 1},
            {"target": ARRANGER_CLIP_REF, "amount": 1, "grid": "1/8", "sensitivity": 0.5},
        ),
        annotations=EDIT,
    ),
    "clips.transform": ToolSpec(
        ClipTransformArgs,
        CLIPS_TRANSFORM_DESCRIPTION,
        False,
        examples=(
            {"targets": [CLIP_REF], "op": "doubleContent"},
            {"targets": [CLIP_REF], "op": "reverse"},
            {"targets": [ARRANGER_CLIP_REF], "op": "legato"},
            {"targets": [ARRANGER_CLIP_REF], "op": "makeUnique"},
            {"targets": [CLIP_REF], "op": "setProjectTempo"},
        ),
        annotations=EDIT,
    ),
    "clips.duplicate": ToolSpec(
        ClipDuplicateArgs,
        CLIPS_DUPLICATE_DESCRIPTION,
        False,
        examples=({"target": CLIP_REF}, {"target": CLIP_REF, "alias": True}),
        annotations=EDIT,
    ),
    "clips.slice": ToolSpec(
        ClipSliceArgs,
        CLIPS_SLICE_DESCRIPTION,
        False,
        examples=(
            {"target": CLIP_REF, "to": "drumMachine"},
            {"target": ARRANGER_CLIP_REF, "to": "drumMachine", "by": "onset", "sensitivity": 0.5},
            {"target": CLIP_REF, "to": "multisample", "by": "1/4", "maxSlices": 4},
            {"target": CLIP_REF, "to": "slicedSampler"},
            {"target": ARRANGER_CLIP_REF, "to": "inPlace", "by": "1/4"},
        ),
        annotations=EDIT,
        requires=PROJECT_READY + NOT_RECORDING,
    ),
    "clips.stretch": ToolSpec(
        ClipStretchArgs,
        CLIPS_STRETCH_DESCRIPTION,
        False,
        examples=(
            {"target": CLIP_REF, "tempo": 140},
            {"target": ARRANGER_CLIP_REF, "tempo": 90, "keepEnd": False},
            {"target": CLIP_REF, "tempo": "detected"},
        ),
        annotations=EDIT,
    ),
    "clips.fades.set": ToolSpec(
        ClipFadesSetArgs,
        CLIPS_FADES_SET_DESCRIPTION,
        False,
        examples=(
            {"target": ARRANGER_CLIP_REF, "in": {"length": 0.25}, "out": {"length": 1, "shape": "sCurve"}},
            {"target": ARRANGER_CLIP_REF, "out": {"length": 0}},
            {"target": ARRANGER_CLIP_REF, "in": {"level": 0.5}},
        ),
        annotations=EDIT,
        requires=STOPPED,
    ),
    "clips.consolidate": ToolSpec(
        ClipConsolidateArgs,
        CLIPS_CONSOLIDATE_DESCRIPTION,
        False,
        examples=({"targets": [ARRANGER_CLIP_REF, {**ARRANGER_CLIP_REF, "start": 72}]},),
        annotations=EDIT,
        requires=STOPPED,
    ),
    "clips.pitch": ToolSpec(
        ClipPitchArgs,
        CLIPS_PITCH_DESCRIPTION,
        False,
        examples=({"target": ARRANGER_CLIP_REF, "semitones": -12}, {"target": CLIP_REF, "semitones": 3, "cents": -20}),
        annotations=EDIT,
    ),
    "clips.gain": ToolSpec(
        ClipGainArgs,
        CLIPS_GAIN_DESCRIPTION,
        False,
        examples=({"target": CLIP_REF, "deltaDb": 6}, {"target": ARRANGER_CLIP_REF, "deltaDb": 12}),
        annotations=EDIT,
    ),
    "clips.split": ToolSpec(
        ClipSplitArgs,
        CLIPS_SPLIT_DESCRIPTION,
        False,
        examples=({"target": ARRANGER_CLIP_REF, "at": [68]}, {"target": ARRANGER_CLIP_REF, "at": [72, 80]}),
        annotations=EDIT,
        requires=STOPPED,
    ),
    "notes.get": ToolSpec(
        NotesGetVoiceArgs,
        NOTES_GET_DESCRIPTION,
        False,
        examples=(
            {"target": CLIP_REF},
            {"target": CLIP_REF, "range": {"start": 0, "end": 4, "pitches": [36, 42]}},
            {"target": ARRANGER_CLIP_REF},
            {"target": CLIP_REF, "voice": "top"},
        ),
        annotations=STEER,
        records="notes",
        views=("grid",),
        wire=NotesGetArgs,
        wire_description=NOTES_GET_HOST_DESCRIPTION,
    ),
    "notes.set": ToolSpec(
        NotesSetArgs,
        NOTES_SET_DESCRIPTION,
        False,
        annotations=EDIT,
        examples=(
            {"target": CLIP_REF, "notes": [_NOTE]},
            {
                "target": CLIP_REF,
                "range": {"start": 0, "end": 4, "pitches": [42, 42]},
                "notes": [_NOTE | {"pitch": 42}],
            },
            {"target": CLIP_REF, "range": "all", "notes": []},
            {"target": ARRANGER_CLIP_REF, "range": "all", "notes": [_NOTE]},
            {
                "target": ARRANGER_CLIP_REF,
                "range": {"start": 8, "end": 16},
                "update": {"velocityScale": 0.7, "pitchShift": -12},
            },
            {
                "target": CLIP_REF,
                "notes": [
                    {"beat": 0.5, "pitch": 42, "chance": 0.7, "velocitySpread": 0.2},
                    {
                        "beat": 3.5,
                        "pitch": 38,
                        "repeat": {"count": 3},
                        "recurrence": {"length": 4, "mask": [False, False, False, True]},
                    },
                ],
            },
        ),
    ),
}

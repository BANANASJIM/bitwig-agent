from __future__ import annotations

from typing import Annotated, Literal, Self

from pydantic import ConfigDict, Field, field_validator, model_validator

from bitwig_agent.protocol.analysis import PAGING_FIELDS, RUN_ID
from bitwig_agent.protocol.annotations import ADD
from bitwig_agent.protocol.base import (
    NOT_RECORDING,
    Nonempty,
    StatusArgs,
    StrictModel,
    ToolSpec,
    long_timeout,
    omitted,
    validate_local_path,
)
from bitwig_agent.protocol.clips import ClipNote
from bitwig_agent.protocol.devices import DEVICE_REF_EXAMPLE, Insert
from bitwig_agent.protocol.limits import PRESET_PAGE, RENDER_TIMEOUT_MS, TRACK_WINDOW
from bitwig_agent.protocol.positions import TrackPosition
from bitwig_agent.protocol.refs import ClipRef, DeviceRef, TrackRef

MAX_SEARCH_TAGS = 32


class PresetSearchArgs(StatusArgs):
    query: str = omitted(
        min_length=1,
        max_length=4096,
        description="Words that must all occur in the preset name, folders, package, creator or readable metadata; case, spaces and punctuation ignored.",
    )
    deviceName: str = omitted(
        min_length=1,
        max_length=4096,
        description="Device name (readable metadata) or a folder named for it, e.g. Polymer, Poly Grid, Convolution.",
    )
    deviceType: Literal["instrument", "audio-effect", "note-effect"] = omitted(
        description="Only presets whose readable metadata gives this type; encrypted package presets have none."
    )
    category: str = omitted(
        min_length=1,
        max_length=4096,
        description="Preset/device category from readable metadata, or a folder name (e.g. Synth Bass, Drums).",
    )
    tags: Annotated[list[Nonempty], Field(min_length=1, max_length=MAX_SEARCH_TAGS)] | Nonempty = omitted(
        description="Tag words that must all appear in the preset's readable header tags (list or space-separated string, e.g. ['dark', 'warm'] or 'dark warm'); case-insensitive exact tag match; encrypted package presets have no readable tags."
    )
    limit: int = Field(
        default=25,
        ge=1,
        le=PRESET_PAGE,
        description=f"Maximum matching presets returned per page (default 25, max {PRESET_PAGE}).",
    )
    offset: int = Field(
        default=0,
        ge=0,
        le=1000000,
        description="Matching presets to skip (default 0); pass a previous window.nextOffset to read the next page.",
    )

    @model_validator(mode="after")
    def validate_tags(self) -> Self:
        if self.tags is None:
            return self
        items = [self.tags] if isinstance(self.tags, str) else self.tags
        if not [w for item in items for w in item.split() if w]:
            raise ValueError("tags must contain a word")
        return self


PRESET_EXTENSION = ".bwpreset"
TAG_SPACE = " \t\n\x0b\f\r"  # the whitespace Bitwig splits tags on (Java regex \s)


class PresetSaveArgs(StatusArgs):
    target: DeviceRef
    path: str = Field(
        max_length=4096,
        description="The new .bwpreset file; its name is the preset's name. Absolute; no ~ expansion; refused if it exists; missing folders are created. To make it a library preset, put it in <a presets.search user root>/Presets/<device name>/, where Bitwig's own Save Preset puts it.",
    )
    creator: Nonempty = omitted(
        description="Creator; by default the one the device's preset already names, else Bitwig's own user name, as the Save Preset dialog fills in."
    )
    category: Nonempty = omitted(
        description="Preset category, e.g. Pad or Bass; by default the one the device's preset already names."
    )
    tags: Nonempty = omitted(
        description="Tags as words separated by spaces, e.g. 'dark warm'; saved as the dialog saves them: lower case, sorted, each once. By default the device's preset's tags."
    )
    description: Nonempty = omitted(description="Free text; by default the device's preset's description.")

    @model_validator(mode="after")
    def validate_path(self) -> Self:
        path = validate_local_path(self.path)
        if path.suffix.lower() != PRESET_EXTENSION:
            raise ValueError("path must name a .bwpreset file")
        if self.tags is not None and not self.tags.strip(TAG_SPACE):
            raise ValueError("tags must contain a word")
        return self


SCAN_LOW, SCAN_HIGH, SCAN_STEP = 0, 127, 1
SCAN_DURATION, SCAN_GAP, SCAN_VELOCITY = 0.5, 0.5, 100
SCAN_MARGIN_DB = 6.0
SCAN_SILENCE_DB = -90.0
ATTACK_WITHIN_DB = 3.0
ATTACK_WINDOW_SECONDS = 0.01
TAIL_CEILING_BEATS = 32.0
TAIL_WINDOW_SECONDS = 0.1
AUDITION_PAGE = 25
AUDITION_PAGING_FIELDS = PAGING_FIELDS - {"nodeLimit", "nodeOffset", "cacheDir"} | {"directory", "reveal"}
Key = Annotated[int, Field(ge=0, le=127)]


class AuditionItem(StrictModel):
    model_config = ConfigDict(extra="allow")
    insert: Insert = Field(description="The insert object of a presets.search or devices.catalog row, unchanged.")

    @model_validator(mode="after")
    def validate_kind(self) -> Self:
        if self.model_extra and "track" in self.model_extra:
            raise ValueError("an item is a preset row (insert) or a track, not both")
        return self


class AuditionTrackItem(StrictModel):
    track: TrackRef = Field(
        description="A track of the project (tracks.list ref): its copy, made by tracks.duplicate, plays the test material through the track's own device chain."
    )


class AuditionScan(StrictModel):
    low: Key = omitted(description=f"Lowest key scanned (default {SCAN_LOW}).")
    high: Key = omitted(description=f"Highest key scanned (default {SCAN_HIGH}).")
    step: Annotated[int, Field(ge=1, le=127)] = omitted(description=f"Keys between scanned keys (default {SCAN_STEP}).")
    duration: Annotated[float, Field(gt=0, le=64)] = omitted(
        description=f"Beats each scanned note is held (default {SCAN_DURATION})."
    )
    gap: Annotated[float, Field(ge=0, le=64)] = omitted(
        description=f"Beats of silence after each scanned note (default {SCAN_GAP}); a long attack or release needs more."
    )
    velocity: Annotated[int, Field(ge=1, le=127)] = omitted(
        description=f"Velocity of every scanned note (default {SCAN_VELOCITY})."
    )

    @model_validator(mode="after")
    def validate_range(self) -> Self:
        if (self.low if self.low is not None else SCAN_LOW) > (self.high if self.high is not None else SCAN_HIGH):
            raise ValueError("scan low must not be above high")
        return self


class PresetAuditionArgs(StrictModel):
    timeoutMs: int = long_timeout(RENDER_TIMEOUT_MS, RENDER_TIMEOUT_MS)
    items: Annotated[list[AuditionItem | AuditionTrackItem], Field(min_length=1, max_length=TRACK_WINDOW)] = omitted(
        description="Rows of presets.search or devices.catalog, unchanged (only insert is required; the row is echoed back in requested), or {track: trackRef}. A preset gets its own temporary instrument track; an audio-effect or note-effect device is refused. A track is auditioned as its copy (tracks.duplicate: devices and modulation kept), whose clips are deleted and, by default, whose automation is cleared so it plays at the original's current static values; a track with an active send is refused; the original is never written."
    )
    phrase: Annotated[list[ClipNote], Field(min_length=1)] | ClipRef = omitted(
        description="Notes (as clips.insert takes them, beats from the phrase start) played on every track after the pre-roll, or a note clip (launcher or arranger ref) whose notes, loop length, expressions and operators are played (read with notes.get); loudness is measured over them."
    )
    scan: AuditionScan | Literal[False] = omitted(
        description="Key sweep that finds which keys sound, one note per key after the phrase; a Drum Machine scans its own pads instead. false: no sweep. Default: every key 0..127."
    )
    preRollBeats: Annotated[float, Field(ge=0, le=256)] = omitted(
        description="Silent beats before the first note (default one bar)."
    )
    tailBeats: Annotated[float, Field(ge=0, le=256)] = omitted(
        description=f"Longest tail rendered after the last note (default {TAIL_CEILING_BEATS:g} beats); each stem is trimmed where its release falls to the noise floor, tailCut tells when a release outlasted this."
    )
    automation: Literal["static", "keep"] = omitted(
        description="Track items: static (default) clears the copy's arranger automation lanes so it plays at its current values; keep leaves them."
    )
    blind: bool = omitted(
        description="Number the stems anonymously: files and rows carry a label and no name, preset or track until presets.audition run=<runId> reveal=true; key.json holds the mapping."
    )
    reveal: bool = omitted(description="With run of a blind audition: show which label is which item.")
    keep: bool = omitted(description="Keep the temporary tracks (default false: delete them after the render).")
    position: TrackPosition = omitted(description='Where the tracks go: "end" (default), "start" or an anchor.')
    match: bool = omitted(
        description="Write an equal-loudness copy of every sounding stem, lowered to the quietest one (default true)."
    )
    directory: Nonempty = omitted(
        description="Absolute folder for runs (default $XDG_CACHE_HOME/bitwig-agent/audition)."
    )
    limit: Annotated[int, Field(ge=1, le=PRESET_PAGE)] = omitted(
        description=f"Rows returned (default {AUDITION_PAGE})."
    )
    offset: Annotated[int, Field(ge=0, le=100000)] = omitted(description="Rows to skip (default 0).")
    run: Annotated[str, Field(pattern=RUN_ID)] = omitted(
        description="A runId from an earlier call: follow its render if it is still running, finish the cleanup and the measurements, or page a finished run, without inserting or rendering again."
    )

    @field_validator("directory")
    @classmethod
    def validate_directory(cls, value: str) -> str:
        validate_local_path(value)
        return value

    @model_validator(mode="after")
    def validate_audition(self) -> Self:
        if self.run is not None:
            if extra := self.model_fields_set - AUDITION_PAGING_FIELDS:
                raise ValueError(f"run continues a stored run; {sorted(extra)} start a new audition")
            return self
        if self.reveal is not None:
            raise ValueError("reveal needs run")
        tracks = [i.track.id.lower() for i in self.items or () if isinstance(i, AuditionTrackItem)]
        if len(set(tracks)) != len(tracks):
            raise ValueError("a track may be given once")
        if self.items is None:
            raise ValueError("items is required unless run is given")
        if self.phrase is None and self.scan is False:
            raise ValueError("give a phrase or leave the scan on: there would be nothing to play")
        return self


PRESETS_AUDITION_DESCRIPTION = (
    "Audition instrument presets and your own tracks in one call (client-side; needs the optional audio extra and the transport stopped): "
    "puts each preset row of items on its own temporary instrument track at the end of the OPEN project, and each {track: ref} item on a copy of that track (tracks.duplicate right after the original: its devices and modulation are kept, its arranger clips are deleted, its arranger automation lanes are cleared unless automation=keep, so it plays at the original's current static values; the original is never written; a group, effect, hybrid or audio track, a track without an instrument, one whose launcher clips play or are queued and one with an active or unobserved send are refused before anything is written), plays the same phrase "
    "(notes, or a note clip whose notes, expressions and operators are read with notes.get; an operator that rolls per play, such as chance, is re-rolled per track and warned) and a key sweep (scan) on every track, renders all stems in ONE export.audio job (FLAC 24-bit) with a tail of up to tailBeats (default "
    + f"{TAIL_CEILING_BEATS:g}"
    + " beats), deletes exactly "
    "the tracks it inserted or copied, trims each stem where its release falls to the noise floor (releaseSeconds; tailCut only when a release outlasts the tail, the warning names the beats to raise tailBeats above), and measures each stem with audio.analyze: loudness over the phrase (over the sweep when the phrase is silent, loudnessSource says which, with a warning), which keys sound "
    "(a key sounds when the level of its note window, the note plus its release up to the next note, rises "
    + str(SCAN_MARGIN_DB)
    + " dB above the noise floor, the pre-roll's level but never below "
    + str(int(SCAN_SILENCE_DB))
    + " dBFS, so a digitally silent pre-roll does not hide a quiet note; keyLevelsDb gives every scanned key's window level in dB, null when silent; a Drum Machine is scanned on its own pads), attack (time to within "
    + str(ATTACK_WITHIN_DB)
    + " dB of the window's loudest "
    + str(int(ATTACK_WINDOW_SECONDS * 1000))
    + " ms; bounded by the scan note's duration, so a swell longer than scan.duration reads short) and whether the tail was cut. Each row of items in the "
    "result: requested, track, device, presetName and identity (confirmed when the preset the device reports equals the "
    "file name, mismatch when not, unknown when it could not be told; the device name is never evidence), file, silent, "
    "loudness, soundingKeys, keyLevelsDb, noiseFloorDb, range, scanSource (pads|range), scanVelocity, scanDuration, attackMs, tailCut, warnings, "
    "and with match the equal-loudness copy (matchedFile, gainDb: only lowered, to the quietest sounding stem). A track row has the same shape with requested.track and no identity; its stem is the copy's own output with its test notes, played at the original's current static values (automation lanes cleared, row automation says which could not be) through its whole device chain, without master or group bus processing. A track with an active send (or sends that could not be fully observed) is refused (not_applied, sends_not_supported, nothing written) because the audio its returns add is not auditioned yet. A lane that still holds automation clips after the clips are deleted refuses the row (unsupported_scope; automation=keep plays them). Export warnings (a launcher clip overriding the arranger) come through in warnings. The row warns about automation lanes that could not be cleared, input or sidechain taken from another track (which plays in the render), a muted or soloed track and note effects before the instrument. A row "
    "whose device is not an instrument ends not_applied (not_instrument) and is not rendered; a write Bitwig refuses ends only its row, one whose outcome was not observed stops the run. Nothing is scored or "
    "ranked: listen and choose. original {viewHashBefore, viewHashAfter, equal, trackIdsEqual} compares song.view's "
    "hash and the track ids before and after (the method writes only the refs it inserted and never saves; the project "
    "is marked modified and Undo keeps the steps). cleanup {deleted, unknown, refused, leftovers}: a delete that ended unknown "
    "(unknown) or came back not_applied (refused, with its reason) is never retried and its track stays; a track still "
    "in the project, or that may be, makes the call's outcome unknown (never applied) whatever its items ended, with next "
    "naming the tracks to look for in tracks.list (by item in a blind run). Files and manifest.json live in the run folder. A render that outlives timeoutMs returns "
    "{job, runId, next} (a running job, exit code 4): call presets.audition run=<runId> to follow it (a second call on the same run meanwhile is busy), finish the "
    "cleanup and measure; a run interrupted before the render only cleans its tracks (reason interrupted) and "
    "never re-inserts or renders again. blind=true numbers the stems anonymously (files and rows carry label, no name, preset or track; key.json beside manifest.json holds the mapping, and run=<runId> reveal=true shows it): it is a presentation discipline, manifest.json still names everything. --format=jsonl|csv|tsv [--fields=...] prints one row per item."
)


PRESETS_SEARCH_DESCRIPTION = "Search the user's preset library and installed packages offline by file name and folders (no host call): query words, deviceName (name or folder, e.g. Polymer, Convolution), deviceType, category, tags (list or space-separated words that must all match readable header tags, case-insensitive), limit/offset. window {offset, limit, total, complete, nextOffset?} reports pagination; when complete is false, pass window.nextOffset as offset to fetch the next page. User-library presets expose device, deviceType, category, creator, comment and tags from their plain header; package presets are encrypted, so they carry only path, creator, package and folders. Each hit has insert {kind: file, path}: pass it to devices.insert. Insertion and the resulting sound are verified separately: a hit is a file, not proof it loads. It walks the user library (~/Bitwig Studio/Library) and installed packages (~/.BitwigStudio/installed-packages plus the macOS and Windows locations; BITWIG_PRESET_ROOTS replaces the roots) for .bwpreset files. Readable headers also give deviceCategory, and tags (a word list also matched by query words and exact-filtered by tags); encrypted package presets carry metadataReadable false, and deviceName then matches their folder names and category their folder and package names. Query words found in the name or folders rank above words found only in other fields, and an exact name match ranks first."


PRESETS_SAVE_DESCRIPTION = "Save a device's current state as a new .bwpreset file through the calls Bitwig's own Save Preset dialog makes (version-gated), changing no setting and not the project: Grid, built-in and plug-in devices, at the root or inside a chain. The preset's name is the file's name; creator, category, tags and description are written into its plain header, which presets.search reads. External samples are embedded, as the dialog does by default: the referenced samples are copied into the preset, so it can be as large as they are, and a large save may still be running at the deadline (an unknown result: inspect the file, never retry). Refused right before the job starts (an error, nothing written): an existing path (target_exists), a nearest existing folder that is not writable (invalid_target); missing folders are created. Bitwig's writer overwrites, so a file created at that path in the milliseconds before it writes is replaced. applied {file, bytes, name, ref, verification file_readback} once Bitwig's save job ended and the file's header parses to its end and holds the metadata written; load it with devices.insert {kind: file, path}. Ended without a file: unknown, reason job_failed (Bitwig shows an error dialog: ask the user to press OK, then inspect the folder). Not ended in time (deadline), or a header that does not read back (readback_mismatch): unknown; inspect the file, never retry. tags without a word are invalid; an empty creator is invalid (omit it to keep the creator the device's preset names, else Bitwig's own user name). Packaged samples are not embedded. A preset saved outside the user library (<user library>/Presets/<device name>/) is found by presets.search only with BITWIG_PRESET_ROOTS."


SPECS: dict[str, ToolSpec] = {
    "presets.search": ToolSpec(
        PresetSearchArgs,
        PRESETS_SEARCH_DESCRIPTION,
        True,
        examples=({"query": "warm pad", "deviceName": "Polymer", "limit": 10},),
        host=False,
        records="presets",
    ),
    "presets.audition": ToolSpec(
        PresetAuditionArgs,
        PRESETS_AUDITION_DESCRIPTION,
        False,
        examples=(
            {"items": [{"name": "Warm Pad", "insert": {"kind": "file", "path": "/presets/Warm Pad.bwpreset"}}]},
            {
                "items": [{"insert": {"kind": "file", "path": "/presets/Bass.bwpreset"}}],
                "phrase": [{"beat": 0, "pitch": 48, "velocity": 100, "duration": 2}],
                "scan": {"low": 36, "high": 72, "step": 2},
            },
            {"run": "20261211T120000000000Z-0123abcd"},
        ),
        host=False,
        annotations=ADD,
        records="items",
    ),
    "presets.save": ToolSpec(
        PresetSaveArgs,
        PRESETS_SAVE_DESCRIPTION,
        False,
        examples=(
            {
                "target": DEVICE_REF_EXAMPLE,
                "path": "/home/me/Bitwig Studio/Library/Presets/Polymer/Night Pad.bwpreset",
                "category": "Pad",
                "tags": "dark warm",
            },
        ),
        requires=NOT_RECORDING,
        annotations=ADD,
    ),
}

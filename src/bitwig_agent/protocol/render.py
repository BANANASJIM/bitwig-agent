from __future__ import annotations

from typing import Annotated, Literal, Self

from pydantic import Field, model_validator

from bitwig_agent.protocol.annotations import EDIT
from bitwig_agent.protocol.base import (
    MAX_BEAT,
    STOPPED,
    TRACK,
    StrictModel,
    ToolSpec,
    has_control_character,
    long_timeout,
    omitted,
    validate_local_path,
)
from bitwig_agent.protocol.limits import RENDER_DEFAULT_TIMEOUT_MS, RENDER_TIMEOUT_MS, TRACK_WINDOW
from bitwig_agent.protocol.refs import TrackRef

TRACK_REF = {"kind": "track", "id": TRACK, "name": "Lead"}
FileType = Literal["wav", "flac", "mp3", "ogg", "opus"]
FLOAT_BIT_DEPTH = 32
RENDER_MAX_BEATS = MAX_BEAT
RENDER_MAX_LENGTH = 65536
_BASE_NAME_ILLEGAL_CHARS = frozenset('/\\<>:"|?*')
_WINDOWS_RESERVED_NAMES = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
        "COM\u00b9",
        "COM\u00b2",
        "COM\u00b3",
        "LPT\u00b9",
        "LPT\u00b2",
        "LPT\u00b3",
    }
)


def _validate_base_name(name: str) -> None:
    stem = name.split(".", 1)[0].rstrip().upper()
    if (
        name != name.strip()
        or name.startswith(".")
        or any(ch in _BASE_NAME_ILLEGAL_CHARS for ch in name)
        or has_control_character(name)
        or stem in _WINDOWS_RESERVED_NAMES
    ):
        raise ValueError(
            "baseName must not contain '/', '\\', '<', '>', ':', '\"', '|', '?', '*', "
            "control characters, a leading dot, surrounding whitespace, or a Windows reserved device name"
        )


class RenderRangeArgs(StrictModel):
    timeoutMs: int = long_timeout(RENDER_DEFAULT_TIMEOUT_MS, RENDER_TIMEOUT_MS)
    start: float = Field(
        ge=0, le=RENDER_MAX_BEATS, description="Range start in quarter-note beats from the project start."
    )
    end: float = Field(
        ge=0,
        le=RENDER_MAX_BEATS + RENDER_MAX_LENGTH,
        description="Range end, after start and at most 65536 beats later.",
    )

    @model_validator(mode="after")
    def validate_range(self) -> Self:
        if self.end <= self.start or self.end - self.start > RENDER_MAX_LENGTH:
            raise ValueError("end must be after start, at most 65536 beats later")
        return self


class ExportAudioArgs(RenderRangeArgs):
    sources: Annotated[list[TrackRef | Literal["master"]], Field(min_length=1, max_length=TRACK_WINDOW)] = Field(
        description='"master" and/or track refs from tracks.list (audio, instrument, effect or group tracks); one file each, in this order.'
    )
    directory: str = Field(max_length=4096, description="Existing absolute folder for the files. No ~ expansion.")
    baseName: str = Field(
        min_length=1,
        max_length=128,
        description="File name without extension: <baseName>.<fileType> for one source, <baseName>-01, -02, ... for several.",
    )
    fileType: FileType | Annotated[list[FileType], Field(min_length=1)] = Field(
        description="wav, flac, mp3, ogg (Vorbis) or opus, or a list of distinct types rendered in one pass: one file per source and type."
    )
    bitDepth: Literal[16, 24, 32] = omitted(
        description="Default 24; 32 = 32-bit float (wav only). Applies to wav/flac; mp3/ogg/opus use Bitwig's high quality setting."
    )
    sampleRate: Literal[44100, 48000] = omitted(description="Omitted: the current engine rate.")
    tap: Literal["post_fader", "pre_fader"] = omitted(description="Default post_fader.")
    dither: bool = omitted()
    overwrite: bool = omitted(description="Allow replacing existing files with the same names.")

    @model_validator(mode="after")
    def validate_export(self) -> Self:
        keys = [source if isinstance(source, str) else source.id.lower() for source in self.sources]
        if len(set(keys)) != len(keys):
            raise ValueError("sources must be distinct")
        validate_local_path(self.directory)
        _validate_base_name(self.baseName)
        types = self.fileType if isinstance(self.fileType, list) else [self.fileType]
        if len(set(types)) != len(types):
            raise ValueError("fileType entries must be distinct")
        if "flac" in types and self.bitDepth == FLOAT_BIT_DEPTH:
            raise ValueError("flac supports bitDepth 16 or 24")
        return self


class TracksBounceArgs(RenderRangeArgs):
    targets: Annotated[list[TrackRef], Field(min_length=1, max_length=TRACK_WINDOW)] = Field(
        description="Audio, instrument or group track refs from tracks.list to bounce: in place each one's main arranger lane gets the audio, otherwise a new track right after each one (after a group's tracks)."
    )
    tap: Literal["pre_fx", "pre_fader", "post_fader"]
    inPlace: bool = Field(
        default=True,
        description="true: the bounced audio replaces the range in the track's own lane. false: it goes onto a new audio track inserted right after the track, which is left unchanged.",
    )

    @model_validator(mode="after")
    def validate_distinct(self) -> Self:
        if len({target.id.lower() for target in self.targets}) != len(self.targets):
            raise ValueError("targets must be distinct")
        return self


EXPORT_AUDIO_DESCRIPTION = (
    "Renders each track as it is set to play over a beat range (sources, and a fileType list, must be distinct; baseName has no / or \\, control characters, leading dot or surrounding whitespace; fileType flac refuses bitDepth 32): the Arranger timeline only while the track follows the arranger. A track playing a launcher clip overrides the arranger and renders that clip instead; a track stopped from the launcher renders silent whatever the arranger holds; a launcher clip not playing is never in the file unless clips.copy put it on the arranger (to {track, start}). Per requested track whose render would differ from the arranger in range or be silent the result carries a warning naming the state and the fix, and next: launcher.returnToArrangement target=all (playback state is never changed for you), plus clips.copy where the arranger is empty in range; the files are still written. Writes the master and/or tracks to audio files without the Export Audio dialog, through the job the dialog starts (version-gated). One file per source and file type in directory: <baseName>.<fileType>, or <baseName>-01, -02, ... in sources order for several; a fileType list renders every type in one pass. Refused before dispatch (an error, nothing changed): an existing file unless overwrite (target_exists), a missing directory (invalid_target), a remote-session project (unsupported_scope), playing transport/recording/automation write, a render already running (busy), Bitwig's own refusals (host_refused: engine not connected, no project directory, recording), missing files/plugins (needs_confirmation: Bitwig would ask in a dialog). outcome applied only after the job's completion latch and every file read back: new or changed, nonempty, and for wav/flac a valid header with the requested bit depth and sample rate and at least one frame; for mp3/ogg/opus the container and codec signature (an MPEG frame header, after any ID3 tag; Ogg with a Vorbis or Opus header), not decoded. On success the result is {outcome applied, fileType (echoed as sent: a string for one type, an array for a list), files [{source (\"master\" or the track ref), file, bytes, written, fileType, encoding?, channels?, sampleRate?, bitDepth?, frames?, durationSeconds?, codec? (mp3/vorbis/opus), valid}], mayOpenFileManager, positionRestored, positionReason?, warnings?, next?}; files are source-major; groups render their own master channel. Compressed files are identified (not_mp3, not_ogg, codec_mismatch on a bad signature), not decoded: no bit depth, sample rate or frame count, and silence is not detected (audio.analyze reads WAV: export a WAV alongside to check the level). Completed but not verified: job_failed (an error if nothing was written, else outcome unknown). Bitwig renders into a hidden staging folder in directory; each file is verified there and renamed into place only when every file verifies, so a path never holds a partial file (a failure that changed no target is not_applied, one that moved some is unknown with changedTargets; each files[] row describes its target as it is, the staged file apart under staged, and stagingLeft names a staging folder that could not be removed). The play position is put back to where it was and the result says positionRestored (false with positionReason when it could not be confirmed). On success Bitwig may open the folder in the file manager (mayOpenFileManager). A requested track that has launcher clips but no arranger clip overlapping the range (a group: on none of its tracks) adds a warnings entry to the result (that file would be silent). The call waits up to "
    + str(RENDER_DEFAULT_TIMEOUT_MS)
    + " ms by default, timeoutMs up to "
    + str(RENDER_TIMEOUT_MS)
    + " (a full song takes about a minute); a longer render returns {job:{id, method, state:running, progress}, next} (still running: not an error and not unknown): follow it with jobs.get, which waits and then returns this call's own result; further renders and audio.capture are busy until it completes or you ack its job hold after inspecting. Never resend it; unknown is only a result that cannot be observed. A playing transport is refused rather than stopped. Not covered: compressed-format quality settings, realtime rendering, custom taps, loop/selection-derived ranges, launcher-clip bounce."
)
TRACKS_BOUNCE_DESCRIPTION = (
    "Bounce a beat range of audio, instrument or group tracks (version-gated; no dialog). inPlace true (default, Bitwig's Bounce in Place): each track's main arranger lane gets one audio clip over [start, end) replacing what was there; an instrument track becomes Hybrid (tracks[].trackTypeBefore/trackTypeAfter, warning), which Undo reverts and deleting the clip does not. A group track (Bitwig 6's group Bounce in Place) gets the audio of its output on its own lane, as Bitwig names it (<group> Master-bounce-1); its tracks keep their clips, which the group clip plays over; arranger.list does not read group lanes. inPlace false (the Bounce dialog with In-Place off, on fresh options: the dialog's remembered settings are untouched): each track is left unchanged and a new audio track right after it (after a group's own tracks), named ^<track name> (^<group> Master for a group), gets one audio clip over the range (tracks[].newTrack); with post_fader its fader is set to 0 dB; it needs the new tracks inside the track window (outside_window). Default-named tracks below a new track are renumbered by Bitwig: re-read tracks.list. Either way one undoable action; the audio lives in the project's managed audio folder. Same refusals as export.audio before dispatch; targets must be distinct. outcome applied only after the job's completion latch and arranger readback of every track: in place, exactly one new audio clip at the range and nothing else overlapping it; to a new track, the track's lane unchanged and the new track holding exactly one audio clip at the range (the clip is in tracks[].clip, its ref in tracks[].clipRef, the track in tracks[].track). Result {outcome applied, tracks [{track, newTrack? (inPlace false), clip, clipRef, clipsBefore, clipsAfter, trackTypeBefore, trackTypeAfter, warning?}], nativeUndo:true}; warning is set when the observed public type changed, and the type can lag the job by a flush: re-read tracks.get. Completed with nothing changed: job_failed (an error, nothing changed); any other readback difference: outcome unknown, reason readback_mismatch, and further bounces are refused (hold render.quarantine, refused unresolved) until you inspect arranger.list and ack the hold; only a job's first verification can hold, later jobs.get reads just report. A bounce that completed after its request returned must be verified with jobs.get before the next render. Not covered: bounce options other than the tap (bit depth, dither, real time), launcher-clip bounce, loop/selection ranges, normalization. The call waits up to "
    + str(RENDER_DEFAULT_TIMEOUT_MS)
    + " ms by default, timeoutMs up to "
    + str(RENDER_TIMEOUT_MS)
    + " (a full song takes about a minute); a longer job returns {job:{id, method, state:running, progress}, next} (still running: not an error and not unknown): follow it with jobs.get, which waits, verifies it and returns this call's own result. Never resend it; unknown is only a result that cannot be observed; undo with the Undo action."
)


SPECS: dict[str, ToolSpec] = {
    "export.audio": ToolSpec(
        ExportAudioArgs,
        EXPORT_AUDIO_DESCRIPTION,
        False,
        examples=(
            {
                "sources": ["master"],
                "directory": "/home/me/Music/Exports",
                "baseName": "Agent Sketch",
                "start": 0,
                "end": 64,
                "fileType": "wav",
                "bitDepth": 24,
            },
            {
                "sources": [TRACK_REF],
                "directory": "/home/me/Music/Stems",
                "baseName": "Stem",
                "start": 0,
                "end": 64,
                "fileType": "flac",
                "tap": "pre_fader",
                "overwrite": True,
            },
            {
                "sources": ["master"],
                "directory": "/home/me/Music/Exports",
                "baseName": "Agent Sketch",
                "start": 0,
                "end": 64,
                "fileType": ["wav", "mp3"],
            },
        ),
        annotations=EDIT,
        requires=STOPPED,
        track_parents=True,
    ),
    "tracks.bounce": ToolSpec(
        TracksBounceArgs,
        TRACKS_BOUNCE_DESCRIPTION,
        False,
        examples=(
            {"targets": [TRACK_REF], "start": 0, "end": 16, "tap": "post_fader", "inPlace": True},
            {"targets": [TRACK_REF], "start": 0, "end": 16, "tap": "post_fader", "inPlace": False},
        ),
        annotations=EDIT,
        requires=STOPPED,
        track_parents=True,
    ),
}

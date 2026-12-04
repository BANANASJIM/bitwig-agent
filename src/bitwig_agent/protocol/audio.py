from __future__ import annotations

from typing import Annotated, Literal, Self

from pydantic import Field, field_validator, model_validator

from bitwig_agent.protocol.annotations import EDIT, SET
from bitwig_agent.protocol.base import Nonempty, OnlyTrue, StatusArgs, ToolSpec, omitted, validate_local_path
from bitwig_agent.protocol.refs import TrackRef
from bitwig_agent.protocol.sections import SECTIONS_FIELD, SpanArgs


class AudioRouteArgs(StatusArgs):
    mode: Literal["silent", "restore", "status"]


def wav_path(value: str) -> str:
    validate_local_path(value)
    if not value.lower().endswith(".wav"):
        raise ValueError("path must end in .wav")
    return value


def audio_path(value: str) -> str:
    validate_local_path(value)
    if not value.lower().endswith((".wav", ".flac")):
        raise ValueError("path must end in .wav or .flac")
    return value


class AudioCaptureArgs(StatusArgs):
    seconds: float = Field(ge=0.5, le=120)
    outPath: Nonempty
    overwrite: bool = omitted(description="Replace an existing file; refused by default.")
    fromStart: bool = omitted(
        description="Default true: stop transport, seek to 0, record, start transport, stop after seconds. false records without touching the transport."
    )
    allowAudible: bool = omitted(
        description="Do not require audio.route silent (the signal stays audible). Capture always records Bitwig's own out1/out2, never the default output monitor, so other applications are not in the file."
    )
    soloTrack: TrackRef = omitted(
        description="Really solo this track (a track ref; it is written, so its name must still match) for the recording: its solo is set and every other soloed track cleared, then every changed solo is restored afterwards (also on failure); the result reports soloed/unsoloed/restored. Refuses (not_isolated) while other tracks have playing launcher clips unless stopOthers."
    )
    stopOthers: bool = omitted(
        description="Stop the launcher clips of every other playing track (launcher.stop) before recording; the result lists them. Without soloTrack, nothing is spared: use it with soloTrack."
    )

    @field_validator("outPath")
    @classmethod
    def validate_out_path(cls, value: str) -> str:
        return wav_path(value)


MAX_BANDS = 16
HzBand = Annotated[list[Annotated[float, Field(ge=0, le=96000)]], Field(min_length=2, max_length=2)]


class AudioAnalyzeArgs(SpanArgs):
    sections: SECTIONS_FIELD = omitted(
        description="Analyze each [{name, startBeat|startSeconds, endBeat|endSeconds}] separately; the result lists sections[] with name, the requested bounds, startSeconds/endSeconds analyzed, startClamped/endClamped where the file clamped it, and the fields of one result."
    )
    path: Nonempty
    mode: Literal["level", "onsets", "mono_pitch", "probe", "loudness", "bands", "stereo", "pump", "dynamics"]
    bpm: Annotated[float, Field(ge=20, le=666)] = omitted(
        description="mono_pitch: adds 16th-grid positions; tempo for windowBeats, startBeat/endBeat and sections in beats."
    )
    skipSeconds: Annotated[float, Field(ge=0, le=3600)] = omitted(
        description="Ignore audio before this time; reported times stay relative to the file start."
    )
    method: Literal["flux", "envelope"] = omitted(
        description="onsets/mono_pitch: flux (default) = spectral flux, counts overlapping notes with long decays; envelope = rising crossings of a 5 ms peak envelope."
    )
    threshold: Annotated[float, Field(ge=0.01, le=0.9)] = omitted(
        description="onsets/mono_pitch: flux: how far a flux peak must stand above its neighbourhood, as a fraction of the strongest peak; envelope: fraction of the peak envelope that counts as an onset (default 0.15)."
    )
    windowSeconds: Annotated[float, Field(ge=0.01, le=60)] = omitted(
        description="level: window length (default 0.5); bands: window length (default 8)."
    )
    windowBeats: Annotated[float, Field(ge=0.0625, le=64)] = omitted(
        description="level/bands: window length in beats at bpm (required) instead of windowSeconds; each window gets beat (offsetBeats at file start, default 0)."
    )
    reference: Nonempty = omitted(
        description="level: absolute .wav/.flac to compare against (same span, channel and windows); each window gets rmsDb, referenceRmsDb and deltaDb, plus summary{meanDeltaDb,minDeltaDb,maxDeltaDb}."
    )
    key: str = omitted(
        pattern=r"^[A-Ga-g][#b]?:(ionian|dorian|phrygian|lydian|mixolydian|aeolian|locrian|harmonic_minor)$",
        description="bands: e.g. 'F:aeolian'; adds per-window and overall in-key chroma share (50-1500 Hz peaks folded to pitch classes) and top pitch classes. Drums and noise pollute chroma.",
    )
    spectrogramPath: Nonempty = omitted(
        description="bands: absolute .png path to write a log-frequency spectrogram to (an existing file is replaced)."
    )
    bars: OnlyTrue = omitted(
        description="loudness: adds bars[{bar, startBeat, endBeat, integratedLufs}] for every full bar inside the span (bar 1 starts at beat 0; needs bpm)."
    )
    beatsPerBar: Annotated[float, Field(ge=1, le=32)] = omitted(
        description="bars, dynamics: beats per bar (default 4); dynamics reads the downbeats, the beats that are multiples of it (needs bpm)."
    )
    nearPeakDb: Annotated[float, Field(ge=0.1, le=12)] = omitted(
        description="dynamics: nearPeakRatio counts the samples within this many dB of the peak (default 1)."
    )
    channel: Literal["mid", "left", "right", "side"] = omitted(
        description="Signal analyzed: mid (L+R)/2 (default), left, right or side (L-R)/2; a mono file's one channel is left and right. loudness: default every channel with BS.1770 weights; a channel is measured as mono."
    )

    bands: Annotated[list[HzBand], Field(min_length=1, max_length=MAX_BANDS)] = omitted(
        description="stereo, pump, bands: [[loHz, hiHz], ...] bands (stereo and pump default [[0,120],[120,500],[500,2000],[2000,6000],[6000,16000]]; bands default sub <60, low 60-250, mid 250-2000, high 2000-8000, air above 8000, named by those edges when set); a band starting at 0 is a low-pass, an upper edge is capped just under Nyquist, a band starting above it is listed in skippedBands."
    )

    stepBeats: Annotated[float, Field(ge=0.25, le=16)] = omitted(
        description="pump: beats between the analysis windows, each starting on a multiple of it (default 1; needs bpm)."
    )
    recoveryDb: Annotated[float, Field(ge=0.1, le=12)] = omitted(
        description="pump: the dip has recovered when the band's envelope is within this many dB of its pre-beat level (default 1)."
    )

    dipWindowMs: Annotated[float, Field(ge=5, le=4000)] = omitted(
        description="pump: the dip is the lowest envelope within this many ms of the beat (default 120, at most half of the stepBeats window)."
    )

    referenceLevel: Literal["pre", "settled"] = omitted(
        description="pump: the level dips and recovery are measured against: pre (default) = median envelope 30-10 ms before the beat; settled = 90th percentile over the second half of the window (the level the band reaches again when the beat is long enough, for pumps still recovering at the next beat)."
    )

    @field_validator("path")
    @classmethod
    def validate_path(cls, value: str) -> str:
        return audio_path(value)

    @field_validator("reference")
    @classmethod
    def validate_reference(cls, value: str) -> str:
        return audio_path(value)

    @field_validator("spectrogramPath")
    @classmethod
    def validate_spectrogram_path(cls, value: str) -> str:
        validate_local_path(value)
        if not value.lower().endswith(".png"):
            raise ValueError("spectrogramPath must end in .png")
        return value

    @model_validator(mode="after")
    def validate_mode_options(self) -> Self:
        self._validate_band_modes()
        if self.mode != "bands" and (self.key or self.spectrogramPath):
            raise ValueError("key and spectrogramPath apply to mode=bands only")
        if self.windowBeats is not None and (
            self.mode not in ("level", "bands") or self.bpm is None or self.windowSeconds is not None
        ):
            raise ValueError("windowBeats applies to mode=level or bands, needs bpm and replaces windowSeconds")
        bar_modes = ("loudness", "dynamics") if not self.bars else ("loudness",)
        if (self.bars or self.beatsPerBar is not None) and (self.mode not in bar_modes or self.bpm is None):
            raise ValueError("bars and beatsPerBar apply to mode=loudness (beatsPerBar also dynamics) and need bpm")
        if self.nearPeakDb is not None and self.mode != "dynamics":
            raise ValueError("nearPeakDb applies to mode=dynamics only")
        self._validate_spans()
        if self.reference and self.mode != "level":
            raise ValueError("reference applies to mode=level only")
        return self

    def _validate_band_modes(self) -> None:
        if self.bands is not None:
            if self.mode not in ("stereo", "pump", "bands"):
                raise ValueError("bands applies to mode=stereo, pump or bands only")
            if any(lo >= hi for lo, hi in self.bands):
                raise ValueError("each band is [loHz, hiHz] with loHz below hiHz")
        if self.mode == "stereo" and self.channel is not None:
            raise ValueError("stereo reads left and right; channel does not apply")
        self._validate_pump()

    def _validate_pump(self) -> None:
        options = (self.stepBeats, self.recoveryDb, self.dipWindowMs, self.referenceLevel)
        if self.mode != "pump" and any(v is not None for v in options):
            raise ValueError("stepBeats, recoveryDb, dipWindowMs and referenceLevel apply to mode=pump only")
        if self.mode == "pump" and self.bpm is None:
            raise ValueError("pump needs bpm to find the beats")

    def _validate_spans(self) -> None:
        top = self.given_bounds()
        if self.sections is not None and (self.skipSeconds is not None or self.spectrogramPath):
            raise ValueError("sections replaces skipSeconds and spectrogramPath (one PNG per call)")
        if top and self.skipSeconds is not None:
            raise ValueError("startSeconds/startBeat replace skipSeconds")
        if self.bpm is None and self.uses_beats():
            raise ValueError("startBeat, endBeat and offsetBeats need bpm")


COMPARE_MODES = ("loudness", "stereo", "pump", "dynamics", "level")
Range = Annotated[dict[Literal["min", "max"], float], Field(min_length=2, max_length=2)]


def json_path(value: str) -> str:
    validate_local_path(value)
    if not value.lower().endswith(".json"):
        raise ValueError("a reference path must end in .json")
    return value


def validate_measured(args: SpanArgs, modes: list[str]) -> None:
    """The rules audio.analyze applies to the modes a comparison measures: pump needs bpm, beats need bpm."""
    bpm = getattr(args, "bpm", None)
    if bpm is None and "pump" in modes:
        raise ValueError("pump needs bpm to find the beats")
    if bpm is None and args.uses_beats():
        raise ValueError("startBeat, endBeat and offsetBeats need bpm")


class AudioCompareArgs(SpanArgs):
    sections: SECTIONS_FIELD = omitted(
        description="Compare each [{name, startBeat|startSeconds, endBeat|endSeconds}] separately; findings name their section."
    )
    a: Nonempty = Field(description="Absolute .wav/.flac: the render measured first (the baseline when b is given).")
    b: Nonempty = omitted(
        description="Absolute .wav/.flac of the changed render; its values are compared with a's and with the ranges."
    )
    repeat: Nonempty = omitted(
        description="Absolute .wav/.flac of a second render of a's state (A/A): the larger of twice the difference per field and 0 is the noise a delta must exceed; without it a delta is unknown_noise."
    )
    modes: Annotated[list[Literal[COMPARE_MODES]], Field(min_length=1, max_length=len(COMPARE_MODES))] = omitted(  # type: ignore[valid-type]
        description="audio.analyze modes measured (default loudness); fields are named mode.field."
    )
    reference: Nonempty = omitted(
        description="Absolute .json reference (version 1: levels{level{field{min,max,median,n,p10?,p90?}}}, source) holding the ranges."
    )
    level: Annotated[str, Field(min_length=1, max_length=128)] = omitted(
        description="The reference level to use and the node findings name (default mix)."
    )
    targets: Annotated[dict[str, Range], Field(min_length=1, max_length=256)] = omitted(
        description="Inline {mode.field: {min, max}} ranges for the level; they replace the reference's ranges of those fields."
    )
    limit: Annotated[int, Field(ge=1, le=200)] = omitted(
        description="Findings returned, ranked (default 10); truncated counts the rest."
    )
    bpm: Annotated[float, Field(ge=20, le=666)] = omitted(
        description="Tempo for beats and for the modes that need it (pump, dynamics punch)."
    )
    channel: Literal["mid", "left", "right", "side"] = omitted(description="Signal analyzed, as audio.analyze.")

    @field_validator("a", "b", "repeat")
    @classmethod
    def validate_audio(cls, value: str) -> str:
        return audio_path(value)

    @field_validator("reference")
    @classmethod
    def validate_json(cls, value: str) -> str:
        return json_path(value)

    @model_validator(mode="after")
    def validate_compare(self) -> Self:
        if self.repeat is not None and self.b is None:
            raise ValueError("repeat gives the noise of a delta and needs b")
        if self.b is None and self.reference is None and self.targets is None:
            raise ValueError("give b, a reference or targets to compare with")
        modes = self.modes or ["loudness"]
        for name, bounds in (self.targets or {}).items():
            if name.split(".")[0] not in modes:
                raise ValueError(f"target {name!r} is not a field of the measured modes {modes}")
            if bounds["min"] > bounds["max"]:
                raise ValueError("a target needs min <= max")
        validate_measured(self, modes)
        return self


class AudioExportReferenceArgs(SpanArgs):
    paths: Annotated[list[Nonempty], Field(min_length=1, max_length=64)] = Field(
        description="Absolute .wav/.flac renders the ranges are built from (the reference tracks, or finished runs)."
    )
    outPath: Nonempty = Field(
        description="Absolute .json path of the reference to write (refused if it exists unless overwrite)."
    )
    overwrite: OnlyTrue = omitted(description="Replace an existing outPath.")
    modes: Annotated[list[Literal[COMPARE_MODES]], Field(min_length=1, max_length=len(COMPARE_MODES))] = omitted(  # type: ignore[valid-type]
        description="audio.analyze modes measured (default loudness); ranges are named mode.field."
    )
    level: Annotated[str, Field(min_length=1, max_length=128)] = omitted(
        description="The reference level the ranges are stored under (default mix)."
    )
    bpm: Annotated[float, Field(ge=20, le=666)] = omitted(
        description="Tempo for beats and for the modes that need it (pump, dynamics punch)."
    )
    channel: Literal["mid", "left", "right", "side"] = omitted(description="Signal analyzed, as audio.analyze.")

    @field_validator("paths")
    @classmethod
    def validate_audio_paths(cls, value: list[str]) -> list[str]:
        return [audio_path(v) for v in value]

    @field_validator("outPath")
    @classmethod
    def validate_out(cls, value: str) -> str:
        return json_path(value)

    @model_validator(mode="after")
    def validate_export(self) -> Self:
        if self.sections is not None:
            raise ValueError(
                "a reference holds whole-span values; sections do not apply (use startBeat/endBeat or seconds)"
            )
        validate_measured(self, self.modes or ["loudness"])
        return self


AUDIO_ROUTE_DESCRIPTION = "Linux/PipeWire only (else unsupported_platform); client-side, no host call. mode=silent moves Bitwig Studio's out1/out2 links to a 'bwtest' null sink (created if absent), remembering the previous targets in a state file; restore re-links exactly those and drops the bwtest links; status lists current links and whether output is silent. Idempotent: silent/restore read the links back and return outcome applied (already_matched when no link changed) with verification system_readback, status carries none; a pw-link that fails, or links that do not read back as requested, return outcome unknown (inspect with mode=status). Never touches other applications. Restore when done, or Bitwig stays silent."
AUDIO_CAPTURE_DESCRIPTION = "Linux/PipeWire only; client-side. Records Bitwig's output into an absolute .wav (existing file refused unless overwrite=true). Records Bitwig's own output ports (out1/out2) through a dedicated pw-record node linked by pw-link; only links the capture created are removed afterwards, the user's links and other applications' audio are never involved. Needs audio.route silent (else not_isolated) unless allowAudible=true, which only waives that requirement (the signal stays audible). fromStart (default true): stop transport, seek to 0, start recording, play, stop after seconds; false leaves the transport alone. Isolation: playing launcher clips are read first (context.get) and the result carries otherTracksPlaying, the names of every track with a playing launcher clip, plus a warning when it is not empty, since those clips may be in the recording; with soloTrack a successful capture always returns [] (other playing tracks are refused with their names in the not_isolated details, or stopped by stopOthers). soloTrack=<track ref> really solos that track: the solo states of all tracks are read (tracks.list + tracks.get), solo is set on the target and cleared on other soloed tracks (tracks.set), and every changed state is restored afterwards, also on failure; the result carries soloed, unsoloed, previousSolo and restored (restoreFailed if a restore write failed). It refuses (not_isolated, nothing recorded) while other tracks have playing launcher clips; stopOthers=true (with soloTrack) first stops those clips (stoppedTracks lists them). Returns outcome (applied; unknown with a reason when a transport stop or solo restore could not be confirmed), path, duration, peak, rms, clipping, silent, and transportStopped: true when fromStart played the project for the recording and stopped it afterwards (the levels are then the project playing from beat 0). Grid writes need a stopped transport; this leaves it stopped."
AUDIO_ANALYZE_DESCRIPTION = "Offline analysis of one absolute .wav or .flac (the mid signal (L+R)/2 unless channel=left|right|side; 8/16/24/32-bit PCM, float, RF64 or FLAC; no Bitwig needed; needs the optional audio extra, pip install 'bitwig-agent[audio]', else unsupported_platform). mode=level: peak/rms/silenceRatio per window (windowBeats with bpm aligns windows to beats; reference=<other .wav> adds per-window deltaDb and a summary, for A/B such as ducking); onsets: onset times and intervals (method=flux default: spectral flux, handles overlapping long decays; method=envelope: old 5 ms envelope threshold); mono_pitch: per-onset MIDI pitch for monophonic material plus summary (pitch classes, intervals, stepwiseRatio, leaps, range) and 16th-grid positions when bpm is given; probe: signed 10 ms means, for reading a logic/CV signal routed straight to Audio Out as a scope. mode=loudness (all channels): ITU-R BS.1770-4 integrated LUFS (K-weighting, 400 ms blocks, -70 LUFS and -10 LU gates), momentary/short-term maxima, EBU 3342 loudness range, sample peak and a 4x-oversampled true-peak estimate (dBTP); `limits` in the result lists the approximations; at most 1800 s per call; bars=true with bpm adds per-bar integrated LUFS. bands: per windowSeconds (default 8) band energy relative to the window total in dB (sub <60, low 60-250, mid 250-2k, high 2-8k, air >8k Hz), spectral centroid and RMS, plus stereoCorrelation (L/R over the analyzed span); optional key 'F:aeolian' (ionian/dorian/phrygian/lydian/mixolydian/aeolian/locrian/harmonic_minor) adds in-key chroma share per window and overall and top pitch classes (drums pollute chroma; empty when no pitched energy lies in 50-1500 Hz), optional spectrogramPath writes a log-frequency PNG. Windows sample up to 16 frames each. mode=stereo (needs two channels): over the span, L/R correlation, sideFraction (side power / (mid + side)), sideToMidDb and the BS.1770 mono-fold loss monoFoldLu (integrated LU of the mid signal on both channels minus that of L and R; negative = the fold loses level), and the same correlation and side figures per band (bands=[[loHz,hiHz],...], default 0-120, 120-500, 500-2000, 2000-6000, 6000-16000 Hz). mode=pump (needs bpm; offsetBeats places beat 0): per band, the 5 ms RMS envelope in a window of stepBeats (default 1) from every beat of that grid: medianDipDb below the pre-beat level (lowest within dipWindowMs, default 120, of the beat; with dipDbP25/dipDbP75), medianDipMs, medianRecoveryMs (from the dip until within recoveryDb, default 1, of the pre-beat level), recoveredFraction, and envelopeDb, the averaged beat envelope in dB re pre-beat level at envelopeTimesMs; the same bands as stereo. mode=dynamics (all channels, or the one channel named): crestFactorDb (sample peak over RMS), BS.1770 integratedLufs, shortTermMaxLufs and the true-peak estimate, plrLu (true peak minus integrated loudness), psrLu (true peak minus the highest short-term loudness), nearPeakRatio (share of samples within nearPeakDb, default 1, of the peak) and, with bpm, downbeatPunchMedianDb/P25/P75 (peak in the 30 ms after each downbeat of beatsPerBar, default 4, over the RMS 60-10 ms before it). bands also takes bands=[[loHz,hiHz],...] to replace the five default band edges. skipSeconds drops warm-up. Any mode takes a span (startBeat/endBeat with bpm and offsetBeats, or startSeconds/endSeconds) or sections=[{name,startBeat,endBeat}] for one result per section."
AUDIO_COMPARE_DESCRIPTION = (
    "Read-only and offline (no Bitwig; the optional audio extra): measure a, and b, with audio.analyze (modes, default loudness; the same span, "
    "sections and channel) and compare. Against ranges (reference .json of version 1, and/or inline targets {mode.field: {min, max}}; "
    "level picks the reference level): every range of a measured mode is checked, per section; a field outside min..max is a finding in "
    "song.diff's shape (id, node, section, kind different, value, range{lo,hi,median,source}, verdict low|high, deviation{units,amount,rangeWidths}, "
    "refs{file}, suggestion null), and a field that could not be measured (null, not finite, absent) is a finding of kind unknown, so pass is never "
    "true past one. Findings are ranked by range widths outside, at most limit; summary counts in/low/high/unknown, unranged lists measured fields "
    "without a range, unmeasuredRanges lists reference ranges of modes not measured. List fields are compared by name: stereo and pump bands as "
    "mode.bands[0-120].field. Against a previous run (a baseline, b the change): deltas{section,field,before,after,noise,verdict} with verdict "
    "closed, improved, worsened or moved, and quiet counting the unchanged (no move past the field's resolution), within_noise (moved no more than the "
    "noise) and unknown_noise (no repeat) fields; noise = the larger of twice |a - repeat| and the field's resolution, and needs repeat, a second "
    "render of a. pass is true when no field is outside its range or unknown and no delta worsened. Ranges are data: genre profiles are files, never "
    "defaults. Write a reference file with audio.exportReference."
)

AUDIO_EXPORT_REFERENCE_DESCRIPTION = (
    "Offline (no Bitwig; the optional audio extra): measure each of paths with audio.analyze (modes, default loudness; whole span or one "
    "start*/end* span, never sections) and write a version 1 reference .json: per mode.field one range {min, max, median, n, p10?, p90?} over "
    "the files that measured it, under level (default mix), source kind runs. outPath must not exist unless overwrite. Returns {path, level, "
    "files, fields}. Use the file as audio.compare reference."
)

SPECS: dict[str, ToolSpec] = {
    "audio.route": ToolSpec(
        AudioRouteArgs, AUDIO_ROUTE_DESCRIPTION, False, examples=({"mode": "silent"},), host=False, annotations=SET
    ),
    "audio.capture": ToolSpec(
        AudioCaptureArgs,
        AUDIO_CAPTURE_DESCRIPTION,
        False,
        examples=({"seconds": 8, "outPath": "/tmp/bitwig-capture.wav"},),
        host=False,
        annotations=EDIT,
    ),
    "audio.analyze": ToolSpec(
        AudioAnalyzeArgs,
        AUDIO_ANALYZE_DESCRIPTION,
        True,
        examples=(
            {"path": "/tmp/bitwig-capture.wav", "mode": "level"},
            {"path": "/tmp/ducked.wav", "mode": "level", "bpm": 128, "windowBeats": 1, "reference": "/tmp/dry.wav"},
        ),
        host=False,
        summary="Offline analysis of one absolute .wav or .flac (no Bitwig needed; optional audio extra). mode: level, onsets, mono_pitch, probe, loudness (LUFS, LRA, true peak), bands (band energy, centroid, key), stereo (per-band L/R correlation, mono-fold LU), pump (per-band dip and recovery ms after each beat) or dynamics (crest, PLR, PSR, downbeat punch). channel picks mid (default), left, right or side; sections or startBeat/endBeat slice any mode; pump and punch need bpm.",
    ),
    "audio.compare": ToolSpec(
        AudioCompareArgs,
        AUDIO_COMPARE_DESCRIPTION,
        True,
        examples=(
            {"a": "/tmp/v1.wav", "reference": "/tmp/ref.json", "modes": ["loudness", "dynamics"]},
            {"a": "/tmp/v1.wav", "b": "/tmp/v2.wav", "repeat": "/tmp/v1-again.wav"},
            {"a": "/tmp/mix.wav", "targets": {"loudness.integratedLufs": {"min": -12, "max": -8}}},
        ),
        host=False,
        summary="Offline, read-only: compare the loudness, stereo, pump, dynamics or level fields of a render with reference ranges and with a previous render, ranked findings (song.diff's shape) and deltas against noise; pass/fail.",
    ),
    "audio.exportReference": ToolSpec(
        AudioExportReferenceArgs,
        AUDIO_EXPORT_REFERENCE_DESCRIPTION,
        False,
        examples=({"paths": ["/tmp/ref1.wav", "/tmp/ref2.wav"], "outPath": "/tmp/ref.json", "modes": ["loudness"]},),
        host=False,
        annotations=EDIT,
        summary="Offline: write a reference .json (min, max, median, n per field) from the measurements of several renders, for audio.compare.",
    ),
}

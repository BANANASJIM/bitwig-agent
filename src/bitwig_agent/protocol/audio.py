from __future__ import annotations

from collections.abc import Sequence
from typing import Annotated, Literal, Self

from pydantic import Field, field_validator, model_validator

from bitwig_agent.protocol.annotations import EDIT, SET
from bitwig_agent.protocol.base import (
    Nonempty,
    OnlyTrue,
    StatusArgs,
    StrictModel,
    ToolSpec,
    omitted,
    validate_local_path,
)
from bitwig_agent.protocol.limits import CAPTURE_MAX_SECONDS
from bitwig_agent.protocol.monitor import MonitorArgs
from bitwig_agent.protocol.refs import TrackRef
from bitwig_agent.protocol.sections import SECTIONS_FIELD, Beat, Seconds, SpanArgs


class AudioRouteArgs(StatusArgs):
    mode: Literal["silent", "restore", "status"]


def wav_path(value: str) -> str:
    validate_local_path(value)
    if not value.lower().endswith(".wav"):
        raise ValueError("path must end in .wav")
    return value


AUDIO_EXTENSIONS = (".wav", ".flac", ".ogg", ".opus", ".aiff", ".aif", ".mp3")


def audio_path(value: str) -> str:
    validate_local_path(value)
    if not value.lower().endswith(AUDIO_EXTENSIONS):
        raise ValueError(f"path must end in one of {', '.join(AUDIO_EXTENSIONS)}")
    return value


class AudioCaptureArgs(StatusArgs):
    seconds: float = Field(ge=0.5, le=CAPTURE_MAX_SECONDS)
    outPath: Nonempty
    overwrite: bool = omitted(description="Replace an existing file; refused by default.")
    fromStart: bool = omitted(
        description="Default true: stop transport, seek to 0, record, start transport, stop after seconds. false records without touching the transport."
    )
    allowAudible: bool = omitted(
        description="Allow recording without a silent route. An existing silent route stays in effect. Capture targets only Bitwig's output."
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


MIN_BPM, MAX_BPM = 20, 666
MAX_HITS = 4000
MAX_TEMPO_CHANGES = 256
TempoChange = Annotated[list[float], Field(min_length=2, max_length=2)]


class AnalysisHit(StrictModel):
    beat: Beat = omitted(description="Note start in beats (needs bpm or tempoChanges; offsetBeats applies).")
    seconds: Seconds = omitted(description="Note start in seconds from the file start.")
    key: Annotated[int, Field(ge=0, le=127)] = omitted(description="Pad or note key; hits of one key form one pad.")
    velocity: Annotated[int, Field(ge=1, le=127)] = omitted(description="Echoed in the hit row.")

    @model_validator(mode="after")
    def validate_time(self) -> Self:
        if (self.beat is None) == (self.seconds is None):
            raise ValueError("a hit needs beat or seconds, not both")
        return self


def check_tempo_changes(bpm: float | None, changes: list[list[float]] | None) -> None:
    """bpm and tempoChanges are alternatives, and a tempo map is in increasing beat order within the bpm range."""
    if changes is None:
        return
    if bpm is not None:
        raise ValueError("give bpm or tempoChanges, not both")
    beats = [c[0] for c in changes]
    if beats != sorted(set(beats)) or any(not MIN_BPM <= c[1] <= MAX_BPM for c in changes):
        raise ValueError("tempoChanges is [[beat, bpm], ...] in increasing beat order with bpm 20..666")


KEY_SPEC_PATTERN = (
    r"^[A-Ga-g][#b]?:(major|minor|Major|Minor|ionian|dorian|phrygian|lydian|mixolydian|aeolian|locrian|harmonic_minor)$"
)


class AudioAnalyzeArgs(SpanArgs):
    sections: SECTIONS_FIELD = omitted(
        description="Analyze each [{name, startBeat|startSeconds, endBeat|endSeconds}] separately; the result lists sections[] with name, the requested bounds, startSeconds/endSeconds analyzed, startClamped/endClamped where the file clamped it, and the fields of one result, plus overall with the whole-span summary."
    )
    path: Nonempty
    mode: Literal[
        "level",
        "onsets",
        "mono_pitch",
        "probe",
        "loudness",
        "bands",
        "stereo",
        "pump",
        "dynamics",
        "spectrum",
        "hits",
        "key_fit",
    ]
    bpm: Annotated[float, Field(ge=MIN_BPM, le=MAX_BPM)] = omitted(
        description="mono_pitch: adds 16th-grid positions; tempo for windowBeats, startBeat/endBeat and sections in beats."
    )
    tempoChanges: Annotated[list[TempoChange], Field(min_length=1, max_length=MAX_TEMPO_CHANGES)] = omitted(
        description="Tempo map [[beat, bpm], ...] in beat order (each tempo holds until the next) in place of bpm, for beats in sections, spans and hits across tempo changes; offsetBeats is the beat at second 0."
    )
    hits: Annotated[list[AnalysisHit], Field(min_length=1, max_length=MAX_HITS)] = omitted(
        description="hits (required): the note starts of one stem [{beat|seconds, key?, velocity?}]; muted notes and notes of other tracks must be left out. A hit with chance below 1 counts only where the audio shows it."
    )
    refineMs: Annotated[float, Field(ge=0, le=100)] = omitted(
        description="hits: each note time is moved to the onset the audio shows within this many ms (default 20); the move is offsetMs."
    )
    maxWindowMs: Annotated[float, Field(ge=10, le=5000)] = omitted(
        description="hits: a hit's window ends at the next present hit, at the decay to -decayDb or after this many ms (default 500)."
    )
    decayDb: Annotated[float, Field(ge=6, le=80)] = omitted(
        description="hits: the window ends when the 2 ms RMS envelope falls this far below its peak (default 30)."
    )
    cleanMarginDb: Annotated[float, Field(ge=3, le=80)] = omitted(
        description="hits: a hit is clean when its window was not cut by the next hit and the RMS 15 ms before it is at least this far below its peak (default 20)."
    )
    presenceDb: Annotated[float, Field(ge=1, le=40)] = omitted(
        description="hits: a hit sounds when its envelope in the first 30 ms rises this far over the RMS before it (default 6)."
    )
    maxHits: Annotated[int, Field(ge=0, le=MAX_HITS)] = omitted(
        description="hits: how many hit rows to return per result (default 100; 0 returns pads and counts only); pads, hitCount, detectedCount and cleanCount always cover every hit."
    )
    hitOffset: Annotated[int, Field(ge=0, le=MAX_HITS)] = omitted(
        description="hits: hit rows to skip, a previous nextHitOffset."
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
        description="level: absolute audio file (.wav/.flac/.ogg/.opus/.aiff/.aif/.mp3) to compare against (same span, channel and windows); each window gets rmsDb, referenceRmsDb and deltaDb, plus summary{meanDeltaDb,minDeltaDb,maxDeltaDb}."
    )
    key: str = omitted(
        pattern=KEY_SPEC_PATTERN,
        description="bands, key_fit: e.g. 'F:aeolian' or 'D:minor' (major/minor alias ionian/aeolian); bands adds per-window and overall in-key chroma share (50-1500 Hz peaks folded to pitch classes) and top pitch classes; key_fit evaluates dual-band harmonic key fit and clash detection against this key (optional in key_fit: omitted detects the best-fit key).",
    )
    clashThreshold: Annotated[float, Field(ge=0.05, le=0.95)] = omitted(
        description="key_fit: out-of-key share of the bass or body band above which keyClash is true (default 0.28)."
    )
    spectrogramPath: Nonempty = omitted(
        description="bands: absolute .png path to write a log-frequency spectrogram to (an existing file is replaced)."
    )
    bars: OnlyTrue = omitted(
        description="loudness: adds bars[{bar, startBeat, endBeat, integratedLufs}] for every full bar inside the span (bar 1 starts at beat 0; needs bpm or tempoChanges)."
    )
    beatsPerBar: Annotated[float, Field(ge=1, le=32)] = omitted(
        description="bars, dynamics, spectrum: beats per bar (default 4); dynamics reads the downbeats, the beats that are multiples of it; spectrum numbers its spikes' bars with it (needs bpm or tempoChanges)."
    )
    nearPeakDb: Annotated[float, Field(ge=0.1, le=12)] = omitted(
        description="dynamics: nearPeakRatio counts the samples within this many dB of the peak (default 1)."
    )
    hfBand: HzBand = omitted(
        description="spectrum: [loHz, hiHz] of the high band whose envelope p50/p99 and spikes are measured (default [4000, 12000])."
    )
    spikeDb: Annotated[float, Field(ge=1, le=40)] = omitted(
        description="spectrum: a high-band spike stands this many dB above the median of the half second around it (default 8)."
    )
    maxSpikes: Annotated[int, Field(ge=0, le=200)] = omitted(
        description="spectrum: how many of the strongest spikes to list (default 10); hfSpikes counts all."
    )
    channel: Literal["mid", "left", "right", "side"] = omitted(
        description="Signal analyzed: mid (L+R)/2 (default), left, right or side (L-R)/2; a mono file's one channel is left and right. loudness: default every channel with BS.1770 weights; a channel is measured as mono."
    )

    bands: Annotated[list[HzBand], Field(min_length=1, max_length=MAX_BANDS)] = omitted(
        description="stereo, pump, bands: [[loHz, hiHz], ...] bands (stereo and pump default [[0,120],[120,500],[500,2000],[2000,6000],[6000,16000]]; bands default sub <60, low 60-250, mid 250-2000, high 2000-8000, air above 8000, named by those edges when set); a band starting at 0 is a low-pass, an upper edge is capped just under Nyquist, a band starting above it is listed in skippedBands."
    )

    stepBeats: Annotated[float, Field(ge=0.25, le=16)] = omitted(
        description="pump: beats between the analysis windows, each starting on a multiple of it (default 1; needs bpm or tempoChanges, and a span or section inside one tempo)."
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

    def has_tempo(self) -> bool:
        return self.bpm is not None or self.tempoChanges is not None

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
        self._validate_hits()
        if self.key and self.mode not in ("bands", "key_fit"):
            raise ValueError("key applies to mode=bands or key_fit only")
        if self.spectrogramPath and self.mode != "bands":
            raise ValueError("spectrogramPath applies to mode=bands only")
        if self.clashThreshold is not None and self.mode != "key_fit":
            raise ValueError("clashThreshold applies to mode=key_fit only")
        if self.windowBeats is not None and (
            self.mode not in ("level", "bands") or self.bpm is None or self.windowSeconds is not None
        ):
            raise ValueError(
                "windowBeats applies to mode=level or bands, needs bpm (windows of one length cannot follow "
                "tempoChanges: use windowSeconds or sections) and replaces windowSeconds"
            )
        spectrum_only = (self.hfBand, self.spikeDb, self.maxSpikes)
        if self.mode != "spectrum" and any(v is not None for v in spectrum_only):
            raise ValueError("hfBand, spikeDb and maxSpikes apply to mode=spectrum only")
        if self.hfBand is not None and self.hfBand[0] >= self.hfBand[1]:
            raise ValueError("hfBand is [loHz, hiHz] with loHz below hiHz")
        bar_modes = METER_MODES if not self.bars else ("loudness",)
        if (self.bars or self.beatsPerBar is not None) and (self.mode not in bar_modes or not self.has_tempo()):
            raise ValueError(
                "bars and beatsPerBar apply to mode=loudness (beatsPerBar also dynamics and spectrum) and need bpm or tempoChanges"
            )
        if self.nearPeakDb is not None and self.mode != "dynamics":
            raise ValueError("nearPeakDb applies to mode=dynamics only")
        self._validate_spans()
        if self.reference and self.mode != "level":
            raise ValueError("reference applies to mode=level only")
        return self

    def _validate_band_modes(self) -> None:
        if self.bands is not None and any(lo >= hi for lo, hi in self.bands):
            raise ValueError("each band is [loHz, hiHz] with loHz below hiHz")
        if self.bands is not None and self.mode not in ("stereo", "pump", "bands", "hits"):
            raise ValueError("bands applies to mode=stereo, pump, bands or hits only")
        if self.mode == "stereo" and self.channel is not None:
            raise ValueError("stereo reads left and right; channel does not apply")
        self._validate_pump()

    def _validate_hits(self) -> None:
        options = (
            self.hits,
            self.refineMs,
            self.maxWindowMs,
            self.decayDb,
            self.cleanMarginDb,
            self.presenceDb,
            self.maxHits,
            self.hitOffset,
        )
        if self.mode != "hits" and any(v is not None for v in options):
            raise ValueError(
                "hits, refineMs, maxWindowMs, decayDb, cleanMarginDb, presenceDb, maxHits and hitOffset apply to mode=hits only"
            )
        if self.mode == "hits" and self.hits is None:
            raise ValueError("hits needs hits: the note starts to measure")
        if self.tempoChanges is not None and self.mode == "mono_pitch":
            raise ValueError("mono_pitch fits its 16th grid at one tempo: give bpm, not tempoChanges")
        check_tempo_changes(self.bpm, self.tempoChanges)

    def _validate_pump(self) -> None:
        options = (self.stepBeats, self.recoveryDb, self.dipWindowMs, self.referenceLevel)
        if self.mode != "pump" and any(v is not None for v in options):
            raise ValueError("stepBeats, recoveryDb, dipWindowMs and referenceLevel apply to mode=pump only")
        if self.mode == "pump" and not self.has_tempo():
            raise ValueError("pump needs bpm or tempoChanges to find the beats")

    def _validate_spans(self) -> None:
        top = self.given_bounds()
        if self.sections is not None and (self.skipSeconds is not None or self.spectrogramPath):
            raise ValueError("sections replaces skipSeconds and spectrogramPath (one PNG per call)")
        if top and self.skipSeconds is not None:
            raise ValueError("startSeconds/startBeat replace skipSeconds")
        if not self.has_tempo() and (self.uses_beats() or any(h.beat is not None for h in self.hits or ())):
            raise ValueError("startBeat, endBeat, offsetBeats and hits in beats need bpm or tempoChanges")


METER_MODES = ("loudness", "dynamics", "spectrum")
"""The modes beatsPerBar applies to (loudness only with bars): the others never read a bar."""
COMPARE_MODES = ("loudness", "stereo", "pump", "dynamics", "level", "spectrum", "hits")
Range = Annotated[dict[Literal["min", "max"], float], Field(min_length=2, max_length=2)]


GRID_FIELDS = ("dynamics.downbeatPunch",)
"""Fields that exist only where the measurement read a beat grid."""


def needs_grid(field: str) -> bool:
    return field.startswith(GRID_FIELDS)


def json_path(value: str) -> str:
    validate_local_path(value)
    if not value.lower().endswith(".json"):
        raise ValueError("a reference path must end in .json")
    return value


class MeasuredArgs(SpanArgs):
    """What audio.compare and audio.exportReference hand to audio.analyze for each mode they measure: the tempo is
    the one given (never estimated), and every mode that reads a beat grid refuses to run without it."""

    bpm: Annotated[float, Field(ge=MIN_BPM, le=MAX_BPM)] = omitted(
        description="The tempo of the render, for beats in spans and sections, pump, and dynamics' downbeat punch; it is never estimated from the audio."
    )
    tempoChanges: Annotated[list[TempoChange], Field(min_length=1, max_length=MAX_TEMPO_CHANGES)] = omitted(
        description="Tempo map [[beat, bpm], ...] in beat order in place of bpm, as audio.analyze takes it."
    )
    beatsPerBar: Annotated[float, Field(ge=1, le=32)] = omitted(
        description="Beats per bar of the render's meter (default 4), for the downbeats of dynamics' punch and the bars of spectrum's spikes; needs bpm or tempoChanges, and a mode of loudness, dynamics or spectrum."
    )
    channel: Literal["mid", "left", "right", "side"] = omitted(description="Signal analyzed, as audio.analyze.")
    hits: Annotated[list[AnalysisHit], Field(min_length=1, max_length=MAX_HITS)] = omitted(
        description="mode hits (required with it, refused without): the note starts of one stem [{beat|seconds, key?, velocity?}], as audio.analyze takes them; the same hits are measured in every render."
    )

    def has_tempo(self) -> bool:
        return self.bpm is not None or self.tempoChanges is not None

    def validate_measured(self, modes: Sequence[str], fields: Sequence[str] = ()) -> None:
        """The rules audio.analyze applies to the modes measured, and the tempo the named fields need."""
        check_tempo_changes(self.bpm, self.tempoChanges)
        if ("hits" in modes) != (self.hits is not None):
            raise ValueError("hits are the note starts mode=hits measures: give them with it, and only with it")
        needs = [m for m in modes if m == "pump"] + [f for f in fields if needs_grid(f)]
        if self.uses_beats() or any(h.beat is not None for h in self.hits or ()):
            needs.append("beats")
        if needs and not self.has_tempo():
            raise ValueError(f"{', '.join(needs)} need a beat grid: give bpm or tempoChanges (it is never estimated)")
        if self.beatsPerBar is not None and not (self.has_tempo() and set(modes) & set(METER_MODES)):
            raise ValueError("beatsPerBar needs bpm or tempoChanges and a mode of loudness, dynamics or spectrum")


class AudioCompareArgs(MeasuredArgs):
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
        self.validate_measured(modes, list(self.targets or {}))
        return self


class AudioExportReferenceArgs(MeasuredArgs):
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
        self.validate_measured(self.modes or ["loudness"])
        return self


Bar = Annotated[float, Field(ge=-4096, le=4096)]
FADE_MAX_MS = 500
LISTEN_CHANNELS = ("stereo", "left", "right", "mid", "side")
MAX_SEGMENT_BARS = 64


class ListenSpanArgs(StatusArgs):
    """A span in seconds or bars with the tempo that places bars, shared by audio.excerpt and audio.ab."""

    startSeconds: Seconds = omitted(description="Span start in seconds from the file start.")
    endSeconds: Seconds = omitted(description="Span end in seconds.")
    startBar: Bar = omitted(
        description="Span start at the start of this bar (bar 1 starts at beat 0; needs bpm or tempoChanges)."
    )
    endBar: Bar = omitted(
        description="Span end at the start of this bar, so startBar 5, endBar 9 is bars 5-8 (needs bpm or tempoChanges)."
    )
    bpm: Annotated[float, Field(ge=MIN_BPM, le=MAX_BPM)] = omitted(
        description="Tempo of the render; places bars and is never estimated."
    )
    tempoChanges: Annotated[list[TempoChange], Field(min_length=1, max_length=MAX_TEMPO_CHANGES)] = omitted(
        description="Tempo map [[beat, bpm], ...] in beat order in place of bpm."
    )
    beatsPerBar: Annotated[float, Field(ge=1, le=32)] = omitted(description="Beats per bar (default 4).")
    offsetBeats: Beat = omitted(description="The beat at second 0 (default 0; -4 = one 4/4 bar of lead-in).")
    fadeMs: Annotated[float, Field(ge=0, le=FADE_MAX_MS)] = omitted(
        description="Fade length in ms (excerpt: linear fade in and out at the edges, default 0; ab: crossfade centered on each switch and fade at the edges, default 20)."
    )
    monitor: MonitorArgs = omitted(
        description="Simulate a small or narrow-band playback device: mono fold, then high-pass and low-pass, then (ab) the loudness match, then gainDb; the same for both sides of ab. Give a preset and/or highpassHz, lowpassHz, order, mono, gainDb. The result echoes the effective numbers under monitor (simulated: true): conclusions hold for that condition only."
    )
    outPath: Nonempty = Field(
        description="Absolute .wav path to write, or an existing directory (the file name is then derived from the inputs)."
    )
    overwrite: OnlyTrue = omitted(description="Replace an existing file; refused by default.")

    def has_tempo(self) -> bool:
        return self.bpm is not None or self.tempoChanges is not None

    @field_validator("outPath")
    @classmethod
    def validate_out_path(cls, value: str) -> str:
        validate_local_path(value)
        return value

    @model_validator(mode="after")
    def validate_listen_span(self) -> Self:
        check_tempo_changes(self.bpm, self.tempoChanges)
        for side in ("start", "end"):
            if getattr(self, f"{side}Seconds") is None and getattr(self, f"{side}Bar") is None:
                raise ValueError(f"give {side}Seconds or {side}Bar")
            if getattr(self, f"{side}Seconds") is not None and getattr(self, f"{side}Bar") is not None:
                raise ValueError(f"give {side}Seconds or {side}Bar, not both")
        uses_bars = self.startBar is not None or self.endBar is not None
        if (uses_bars or self.beatsPerBar is not None or self.offsetBeats is not None) and not self.has_tempo():
            raise ValueError("bars, beatsPerBar and offsetBeats need bpm or tempoChanges")
        for unit in ("Seconds", "Bar"):
            start, end = getattr(self, f"start{unit}"), getattr(self, f"end{unit}")
            if start is not None and end is not None and end <= start:
                raise ValueError(f"end{unit} must be after start{unit}")
        return self


class AudioExcerptArgs(ListenSpanArgs):
    path: Nonempty = Field(description="Absolute .wav/.flac to cut from.")
    channel: Literal[LISTEN_CHANNELS] = omitted(  # type: ignore[valid-type]
        description="stereo (default: left and right), or one mono signal: left, right, mid (L+R)/2 or side (L-R)/2."
    )

    @field_validator("path")
    @classmethod
    def validate_path(cls, value: str) -> str:
        return audio_path(value)


class AudioAbArgs(ListenSpanArgs):
    a: Nonempty = Field(
        description="Absolute .wav/.flac: the render played in the A segments (the loudness reference)."
    )
    b: Nonempty = Field(description="Absolute .wav/.flac: the render played in the B segments, gained to match a.")
    segmentBars: Annotated[float, Field(gt=0, le=MAX_SEGMENT_BARS)] = omitted(
        description="Bars per segment (default 4; needs bpm or tempoChanges)."
    )
    segmentSeconds: Annotated[float, Field(ge=0.5, le=600)] = omitted(
        description="Seconds per segment, in place of segmentBars (no tempo needed)."
    )
    gain: Literal["fixed", "segment"] = omitted(
        description="fixed (default): one gain for all of b, from the integrated loudness of both over the whole span; segment: each b segment is matched to the a segment at the same time."
    )
    mode: Literal["alternate", "replay"] = omitted(
        description="alternate (default): the music runs on and each segment switches file. replay: each segment plays from a, then again from b, so both sides of a switch are the same music (the output is twice the span)."
    )
    crossfade: Literal["linear", "equal_power"] = omitted(
        description="linear (default; two versions of one mix are correlated, so the sum keeps the level) or equal_power (sin/cos; lifts the level of correlated material by up to 3 dB mid-fade)."
    )
    aOffsetSeconds: Annotated[float, Field(ge=-3600, le=3600)] = omitted(
        description="Span time t is at t + this in a (default 0), to align renders with different lead-ins; seconds."
    )
    bOffsetSeconds: Annotated[float, Field(ge=-3600, le=3600)] = omitted(
        description="Span time t is at t + this in b (default 0); b delayed by 0.5 s needs 0.5."
    )
    blind: OnlyTrue = omitted(
        description="Randomize which render is X and which Y; the result and the audio name only X and Y, the mapping is in the manifest file."
    )
    seed: Annotated[int, Field(ge=0, le=2**31)] = omitted(description="Blind: seed of the draw (default random).")

    @field_validator("a", "b")
    @classmethod
    def validate_audio(cls, value: str) -> str:
        return audio_path(value)

    @model_validator(mode="after")
    def validate_ab(self) -> Self:
        if self.segmentBars is not None and (self.segmentSeconds is not None or not self.has_tempo()):
            raise ValueError("segmentBars needs bpm or tempoChanges and excludes segmentSeconds")
        if self.segmentBars is None and self.segmentSeconds is None and not self.has_tempo():
            raise ValueError("give segmentSeconds, or bpm or tempoChanges for the default segmentBars")
        if self.seed is not None and not self.blind:
            raise ValueError("seed applies to blind only")
        return self


AUDIO_ROUTE_DESCRIPTION = "Client-side on Linux/PipeWire or macOS 14.2+ with Core Audio. On macOS status.instance.pid identifies the Bitwig process. mode=silent keeps a private muted tap on its single active stereo audio engine across CLI calls. status reports the managed mute and links, restore releases it. This needs Apple's Command Line Tools to compile the helper on first use. Other applications and the system output device are unchanged. On Linux, without a host call, mode=silent moves Bitwig Studio's out1/out2 links to a 'bwtest' null sink (created if absent), remembering the previous targets in a state file; restore re-links exactly those and drops the bwtest links, then unloads the bwtest sink if silent created it and nothing else links to it (sinkRemoved; a sink that existed before silent stays; one still linked, or a pactl call that fails, keeps its saved module index and a later restore retries it); status lists savedSinkModule, current links and whether output is silent. Idempotent: silent/restore read the links back and return outcome applied (already_matched when no link changed) with verification system_readback, status carries none; a pw-link that fails, or links that do not read back as requested, return outcome unknown (inspect with mode=status). Only the links of Bitwig Studio:out1/out2 are touched, never other applications; the previous targets are kept in $XDG_CACHE_HOME/bitwig-agent/audio-route.json (default ~/.cache) until restore deletes it. mode=silent is not_ready when Bitwig Studio has no output links and no earlier routing is saved. Result: links[{from, to}], silent. Needs pw-link, pactl and pw-record (else unsupported_platform); each subprocess has a 5 s timeout, and a pw-link that fails or times out after links may have changed is outcome unknown (job_failed or deadline). Restore when done, or Bitwig stays silent."
AUDIO_CAPTURE_DESCRIPTION = "Client-side on Linux/PipeWire or macOS 14.2+ with Core Audio. Records Bitwig's output into an absolute .wav (existing file refused unless overwrite=true). On macOS a private tap captures only the selected instance's audio engine. Requires one stereo output, Apple Command Line Tools and system audio recording permission. The WAV uses the tap's sample rate and stereo 32-bit PCM. Allow system audio recording for Bitwig Agent Audio.app when prompted. Recorder setup can wait up to 120 seconds. On macOS allZero reports exact silence across both channels. On both platforms silent uses the measured left-channel peak below 0.01. On Linux only links created for the capture are removed. Other applications' audio is excluded on both platforms. Needs audio.route silent (else not_isolated) unless allowAudible=true, which only waives that requirement. fromStart (default true): with the recorder running, stops the transport, seeks to 0 and plays, then stops after seconds; false leaves the transport alone. Isolation: playing launcher clips (scenes 0-15) are read first and the result carries otherTracksPlaying, the names of the other tracks with a playing launcher clip, plus a warning when it is not empty, since those clips may be in the recording; if that read fails, otherTracksPlaying is absent and a warning says so. With soloTrack, other playing tracks are refused with their names in the not_isolated details, or stopped by stopOthers, so a successful capture returns []. soloTrack=<track ref> really solos that track: the solo states of all tracks are read (tracks.list + tracks.get), solo is set on the target and cleared on other soloed tracks (tracks.set), and every changed state is restored afterwards, also on failure; the result carries soloed, unsoloed, previousSolo and restored (restoreFailed if a restore write failed). It refuses (not_isolated, nothing recorded) while other tracks have playing launcher clips; stopOthers=true (with soloTrack) first stops those clips (stoppedTracks lists them). On Linux the recording is a dedicated pw-record node (48 kHz stereo s32, no autoconnect) linked from Bitwig Studio:out1/out2 (not_ready when those ports are missing); a track with a muted or elsewhere-routed clip is still listed in otherTracksPlaying, and arranger clips are not listed. soloTrack: not_ready when a track's solo state cannot be read, target_not_found for an unknown track; the host has no exclusive-solo write, so other solos are cleared one by one. Returns outcome (applied; unknown with a reason when a transport stop or solo restore could not be confirmed), path, durationSeconds, peak, peakDb, rms, rmsDb, clipping (peak >= 0.999), silent, source {ports, node}, and transportStopped: true when fromStart played the project for the recording and a stop was then attempted (outcome unknown when the stop is not confirmed; the levels are then the project playing from beat 0). Grid writes need a stopped transport; this leaves it stopped."
AUDIO_ANALYZE_DESCRIPTION = "Offline analysis of one absolute audio file (.wav, .flac, .ogg, .opus, .aiff, .aif or .mp3; the mid signal (L+R)/2 unless channel=left|right|side; 8/16/24/32-bit PCM, float, RF64, FLAC, Ogg/Opus, AIFF or MP3 via libsndfile; no Bitwig needed; needs the optional audio extra, pip install 'bitwig-agent[audio]', else unsupported_platform). mode=level: peak/rms/silenceRatio per window (windowBeats with bpm aligns windows to beats; reference=<other audio file> adds per-window deltaDb and a summary, for A/B such as ducking); onsets: onset times and intervals (method=flux default: spectral flux, handles overlapping long decays; method=envelope: old 5 ms envelope threshold); mono_pitch: per-onset MIDI pitch for monophonic material plus summary (pitch classes, intervals, stepwiseRatio, leaps, range) and 16th-grid positions when bpm is given; probe: signed 10 ms means, for reading a logic/CV signal routed straight to Audio Out as a scope. mode=loudness (all channels): ITU-R BS.1770-4 integrated LUFS (K-weighting, 400 ms blocks, -70 LUFS and -10 LU gates), momentary/short-term maxima, EBU 3342 loudness range, sample peak and a 4x-oversampled true-peak estimate (dBTP) with peak location (truePeakAtSeconds, plus truePeakAtBeat/truePeakAtBar when tempo is given) and truePeakOvers (top exceedance locations above -1.0 dBTP); `limits` in the result lists the approximations; at most 1800 s per call; bars=true with bpm adds per-bar integrated LUFS. bands: per windowSeconds (default 8) band energy relative to the window total in dB (sub <60, low 60-250, mid 250-2k, high 2-8k, air >8k Hz), spectral centroid and RMS, plus stereoCorrelation (L/R over the analyzed span); optional key 'F:aeolian' or 'D:minor' (major/minor/ionian/dorian/phrygian/lydian/mixolydian/aeolian/locrian/harmonic_minor) adds in-key chroma share per window and overall and top pitch classes (drums pollute chroma; empty when no pitched energy lies in 50-1500 Hz), optional spectrogramPath writes a log-frequency PNG. Windows sample up to 16 frames each. mode=stereo (needs two channels): over the span, L/R correlation, sideFraction (side power / (mid + side)), sideToMidDb and the BS.1770 mono-fold loss monoFoldLu (monoLufs, the integrated loudness of the mid signal on both channels, minus stereoLufs, that of L and R; negative = the fold loses level; both loudnesses are returned), and the same correlation and side figures per band (bands=[[loHz,hiHz],...], default 0-120, 120-500, 500-2000, 2000-6000, 6000-16000 Hz). mode=pump (needs bpm; offsetBeats places beat 0): per band, the 5 ms RMS envelope in a window of stepBeats (default 1) from every beat of that grid: medianDipDb below the pre-beat level (lowest within dipWindowMs, default 120, of the beat; with dipDbP25/dipDbP75), medianDipMs, medianRecoveryMs (from the dip until within recoveryDb, default 1, of the pre-beat level), recoveredFraction, and envelopeDb, the averaged beat envelope in dB re pre-beat level at envelopeTimesMs; the same bands as stereo. mode=dynamics (all channels, or the one channel named): crestFactorDb (sample peak over RMS), BS.1770 integratedLufs, shortTermMaxLufs and the true-peak estimate, plrLu (true peak minus integrated loudness), psrLu (true peak minus the highest short-term loudness), nearPeakRatio (share of samples within nearPeakDb, default 1, of the peak) and, with bpm, downbeatPunchMedianDb/P25/P75 (peak in the 30 ms after each downbeat of beatsPerBar, default 4, over the RMS 60-10 ms before it). mode=spectrum (all spans and sections; the analyzed channel): ltasDb (1/3-octave levels in dB re total power, 25-16000 Hz, at ltasCentersHz), tiltDbPerOctave (slope of the levels over log2 frequency), and for the high band hfBand (default 4-12 kHz) the 10 ms RMS envelope's hfP50Db, hfP99Db, hfP99MinusP50Db (how far the loudest moments stand above the typical level), hfSpikes (peaks at least spikeDb, default 8, above the local half-second median), hfSpikesPerMinute and spikes[{t, excessDb, beat, bar}] (the maxSpikes strongest, default 10; beat and bar with bpm); a high band with no signal (digital silence) reports those figures as null with a silenceNote. mode=key_fit (all spans and sections; the analyzed channel): key fit of polyphonic audio from the spectral peaks of a bass band (31-260 Hz) and a harmonic body band (260-2200 Hz), reporting detectedKey, detectedCorrelation (Krumhansl-Schmuckler Pearson r), tonalCrest, tonalShare (energy in spectral peaks), isTonal, bassEnergyShare, bodyEnergyShare, bassDominantPitchClass, harmonicsRemoved and topPitchClasses; with key (e.g. 'D:aeolian' or 'D:minor'), adds expectedKey, bassInKeyShare and bodyInKeyShare (null for a band under 1 % of the energy), inKeyShare and outOfKeyShare (the mean of the bands), keyCorrelation and keyClash (true when the out-of-key share of either band exceeds clashThreshold, default 0.28). Out-of-key harmonics of in-key notes (a saturated bass) are removed first, told from played notes by their exact frequency; a played note 2 or 4 cents from a 3rd or 9th harmonic counts as one while it is quiet. Noise (isTonal false), digital silence and audio without energy in 31-2200 Hz return null measurements, the last two with a silenceNote; spans under 1024 samples are invalid_params. mode=hits (needs hits=[{beat|seconds, key?, velocity?}], the note starts of one stem from project data; beats need bpm or tempoChanges=[[beat,bpm],...]): each hit's time is refined to the audio's onset within refineMs (default 20; offsetMs reports the move), windowed to the next sounding hit, the decay to -decayDb (default 30) or maxWindowMs (default 500), and measured: peakDb, rmsDb, 1/3-octave spectrum, bandShares (bands), centroidHz, flatness, attackMs, decayMs and preDb/residueDb before the onset. A hit is clean when no other hit cut its window and its residueDb is at most -cleanMarginDb (default 20); hits with the same onset are coincident (not clean, not attributed) and hits outside the file carry a reason; pads[] (one per key) hold the median features of clean hits (confidence high) or, with none, the spectrum of the hit minus the one before it (confidence low, levels withheld). A hit that does not rise presenceDb (default 6) is detected:false (a chance<1 note that did not play). hits[] holds maxHits rows (default 100, from hitOffset; 0 for none) while hitCount, detectedCount, cleanCount and pads always cover every hit; truncated counts the rows beyond the page and nextHitOffset, present then, is the next page's hitOffset. tempoChanges replaces bpm for beats, bars, downbeats, spectrum bar numbers and pump (pump needs a span inside one tempo); it is refused for mono_pitch and windowBeats. bands also takes bands=[[loHz,hiHz],...] to replace the five default band edges. skipSeconds drops warm-up. Any mode takes a span (startBeat/endBeat with bpm and offsetBeats, or startSeconds/endSeconds) or sections=[{name,startBeat,endBeat}] for one result per section plus whole-span overall. Details. File: a file with NaN or infinite samples is invalid_params; a WAV header left unfinalized by parec/pw-record (data size 0) is read to the end of the file; times are seconds from file start. Every result carries provenance {metric, inputs, method} and units for its main fields, and a value that cannot be measured is null with the reason in a note or reason field (never -inf, inf or NaN; digital silence in loudness and in the spectrum high band returns null figures with a silenceNote; level returns zero peak and rms with null dB values and no silenceNote). Spans: startSeconds/endSeconds are added next to the bounds as given (rounded to 1 ms); a span past either end of the file is clamped (startClamped/endClamped true, a start before the file such as a lead-in beat is clamped, not refused); a span outside the file or empty is invalid_params; a span replaces skipSeconds, and onsets/mono_pitch still see the audio before the span start. sections (1..128) return sections[{name, bounds, startSeconds, endSeconds, ...mode fields}] and overall with the whole-span summary, with fields identical in every section (limits, channelWeights, channelLayout, note, bandEdgesHz, params, thirdOctaveCentersHz) stated once at the top; sections refuse spectrogramPath. Result details. level: peak, rms, silenceRatio, windows[{t, peak, rms, rmsDb}]; windows start at the nearest sample to each exact multiple of the window length, so a long file stays on the beat grid; reference adds per window referenceRmsDb and deltaDb (null when either side is silent or the reference is shorter) and summary {meanDeltaDb, minDeltaDb, maxDeltaDb} (null when no window has a delta). onsets: silent:true below about -40 dBFS. mono_pitch: onsets plus the dominant spectral peak 10 ms later as fractional MIDI (4096-point FFT: monophonic, fundamental-dominant material only), summary {pitchClasses, range, tuneError; with two or more pitched onsets also intervals, stepwiseRatio, repeatRatio, leaps, leapRecoveryRatio} and, with bpm, grid {positions16, offsetSeconds, onBeatRatio}; no summary or grid when no onset has a pitch. probe: signed 10 ms means, at most 2000 (page with skipSeconds). bands: peaks (spectral peaks over the span) and peakResolutionHz (the FFT bin spacing, sample rate / 4096) next to windows[{t, rms, centroidHz, bandsDb}] with each of sub|low|mid|high|air (edges 60/250/2000/8000 Hz) or the custom bands named lo-hi and listed in bandEdgesHz, null when empty; key chroma folds FFT bins at 50-1500 Hz after a low-pass and decimation to about 4 kHz and is empty (inKeyShare null) when that power is 60 dB or more below the window total; spectrogramPath writes a 256-row, 30 Hz to 16 kHz, 80 dB-range PNG of at most 800 columns and returns spectrogram {path, width, height, ...}. loudness: integratedLufs (null when no block passes the gate), momentaryMaxLufs, shortTermMaxLufs (3 s; null under 3 s), loudnessRangeLu (EBU 3342, null under 3 s), samplePeakDbfs, truePeakDbtp, truePeakAtSeconds, truePeakAtBeat/truePeakAtBar (when bpm or tempoChanges is given), truePeakOvers (up to 10 strongest exceedances at least 50 ms apart when true peak exceeds -1.0 dBTP: [{t, truePeakDbtp, beat?, bar?}]), perChannelTruePeakDbtp, gating {blocks, absoluteGated, relativeGated, relativeThresholdLufs}, channelWeights, channelLayout (400 ms blocks at 75% overlap; six channels as 5.1 in WAV order with 1.41 for surrounds and LFE excluded; channel=left|right|mid|side reads one signal as mono); limits[] states the approximations (other sample rates use a bilinear transform of the 48 kHz prototype; mono reads about 3 LU below two speakers; true peak is a 4x polyphase estimate, not a certified meter, wideband content near Nyquist up to about 1 dB low); it measures the file, not Bitwig's meters. stereo: sideFraction is 0 for identical channels, 1 for opposite, 0.5 for independent equal noise; monoFoldLu is null when either loudness is; per-band filters are zero-phase Butterworth (order 4 per edge) started ten periods before the span; a band starting at 0 Hz is a low-pass, an upper edge above 99% of Nyquist is cut there (clamped:true), a band starting above it is listed in skippedBands; a span at the file start under 256 samples is refused; 1..16 bands. hits: 1..4000 hits, times refined by a 2 ms RMS envelope (1 ms hop) to the first sample at 10% of the peak within the frame of the largest rise; a hit sounds (detected) when the peak of its first 30 ms is at least presenceDb over the 15 ms before it and above -80 dBFS, an undetected hit is not measured and does not end another's window; windows end as next, decay, max or file (endedBy); per-hit row: t, detected, clean, plus key and velocity when given; a hit outside the file carries t, key when given, detected:false, clean:false and a reason; otherwise offsetMs, and for a detected hit windowMs, endedBy and preDb; a coincident hit (several notes at one onset) stops there with coincident; otherwise, when the window is at least 5 ms and has signal, residueDb, clean and the features peakDb, rmsDb, attackMs, decayMs (null unless endedBy is decay), centroidHz, flatness (0 tone, near 1 noise), bandShares (default bands as stereo), thirdOctaveDb at thirdOctaveCentersHz; pads[] (one per key, null key allowed) carry hit, detected and clean counts and features with method clean/confidence high, or difference (Welch PSD of the hit minus the pre-hit, spectral features only, confidence low, levelsWithheld true), or method null; a section measures the hits that start in it on the whole file, so a window may run past the section end. pump: the bands are zero-phase order-4 band-passes started at least 30 ms before the span; windows begin on every beat that is a multiple of stepBeats (anchored at beat 0, not the span start) and need a whole window and a pre-beat span inside the audio; a beat whose pre-beat level is under -80 dBFS is not measured; recovery is absent for a beat that does not recover inside the window; when the median dip is shallower than recoveryDb, medianDipMs and medianRecoveryMs are null with a reason; beats is 0 when none was measurable; the result echoes stepBeats, recoveryDb, windowMs, dipWindowMs, referenceLevel and envelopeTimesMs (every 10 ms, or wider so at most 200 points cover the window). dynamics: crestFactorDb is 3.01 dB for a sine, peakDbfs and rmsDbfs are returned, nearPeakRatio echoes nearPeakDb; downbeats are counted only with 60 ms of audio before and 30 ms inside the span (a downbeat after silence is not counted) and reported as downbeats and beatsPerBar; the BS.1770 figures need a span of 0.4 s to 1800 s (shortTermMaxLufs and psrLu 3 s), else they are null with loudnessNote; channel names one signal measured as mono, analyzedChannel is all without it. spectrum: ltasDb is Welch's periodogram (Hann window of at most 8192 samples) in ISO 1/3-octave bands from 25 Hz to under Nyquist relative to their total power, null for silence; tiltDbPerOctave is the slope over log2 centre frequency (white noise +3.0, pink 0; null under three bands); hfBand is clamped under Nyquist, echoed as hfBandHz, with hfNote when the span or sample rate is too small; spikes are envelope peaks at least spikeDb above the median of the half second around them and at least 50 ms apart; a span under 1024 samples is invalid_params. stereo needs two channels (else invalid_params), refuses channel and reports analyzedChannel all. No threshold depends on genre: the defaults are measurement limits; those with a parameter are overridable, fixed internals (the -80 dBFS silence floor, the 15 ms and 30 ms hit windows, the 50 ms spike gap) are not."
AUDIO_COMPARE_DESCRIPTION = (
    "Read-only and offline (no Bitwig; the optional audio extra): measure a, and b, with audio.analyze (modes, default loudness; the same span, "
    "sections and channel) and compare. Against ranges (reference .json of version 1, and/or inline targets {mode.field: {min, max}}; "
    "level picks the reference level; spectrum and hits take bpm or tempoChanges and hits as audio.analyze does, beatsPerBar (default 4) sets the meter for dynamics' downbeat punch and spectrum's spike bars, and the tempo is never estimated): every range of a measured mode is checked, per section; a field outside min..max is a finding in "
    "song.diff's shape (id, node, section, kind different, value, range{lo,hi,median,source}, verdict low|high, deviation{units,amount,rangeWidths}, "
    "refs{file}, suggestion null), and a field that could not be measured (null, not finite, absent) is a finding of kind unknown, so pass is never "
    "true past one. Findings are ranked by range widths outside, at most limit; summary counts in/low/high/unknown, unranged lists measured fields "
    "without a range, unmeasuredRanges lists reference ranges of modes not measured. List fields are compared by name: stereo and pump bands as "
    "mode.bands[0-120].field, spectrum bands by centre as spectrum.ltasDb[1000], hit pads by key as hits.pads[36].features.peakDb. Against a previous run (a baseline, b the change): deltas{section,field,before,after,noise,verdict} with verdict "
    "closed, improved, worsened or moved, and quiet counting the unchanged (no move past the field's resolution), within_noise (moved no more than the "
    "noise) and unknown_noise (no repeat) fields; noise = the larger of twice |a - repeat| and the field's resolution, and needs repeat, a second "
    "render of a. When no repeat noise model is supplied, noiseModel is null and rawDeltas surfaces measured non-zero before->after deltas (sorted by magnitude, omitting 1/3-octave series bins) with unverified significance. pass is true when no field is outside its range or unknown and no delta worsened. Ranges are data: genre profiles are files, never "
    "defaults. Write a reference file with audio.exportReference. Needs at least one of b, reference or targets; a target must name a measured mode. Reference ranges are {min, max, median, n, p10?, p90?} under levels (mix, group:drums, cat:kick, ...); inline targets replace the reference's ranges of the same fields. Every field not in range is a finding; rangeWidths is the distance outside over max - min (null for a zero-width range, which ranks by its absolute deviation) and findings are ranked by it, unknown last. Only fields a metric declares in its resolution are compared: call and file fields (sampleRate, durationSeconds, span, band edges, stepBeats, beatsPerBar), grid or gate counts (downbeats, loudness.gating.*), time-keyed lists (windows, bars, curves), per-hit rows and spikes are not; bands mode is not offered. A delta verdict is unchanged (no move past the resolution), unknown_noise (no repeat), within_noise, then closed (back inside the range), improved or worsened (nearer or farther) or moved (no range, or inside it); a finding outside the range also carries delta. beatsPerBar (1..32) goes only to the modes that read it. pump, beats in a span or section, hits in beats and a range of a grid-dependent field (dynamics.downbeatPunch*) are invalid_params without bpm or tempoChanges (not both)."
)

AUDIO_EXPORT_REFERENCE_DESCRIPTION = (
    "Offline (no Bitwig; the optional audio extra): measure each of paths with audio.analyze (modes, default loudness; whole span or one "
    "start*/end* span, never sections) and write a version 1 reference .json: per mode.field one range {min, max, median, n, p10?, p90?} over "
    "the files that measured it, under level (default mix), source kind runs. outPath must not exist unless overwrite. Returns {outcome: applied, verification: "
    "file_readback, path, level, files, fields} (the file is read back as audio.compare reads it); median and inclusive p10/p90 come from the "
    "files that measured the field. Use the file as audio.compare reference."
)

AUDIO_EXCERPT_DESCRIPTION = (
    "Offline (no Bitwig; the optional audio extra): cut one span of an absolute .wav/.flac into a listenable 32-bit float WAV at outPath "
    "(an absolute .wav, or an existing directory that gets a derived name; an existing file is refused unless overwrite). The span is "
    "startSeconds/endSeconds or startBar/endBar (bar 1 at beat 0, endBar is where the span ends, so bars 5-8 are 5..9; bars need bpm or "
    "tempoChanges, beatsPerBar default 4, offsetBeats), clamped to the file (startClamped/endClamped). channel stereo (default), left, "
    "right, mid or side writes 2 or 1 channels; fadeMs adds a linear fade at both edges. The written file is read back before returning: "
    "the RIFF size, the data chunk size and the frame count must match what was cut, else the file is deleted and the call fails "
    "(job_failed) rather than returning a broken file. Returns outcome applied, verification file_readback, path, startSeconds/endSeconds "
    "(exact frames), startFrame/endFrame in the source, startBar/endBar (with tempo), channelMode, channels, sampleRate, frames, durationSeconds. "
    "monitor (preset and/or highpassHz, lowpassHz, order, mono, gainDb) simulates a small speaker: mono fold, then the Butterworth filters, then gainDb; the result's monitor holds the effective numbers, simulated true, the output layout and silent (every written float32 sample is exactly 0); peakDbfs and warnings report a peak above full scale (the gain is never changed). Cutoffs are each filter stage's -3 dB points; the slope is nominal and asymptotic; mono with channel=stereo writes 2 identical channels (use channel=mid for one)."
)
AUDIO_AB_DESCRIPTION = (
    "Offline (no Bitwig; the optional audio extra): one WAV that switches between two renders of the same music on bar boundaries, "
    "level-matched, for a listening A/B. The shared span (startSeconds/endSeconds or startBar/endBar, as audio.excerpt) is cut into "
    "segments of segmentBars (default 4, needs bpm or tempoChanges) or segmentSeconds; segment 1 plays a, segment 2 plays b, and so on, "
    "all at the same musical time (mode replay plays each segment from a, then from b), with every edge computed from the exact span start and rounded to a frame once. "
    "Switches are linear (default) or equal_power crossfades of fadeMs (default 20) centered on the boundary; aOffsetSeconds/bOffsetSeconds align renders with different lead-ins. "
    "Segments are counted from the span start. Loudness is the integrated BS.1770 loudness audio.analyze measures: gain fixed (default) = one gain for all of b "
    "(a's loudness minus b's over the whole span), segment = each b segment matched to a's segment. a and b need the same sample rate and "
    "channel count and must cover the span (else invalid_params); silence in the whole span, or in a segment with gain segment, or a segment under 0.4 s with gain segment, cannot be matched (invalid_params naming it; fixed gain reports lufs null for such a segment); result warnings lists a peak above full scale. "
    "blind=true randomizes whether a or b is X, labels the segments X and Y, and keeps the mapping out of the result: it is only in the "
    "manifest file (outPath with .json). The manifest is written next to the WAV and is also the result's content when not blind: "
    "segments[{index, label, file, outStartFrame, outEndFrame, sourceStartFrame, sourceEndFrame, outStartSeconds, outEndSeconds, sourceStartSeconds, sourceEndSeconds, gainDb (applied), lufs (the segment's source, before the gain)}], loudness "
    "{aLufs, bLufs}, gain mode, fadeMs, mode, crossfade, peakDbfs of the output and warnings. The WAV is 32-bit float (no clipping from the gain) and verified by "
    "reading it back as audio.excerpt does. Existing files are refused unless overwrite. "
    "monitor (as audio.excerpt) is applied to both a and b before the loudness is measured and matched, so the match is on what is heard; gainDb then scales the whole output; "
    "the manifest and result carry monitor with the effective numbers and simulated true."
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
        annotations=SET,  # spectrogramPath can replace a local PNG.
        examples=(
            {"path": "/tmp/bitwig-capture.wav", "mode": "level"},
            {"path": "/tmp/ducked.wav", "mode": "level", "bpm": 128, "windowBeats": 1, "reference": "/tmp/dry.wav"},
        ),
        host=False,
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
    ),
    "audio.exportReference": ToolSpec(
        AudioExportReferenceArgs,
        AUDIO_EXPORT_REFERENCE_DESCRIPTION,
        False,
        examples=({"paths": ["/tmp/ref1.wav", "/tmp/ref2.wav"], "outPath": "/tmp/ref.json", "modes": ["loudness"]},),
        host=False,
        annotations=EDIT,
    ),
    "audio.excerpt": ToolSpec(
        AudioExcerptArgs,
        AUDIO_EXCERPT_DESCRIPTION,
        False,
        examples=(
            {
                "path": "/tmp/mix.wav",
                "bpm": 128,
                "startBar": 9,
                "endBar": 13,
                "channel": "side",
                "outPath": "/tmp/listen",
            },
        ),
        host=False,
        annotations=EDIT,
    ),
    "audio.ab": ToolSpec(
        AudioAbArgs,
        AUDIO_AB_DESCRIPTION,
        False,
        examples=(
            {"a": "/tmp/v1.wav", "b": "/tmp/v2.wav", "bpm": 128, "startBar": 9, "endBar": 25, "outPath": "/tmp/ab.wav"},
        ),
        host=False,
        annotations=EDIT,
    ),
}

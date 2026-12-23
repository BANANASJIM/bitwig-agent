from __future__ import annotations

from typing import Annotated, Literal, Self

from pydantic import Field, field_validator, model_validator

from bitwig_agent.protocol.annotations import STEER
from bitwig_agent.protocol.audio import Range, json_path
from bitwig_agent.protocol.base import (
    SNAPSHOT_FILE_DESCRIPTION,
    LocalPath,
    Nonempty,
    StrictModel,
    ToolSpec,
    long_timeout,
    omitted,
    validate_local_path,
)
from bitwig_agent.protocol.limits import RENDER_TIMEOUT_MS
from bitwig_agent.protocol.refs import TrackRef
from bitwig_agent.protocol.sections import SECTIONS_FIELD, Beat, SpanArgs

PROJECT_METRICS = (
    "density",
    "phrases",
    "peak",
    "harmony",
    "melody",
    "velocity",
    "mixer",
    "devices",
    "roles",
    "automation",
)
"""The metrics project.analyze runs (bitwig_agent.project_analysis.metrics registers each as project.<name>)."""
MAX_NAMED_TRACKS = 64
TREE_MODES = ("loudness", "stereo", "pump", "dynamics", "level", "spectrum")
"""The audio.analyze modes the tree measures per stem (hits needs a pad's notes: the Drum Machine paths)."""
TREE_ROLES = ("drums", "bass", "harmony", "lead", "vocals", "fx")
DRUM_CATEGORIES = ("kick", "snare_clap", "hats", "cymbals", "toms", "perc")
MAX_OVERRIDES = 256
PAGING_FIELDS = frozenset({"run", "limit", "offset", "nodeLimit", "nodeOffset", "cacheDir", "timeoutMs"})

TrackName = Annotated[str, Field(min_length=1, max_length=256)]


class ProjectAnalyzeArgs(SpanArgs):
    sections: SECTIONS_FIELD = omitted(
        description="Sections [{name, startBeat|startSeconds, endBeat|endSeconds}] in place of the cue markers; every "
        "metric reports each in its sections[] (name, startBeat, endBeat, startClamped/endClamped where the song "
        "clamped it)."
    )
    timeoutMs: int = long_timeout()
    midiPath: Nonempty = omitted(
        description="Analyze this absolute .mid/.midi file offline instead of the open project (no Bitwig needed); "
        "its marker events are the cue markers. Mutually exclusive with file."
    )
    file: LocalPath = omitted(description=f"{SNAPSHOT_FILE_DESCRIPTION} Mutually exclusive with midiPath.")
    metrics: Annotated[list[Literal[PROJECT_METRICS]], Field(min_length=1)] = omitted(  # type: ignore[valid-type]
        description="Metrics to run; default all (harmony is skipped without the analysis extra)."
    )
    tracks: Annotated[list[TrackName], Field(min_length=1, max_length=MAX_NAMED_TRACKS)] = omitted(
        description="Only these tracks, by exact name; default every track with notes or clips."
    )
    originBeat: Beat = omitted(
        description="The project beat where song bar 1 starts (default 0; 4 for a one-bar 4/4 lead-in, which is "
        "then bar 0). Every bar number follows it; beats and offsetBeats do not move."
    )
    melodyTracks: Annotated[list[TrackName], Field(min_length=1, max_length=MAX_NAMED_TRACKS)] = omitted(
        description="melody: only these tracks; default every pitched track."
    )

    @field_validator("midiPath")
    @classmethod
    def validate_midi_path(cls, value: str) -> str:
        validate_local_path(value)
        if not value.lower().endswith((".mid", ".midi")):
            raise ValueError("midiPath must end in .mid or .midi")
        return value

    @model_validator(mode="after")
    def validate_sources(self) -> Self:
        if self.file is not None and self.midiPath is not None:
            raise ValueError("file and midiPath are mutually exclusive")
        return self


class TreeOverride(StrictModel):
    track: TrackRef = Field(description="The track or group (a ref from tracks.list) the override is for.")
    role: Literal[TREE_ROLES] = omitted(description="The track's role, in place of its group's or its name's.")  # type: ignore[valid-type]
    category: Literal[DRUM_CATEGORIES] = omitted(description="A drum track's category, in place of its name's.")  # type: ignore[valid-type]

    @model_validator(mode="after")
    def validate_something(self) -> Self:
        if self.role is None and self.category is None:
            raise ValueError("an override gives a role, a category or both")
        return self


RUN_ID = r"^\d{8}T\d{12}Z-[0-9a-f]{8}$"


class TreeSection(StrictModel):
    name: Annotated[str, Field(min_length=1, max_length=64)]
    start: Beat = Field(description="Section start in beats.")
    end: Beat = Field(description="Section end in beats.")

    @model_validator(mode="after")
    def validate_order(self) -> Self:
        if self.end <= self.start:
            raise ValueError(f"section {self.name!r}: end must be after start")
        return self


class ProjectAnalyzeTreeArgs(StrictModel):
    timeoutMs: int = long_timeout(RENDER_TIMEOUT_MS, RENDER_TIMEOUT_MS)
    start: Beat = omitted(description="Span start in beats (default: the start of the song).")
    end: Beat = omitted(description="Span end in beats (default: the end of the last clip, rounded up to a bar).")
    tailBeats: Annotated[float, Field(ge=0, le=256)] = omitted(
        description="Beats rendered after end so effect tails are in the file; only start..end is analysed (default one bar)."
    )
    prerollBeats: Annotated[float, Field(ge=0, le=256)] = omitted(
        description="Beats rendered before start (clamped to beat 0) so notes, envelopes and effects ring into the span; only start..end is analysed (default 0)."
    )
    modes: Annotated[list[Literal[TREE_MODES]], Field(min_length=1, max_length=len(TREE_MODES))] = omitted(  # type: ignore[valid-type]
        description="audio.analyze modes measured per stem (default loudness and spectrum); fields are named mode.field."
    )
    reference: Nonempty = omitted(
        description="Absolute .json reference (audio.exportReference): each node is compared with the ranges of its level."
    )
    targets: Annotated[dict[str, Range], Field(min_length=1, max_length=256)] = omitted(
        description="Inline {mode.field: {min, max}} ranges for the mix level; they replace the reference's ranges of those fields."
    )
    tracks: Annotated[list[TrackRef], Field(min_length=1, max_length=MAX_NAMED_TRACKS)] = omitted(
        description="Only these tracks get a stem of their own (default every track that plays in the span); the mix and the groups always do."
    )
    overrides: Annotated[list[TreeOverride], Field(min_length=1, max_length=MAX_OVERRIDES)] = omitted(
        description="Roles and drum categories you know, in place of the group, name and note evidence."
    )
    includeReturns: bool = omitted(
        description="Include Effect/Return tracks in the planned tree (role fx, default false)."
    )
    sections: Literal["markers"] | Annotated[list[TreeSection], Field(min_length=1, max_length=128)] = omitted(
        description='Measure multiple sections from the single render pass: "markers" uses project cue markers inside start..end, or pass [{name, start, end}] beat spans within start..end.'
    )
    tap: Literal["post_fader", "pre_fader"] = omitted(description="Export tap (default post_fader).")
    calibrate: bool = omitted(
        description="Render a warm-up (the first render after project.open differs from every later one; discarded), the stems three times: each node reports noise {exact, nullDb, residualDb}, how far its worst pair of renders differs, and every measured field gets a noise threshold, max(2 * max|Ai-Aj|, resolution) over the pairs, that a later call's since judges its changes by. Four jobs instead of one."
    )
    since: Annotated[str, Field(pattern=RUN_ID)] = omitted(
        description="A runId of an earlier run to compare with: start, end, modes and tap default to that run's (another value is refused), and each node's fields are judged against its envelopes: unchanged, within_noise, improved, worsened, moved or closed. The noise is this call's own calibrate, else that run's, else unknown_noise."
    )
    limit: Annotated[int, Field(ge=1, le=200)] = omitted(
        description="Findings (and changes) returned, ranked (default 10)."
    )
    offset: Annotated[int, Field(ge=0, le=100000)] = omitted(description="Findings to skip (paging; default 0).")
    nodeLimit: Annotated[int, Field(ge=1, le=500)] = omitted(description="Tree nodes returned (default 20).")
    nodeOffset: Annotated[int, Field(ge=0, le=100000)] = omitted(description="Tree nodes to skip (default 0).")
    cacheDir: Nonempty = omitted(
        description="Absolute folder for renders and measurements (default $XDG_CACHE_HOME/bitwig-agent/analyze-tree)."
    )
    run: Annotated[str, Field(pattern=RUN_ID)] = omitted(
        description="A runId from an earlier call: return its stored findings and tree nodes at limit/offset and nodeLimit/nodeOffset, without rendering again (a finished run is not read from Bitwig; one whose render was running is followed, and a second call on it meanwhile is busy; only those, cacheDir and timeoutMs may accompany it)."
    )

    @field_validator("reference")
    @classmethod
    def validate_reference(cls, value: str) -> str:
        return json_path(value)

    @field_validator("cacheDir")
    @classmethod
    def validate_cache_dir(cls, value: str) -> str:
        validate_local_path(value)
        return value

    @model_validator(mode="after")
    def validate_tree(self) -> Self:
        if self.run is not None and (extra := self.model_fields_set - PAGING_FIELDS):
            raise ValueError(f"run pages a stored run; {sorted(extra)} start a new analysis")
        if self.start is not None and self.end is not None and self.end <= self.start:
            raise ValueError("end must be after start")
        if isinstance(self.sections, list):
            if len({section.name for section in self.sections}) != len(self.sections):
                raise ValueError("section names must be unique")
            if self.start is not None and any(section.start < self.start for section in self.sections):
                raise ValueError("section start must not be before start")
            if self.end is not None and any(section.end > self.end for section in self.sections):
                raise ValueError("section end must not be after end")
        modes = self.modes or ["loudness", "spectrum"]
        targets = self.targets or {}
        inherits = self.since is not None and self.modes is None
        if not inherits and (unmeasured := [name for name in targets if name.split(".")[0] not in modes]):
            raise ValueError(f"targets {unmeasured} are not fields of the measured modes {modes}")
        if any(bounds["min"] > bounds["max"] for bounds in targets.values()):
            raise ValueError("a target needs min <= max")
        return self


PROJECT_ANALYZE_TREE_DESCRIPTION = (
    "Hierarchical audio analysis of the open project in one pass (client-side; needs the optional audio extra and the "
    "transport stopped): reads the tracks, clips, notes and devices (nothing in the project is written or selected; the only files it writes are the renders and the run folder under cacheDir), "
    "classifies each track and group, then renders the mix, every group and every track that plays in the span in ONE "
    "export.audio job (FLAC 24-bit, post_fader; tailBeats extra render after end, analysed only up to end), measures each "
    "stem with audio.analyze (modes) and compares it with the range of its reference level: mix, group:<role>, "
    "cat:<category> (a drum track named kick, snare, clap, hat, cymbal, tom, perc...) or track:<role>. "
    "Roles come from groups first (a group named Drums, Bass, Harmony/Keys, Lead, Vocals or FX, or overrides, gives its "
    "tracks that role at high confidence); a track outside a role group uses routing into one, a Drum Machine, a name "
    "token, then its register and polyphony, at most medium confidence. Result: runId, fingerprint, viewHash (song.view's, of the project as read), span, summary, cost "
    "{jobs, renderedSeconds, renderWallSeconds, wallSeconds, reads, cacheHits, writes}, findings ranked by range widths outside (limit/offset; "
    "truncated {shown,total,nextOffset?} when cut) in song.diff's shape with method stem, confidence and attribution "
    "{parent}, unknown (unreadable reads), skipped (muted tracks, tracks playing nothing in the span) and tree "
    "{path, total, nodes (paged by nodeLimit/nodeOffset)}: each node carries its values ({mode.field: number}, per-band and per-frequency entries included), so tracks and groups compare from this one call without audio.analyze per stem; "
    "tree.json in the run folder holds every node with its refs, role, level, file, the values and the unchanged audio.analyze envelopes (metrics). --format=jsonl|csv|tsv [--fields=label,role.role,values.loudness.integratedLufs] prints one row per tree node. Pass run=<runId> to page the stored findings and nodes without rendering again. calibrate renders a discarded warm-up and the stems three times and adds "
    "noise per node. timeoutMs (default and ceiling "
    + str(RENDER_TIMEOUT_MS)
    + ") is the wall budget of the whole call, renders included: a render that outlives its wait is followed with "
    "jobs.get inside that budget. A render still running when the budget is spent, or acknowledged, ends the call as a "
    "running handle {job, runId, next} (no outcome, CLI exit code 4), nothing measured yet; the run is kept in its "
    "folder and its next is project.analyzeTree run=<runId> [cacheDir=...], which follows that job (never rendering "
    "it again), measures its stems and returns the result, or the handle again while the job still runs; the "
    "project must be unchanged since the render was dispatched (else target_changed, nothing measured). With calibrate "
    "each of its renders is followed the same way and run= goes on with the ones left. A render that ends unknown is an "
    "unknown result: follow its job with jobs.get; it is never retried, and run= on a render dispatched without its job "
    "seen is unknown too. "
    "Measurements of a file already measured come from the cache (cost.cacheHits); renders are not reused (the "
    "fingerprint cannot see device parameters). since=<runId> adds compare {since, viewHash {before, after, equal}, noise "
    "(calibrate|since|none), nodes {compared, onlyBefore, onlyAfter}, summary (fields per verdict), changes (fields past "
    "their noise, ranked by how many times over it; limit/offset; truncated), and when noise is none, noiseModel null with "
    "rawChanges (measured non-zero before->after deltas sorted by magnitude, omitting 1/3-octave series bins, paged by "
    "limit/offset with rawChangesTruncated)}; call calibrate on the first run (or on both) "
    "so the changes have a noise, and render once after project.open before the first run. To compare two runs call again with since=<runId> and read compare.changes; do not diff nodes by hand. "
    "Details. Writes render files (and tree.json) under cacheDir, default $XDG_CACHE_HOME/bitwig-agent/analyze-tree/<project>/<runId>/; "
    "the oldest runs are removed past 4 GiB; metrics/ keeps the envelopes by file sha256, modes, analysis arguments and an analyzer digest, so a changed metric is never served stale. "
    "Roles: a group's role is its override, else a role token in its name; a track's own override wins, else a track inside such a group takes the group's role at high confidence (nearest classified group wins); other tracks, at medium confidence at most: routed into a role group's input (the track is then a child of that group, and the group plays when it does), a Drum Machine, a name token, then register and polyphony (bass: median pitch below 48 and monophonic; harmony: polyphony from 2.5; lead: monophonic from pitch 60; else low). "
    "A drum track's category (kick, snare_clap, hats, cymbals, toms, perc, or unclassified when nothing matches) comes from the override, then its track and device names; effect tracks are excluded by default and included with role fx and kind return when includeReturns is true; the master has no role. "
    "Sections: when sections is 'markers' (cue markers inside start..end) or [{name, start, end}] within start..end, the stems render only once over renderStart..end+tailBeats and each requested section is sliced and measured in memory from those stems, adding per-node sections and top-level sections and sectionContrast (adjacent section-vs-section deltas over core mix/perceptual metrics, omitting raw 1/3-octave series bins). "
    "Render: master first, then every playing group and track in track order, FLAC 24-bit over max(0, start - prerollBeats)..end+tailBeats (defaults: the song's start and end, prerollBeats 0, tailBeats one bar), tap pre_fader|post_fader; muted tracks and tracks playing nothing in the span are listed under skipped; tracks limits the track stems (the mix and groups always render); only start..end is measured; when prerollBeats is 0 and a planned track has a note or clip starting strictly before start and overlapping start..end, warnings names those tracks and suggests prerollBeats; an unknown export result is returned whole with its job and never retried. "
    "Measure: each file through audio.analyze (modes, default loudness and spectrum; project tempo, offsetBeats = renderStart, startBeat = start when prerolled, endBeat = end); a node whose level the reference lacks is measured only. "
    "Result: outcome applied with verification file_readback; fingerprint is the SHA-256 of the project reads and settings; summary {nodes, compared, fields {in, low, high, unknown} (range verdicts only), skipped}; tree.json node: id (mix, group:<name>, track:<name>; a repeated name gets #2), kind, label, refs, parent, children, role {role, confidence, source, group}, category, level, file, findings, metrics, values. "
    "run=<runId> returns the stored findings (result.json in its folder holds the full ranking) and nodes with stored:true without reading Bitwig, rendering or re-ranking, so pages never overlap (a run whose render was still running is followed instead, as above); any other argument except limit/offset/nodeLimit/nodeOffset/cacheDir/timeoutMs is refused, a pruned run is invalid_params, and truncated.nextOffset is the offset to pass. "
    "calibrate: four jobs instead of one (a warm-up render, then the stems three times: A1, A2, A3); each node's noise {exact, nullDb, residualDb} is its worst pair (exact: all three identical; about +3 dB: uncorrelated); each measured field gets a threshold max(2 * max|Ai - Aj|, resolution) over the pairs, kept in tree.json; a change just past it is weaker evidence than one many times over (overNoise); a calibrate run may need the whole timeoutMs budget, and an MCP client's own request timeout may be shorter. "
    "since: start, end, tailBeats, prerollBeats, modes and tap default to that run's (another value is invalid_params); targets are checked against the inherited modes; nodes are matched by track identity (the stored track id), never by display id, and unmatched ones are listed in onlyBefore/onlyAfter; the earlier side is not rendered again (its stored envelopes are the baseline), so a comparison costs one job (four with calibrate); verdicts per field are unchanged, within_noise, unknown_noise, then closed, improved, worsened or moved; the noise is this call's calibrate, else the earlier run's, else none; changes[{id, node, field, units, before, after, change, noise, overNoise, noiseExact, verdict}] rank a zero-noise change first when the node's renders were identical, each matched node's tree row gets compare {quiet, changed, rawChanges?}, and findings outside their range carry delta; viewHash equal means the default-level song.view (no exact notes, no mix details) is unchanged; a move can then still come from edited notes, mix settings, device parameters, sound content or noise."
    "audio.compare fits files outside a run, or reference ranges, when there is no earlier run to compare with."
)

PROJECT_ANALYZE_DESCRIPTION = (
    "Objective metrics from project data, not audio: the arrangement's notes and clips (tracks.list, arranger.list, "
    "notes.get of each arranger instrument clip, devices.list, tracks.get for mixer, tracks.routing.get, modulators.list and devices.sidechain.get for devices, automation.lanes.list and automation.points.get for automation, the transport tempo and "
    "time-signature lanes; nothing is written or selected), a saved project.read JSON snapshot with file (offline, mutually exclusive with midiPath), or an absolute MIDI file with midiPath (offline). "
    "Launcher clips and muted tracks are left out. The transport's tempo lane gives the tempo and its first time "
    "signature the one meter; tempo ramps (held at their start), meter changes and unreadable lanes are listed under "
    "song.source.unknown. "
    "Sections are the cue markers (material before the first is '(start)'; none: one '(song)' section), or "
    "sections=[{name, startBeat, endBeat}]; startBeat/endBeat crop the song; originBeat is where song bar 1 "
    "starts; offsetBeats is the beat at second 0 for every seconds value. metrics (default all): density (active tracks and onsets per beat per bar and section, "
    "layers added/removed at each section boundary), phrases (section length in bars, largest power-of-two "
    "multiple), peak (first bar/section of maximum density: a time-to-peak proxy), harmony (music21 key per song and "
    "section, chord, Roman numeral and bass degree per bar; drum tracks left out; needs the optional analysis "
    "extra), melody (range, step/leap, contour, climax of each pitched track's top line; melodyTracks narrows), "
    "velocity (mean, stdev, extremes, randomized share per track and section), mixer (every track's fader, pan, "
    "mute, solo and sends with refs from tracks.get, dB as displayed, pathDb through enclosing groups, enabled "
    "sends per effect track, pan placement of the tracks sounding in each section; project only; one tracks.get "
    "per track), devices (per track its output, root devices, modulator mappings and sidechain sources with refs, "
    "group children, tracks per output; project only; per track tracks.routing.get and devices.list, per root "
    "device modulators.list and devices.sidechain.get), roles (register and polyphony per track and section; no "
    "labels), automation (every arranger lane with its parameter ref from automation.lanes.list; per section and "
    "lane its range, travel, direction and ramp into the section's end; project only; one automation.lanes.list per "
    "track and one automation.points.get per mapped lane). Each metric names its method under provenance. "
    "Values are measurements without targets or genre defaults; compare them against a reference or your intent. "
    "Details. Tempo: lane points hold to the next, a step is two points at one beat, a lane starting after beat 0 holds the current tempo before it (bpm is then null and song.tempoChanges lists [beat, bpm]); with no lane points the current tempo; a lane that cannot be read, is cut, has a bpm its display does not confirm or an interpolation other than linear or hold keeps the current tempo and is listed under song.source.unknown with complete false; later time-signature changes are listed as meter_changes_not_followed (meterChangesIgnored for a MIDI file, whose tempo changes are listed in tempoChanges, consecutive events with the same tempo merged; a constant tempo is reported as bpm). A bound in seconds without a project tempo is invalid_params, as is an unknown metric name. Sections and spans: a top-level span crops the song first and the cue markers inside it are the sections; a span or section that resolves to no beats or lies outside the song is invalid_params, one past either end is clamped (startClamped/endClamped on song.span, the section and every metric's sections[]); tracks keeps only the named tracks of the song metrics (mixer, devices and automation still list every track). Reads: a clip's content is placed from its play start and wraps at its loop end, a note is cut where its pass ends (a cut list makes song.source.complete false, partialClips), muted notes are left out, a Drum Machine marks the track's notes as drum hits; launcher clips are not on the timeline. Muted tracks are left out of the song metrics (song.source.excluded); mixer, devices and automation still list them. midiPath: one track per file track with notes, marker meta events as cue markers, a track as drums when all its notes are on channel 10, the tempo events; mixer, devices and automation return null with a reason. "
    "Bars follow one time signature from bar 1 at originBeat (4 for a one-bar 4/4 lead-in, which is then bar 0). Results carry song {source, bpm, beatsPerBar, span, sections, tracks with kind, note and clip counts, drums} and metrics by name; a named metric that needs a missing extra is unsupported_platform, an unnamed one is listed under skipped. "
    "density: active tracks (a note of an instrument track, or a clip of an audio track, overlaps the span) and onsets per beat per bar; per section layers and the ones added/removed against the previous section; a section or span with no bar starting in it has null activeTracksMean and activeTracksMax and a reason (onsetsPerBeat is still measured). phrases: start bar, length in bars, startsOnBarLine and multipleOf (largest power of two up to 32 dividing a whole number of bars, null when fractional). peak: first whole bar of maximum active tracks, first bar of maximum onsets per beat, first section of highest mean active tracks, firstSoundBeat (earliest note or clip start). "
    "harmony: Krumhansl-Schmuckler key with the next two candidates (name such as Eb major, spec such as Eb:ionian, which audio.analyze key takes; flat spellings) per span and section; per bar chord tones (at most five, sounding at least half as long as the top one), bass (lowest pitch sounding at least a quarter of the bar; the lowest pitch of the bar when none does), chord name, roman and degree, and bassDegree; per section the degree progression and bassProgression with equal neighbours merged. melody: the skyline (highest pitch per onset) per pitched track: range, steps (1-2 semitones), leaps, repeats, stepShare, contour counts, climax (position 0 first onset to 1 last note end); per section range and mean pitch. velocity: mean, population stdev, extremes and distinct values of the written velocities; spreadShare and chanceShare are the shares of notes with velocitySpread or chance < 1, which Bitwig re-rolls at playback. "
    "mixer: channels[] rows with track, type, parent, volume {ref, value, display, db}, pathDb (null when a group is silent), pan {ref, value, display, position} (position = (value - 0.5) * 2), mute, solo, sends[{ref, value, display, db, name, enabled, preFader, effectTrack}]; dB is parsed from the host display text and null for -inf; summary faderDb {min, max, spread}, atUnity, silentFaders, muted, soloed, sends per effect track; per section pan[{track, position}] with left/centre/right counts and meanAbsPan. devices: tracks[] rows with track, type, parent, output and devices[{device, name, type, modulators, sidechains}]; summary groups, feeds, deviceNames, sidechainSources, modulation; a failed read makes that element null and counts under unread; chains inside devices and preset names are not read. roles: lowest, median and highest written pitch and polyphony (mean count of its notes sounding at each of its onsets). "
    "automation: lanes[] with track, target (parameter ref or null), name, count, pointsHash, automationClips and a reason when unmeasured; a lane whose points.get pointsHash differs from the listed one changed between reads and is unmeasured; per section and lane start, end, min, max (normalized 0..1), travel, direction (up, down, flat), travelPerBar and rampIntoEnd (change over the last bar); values are held or linear between points, segment curves are not applied, and arranger automation clips' own points are not read."
)

SPECS: dict[str, ToolSpec] = {
    "project.analyze": ToolSpec(
        ProjectAnalyzeArgs,
        PROJECT_ANALYZE_DESCRIPTION,
        True,
        examples=(
            {},
            {"metrics": ["density", "harmony"], "offsetBeats": 4},
            {"midiPath": "/tmp/song.mid"},
            {"file": "/home/me/project-read.json"},
        ),
        host=False,
    ),
    "project.analyzeTree": ToolSpec(
        ProjectAnalyzeTreeArgs,
        PROJECT_ANALYZE_TREE_DESCRIPTION,
        False,
        examples=(
            {},
            {"reference": "/tmp/ref.json", "modes": ["loudness", "spectrum", "dynamics"], "calibrate": True},
            {"start": 32, "end": 64, "targets": {"loudness.integratedLufs": {"min": -12, "max": -8}}},
        ),
        host=False,
        annotations=STEER,
        records="tree.nodes",
    ),
}

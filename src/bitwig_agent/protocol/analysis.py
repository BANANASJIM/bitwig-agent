from __future__ import annotations

from typing import Annotated, Literal, Self

from pydantic import Field, field_validator, model_validator

from bitwig_agent.protocol.annotations import STEER
from bitwig_agent.protocol.audio import Range, json_path
from bitwig_agent.protocol.base import (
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
        "its marker events are the cue markers."
    )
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


class ProjectAnalyzeTreeArgs(StrictModel):
    timeoutMs: int = long_timeout(RENDER_TIMEOUT_MS, RENDER_TIMEOUT_MS)
    start: Beat = omitted(description="Span start in beats (default: the start of the song).")
    end: Beat = omitted(description="Span end in beats (default: the end of the last clip, rounded up to a bar).")
    tailBeats: Annotated[float, Field(ge=0, le=256)] = omitted(
        description="Beats rendered after end so effect tails are in the file; only start..end is analysed (default one bar)."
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
        description="A runId from an earlier call: return its stored findings and tree nodes at limit/offset and nodeLimit/nodeOffset, without reading Bitwig or rendering again (only those, cacheDir and timeoutMs may accompany it)."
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
        modes = self.modes or ["loudness", "spectrum"]
        targets = self.targets or {}
        inherits = self.since is not None and self.modes is None  # the modes come from the earlier run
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
    "jobs.get inside that budget. A render still running when the budget is spent, or acknowledged, ends the call as "
    "outcome unknown, reason not_observed, nothing measured and no run stored; its next names the job to follow and "
    "says to call again (a new run renders again; only measurements of files with identical content come from the "
    "cache). A render that ends unknown is an unknown result: follow its job with jobs.get; it is never "
    "retried. Measurements of a file already measured come from the cache (cost.cacheHits); renders are not reused (the "
    "fingerprint cannot see device parameters). since=<runId> adds compare {since, viewHash {before, after, equal}, noise "
    "(calibrate|since|none), nodes {compared, onlyBefore, onlyAfter}, summary (fields per verdict), changes (fields past "
    "their noise, ranked by how many times over it; limit/offset; truncated)}; call calibrate on the first run (or on both) "
    "so the changes have a noise, and render once after project.open before the first run. To compare two runs call again with since=<runId> and read compare.changes; do not diff nodes by hand. "
    "audio.compare fits files outside a run, or reference ranges, when there is no earlier run to compare with."
)

PROJECT_ANALYZE_DESCRIPTION = (
    "Objective metrics from project data, not audio: the arrangement's notes and clips (tracks.list, arranger.list, "
    "notes.get of each arranger instrument clip, devices.list, tracks.get for mixer, tracks.routing.get, modulators.list and devices.sidechain.get for devices, automation.lanes.list and automation.points.get for automation, the transport tempo and "
    "time-signature lanes; nothing is written or selected), or an absolute MIDI file with midiPath (offline). "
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
    "Values are measurements without targets or genre defaults; compare them against a reference or your intent."
)

SPECS: dict[str, ToolSpec] = {
    "project.analyze": ToolSpec(
        ProjectAnalyzeArgs,
        PROJECT_ANALYZE_DESCRIPTION,
        True,
        examples=({}, {"metrics": ["density", "harmony"], "offsetBeats": 4}, {"midiPath": "/tmp/song.mid"}),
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

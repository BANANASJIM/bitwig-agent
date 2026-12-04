from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Field, field_validator

from bitwig_agent.protocol.base import Nonempty, ToolSpec, long_timeout, omitted, validate_local_path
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
        summary="Objective metrics from the arrangement's notes and clips (or a MIDI file with midiPath), not audio: "
        "density and layer changes per section, phrase lengths, first peak, key/chords/Roman numerals (analysis "
        "extra), melody range and motion, velocity variation. Sections from cue markers or sections=[...].",
    ),
}

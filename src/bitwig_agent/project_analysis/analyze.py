"""Running project metrics over a song and shaping the result: the third layer of project.analyze.

Sections go the shared core's way: `sections_from_args` reads them (or the one top-level span), `Section.resolve`
puts each on the song's beats (the one clamping rule of every analysis tool), and `evaluate` hands them to every metric with the song (`Whole`). A top-level span
crops the song first; the cue markers inside it are then the sections.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from bitwig_agent.analysis.metrics import REGISTRY, Metric, MissingExtra, evaluate
from bitwig_agent.analysis.sections import ConstantMeter, ConstantTempo, PiecewiseTempo, Section, sections_from_args
from bitwig_agent.client import HostClient
from bitwig_agent.errors import bridge_error
from bitwig_agent.project_analysis import acquire
from bitwig_agent.project_analysis.metrics import NAMES, PREFIX
from bitwig_agent.project_analysis.model import Song, beats, crop, marker_sections, song_end


async def handle(client: HostClient, args: dict[str, Any], timeout_ms: int) -> dict[str, Any]:
    if "midiPath" in args:
        song = acquire.from_midi(args["midiPath"])
    else:
        run, _ = select(args.get("metrics"))
        inputs = frozenset(i for m in run for i in m.inputs)
        if "file" in args:
            required = (*acquire.BACKBONE, "notes.get", *(("tracks.get",) if "mixer" in inputs else ()))
            song = await acquire.from_file(args["file"], timeout_ms, inputs=inputs, required=required)
        else:
            song = await acquire.from_host(client, timeout_ms, inputs=inputs)
    return analyze(song, args)


def select(names: list[str] | None) -> tuple[list[Metric], list[dict[str, Any]]]:
    """The project metrics to run and the ones skipped (the core's Registry.select under project.)."""
    unknown = sorted(set(names or ()) - set(NAMES))
    if unknown:
        raise bridge_error("invalid_params", f"Unknown project metrics {unknown}.", metrics=list(NAMES))
    try:
        return REGISTRY.select(None if names is None else [PREFIX + n for n in names], PREFIX)
    except MissingExtra as exc:
        raise bridge_error("unsupported_platform", str(exc)) from exc


def resolve(song: Song, section: Section) -> Section:
    """section on the song's beats by the core's one clamping rule (Section.resolve)."""
    try:
        return section.resolve(song.start, song.end, "Beat", song.tempo)
    except ValueError as exc:  # empty, outside the song, or a bound in seconds without a project tempo
        raise bridge_error("invalid_params", f"{exc}.") from exc


def view(song: Song, args: dict[str, Any]) -> tuple[Song, list[Section], dict[str, bool]]:
    """The song as the call asks to see it (offsetBeats, the named tracks, a top-level span), its sections, and the
    clamp flags of a top-level span (given sections carry their own)."""
    if "originBeat" in args:
        assert isinstance(song.meter, ConstantMeter)  # every acquisition gives one meter today
        meter = replace(song.meter, origin_beat=float(args["originBeat"]))
        song = replace(song, meter=meter, end=song_end(song.tracks, meter))  # the extent on the new bar grid
    if "offsetBeats" in args:
        if not isinstance(song.tempo, ConstantTempo | PiecewiseTempo):
            raise bridge_error("invalid_params", "offsetBeats needs the project tempo, which was not observed.")
        song = replace(song, tempo=replace(song.tempo, offset_beats=float(args["offsetBeats"])))
    if "tracks" in args:
        names = [t.name for t in song.tracks]
        unknown = [name for name in args["tracks"] if name not in names]
        if unknown:
            raise bridge_error("invalid_params", f"No track with notes or clips named {unknown}.", tracks=names)
        song = replace(song, tracks=tuple(t for t in song.tracks if t.name in args["tracks"]))
    given = [resolve(song, section) for section in sections_from_args(args)]
    if "sections" in args:
        return song, given, {}
    if given:  # a top-level span
        song = crop(song, *beats(given[0]))
        return song, marker_sections(song), given[0].flags()
    return song, marker_sections(song), {}


def summary(song: Song, sections: list[Section], span_flags: dict[str, bool]) -> dict[str, Any]:
    seconds = song.seconds(song.end)
    return {
        "span": {"startBeat": song.start, "endBeat": song.end, **span_flags},
        "source": song.source,
        "bpm": song.tempo.bpm if isinstance(song.tempo, ConstantTempo) else None,
        **({"tempoChanges": [list(c) for c in song.tempo.changes]} if isinstance(song.tempo, PiecewiseTempo) else {}),
        "beatsPerBar": song.meter.beats_per_bar if isinstance(song.meter, ConstantMeter) else None,
        "originBeat": song.meter.origin_beat if isinstance(song.meter, ConstantMeter) else None,
        "startBeat": song.start,
        "endBeat": song.end,
        "bars": round(song.bar_of(song.end) - song.bar_of(song.start), 3),
        "endSeconds": None if seconds is None else round(seconds, 2),
        "sections": [s.fields() for s in sections],
        "tracks": [
            {"name": t.name, "kind": t.kind, "notes": len(t.notes), "clips": len(t.regions), "drums": t.drums}
            for t in song.tracks
        ],
    }


def analyze(song: Song, args: dict[str, Any]) -> dict[str, Any]:
    run, skipped = select(args.get("metrics"))
    song, sections, span_flags = view(song, args)
    out: dict[str, Any] = {"song": summary(song, sections, span_flags), "metrics": {}}
    for metric in run:  # every project metric is whole-scope: it gets the song and every section at once
        out["metrics"][metric.name.removeprefix(PREFIX)] = evaluate(metric, {}, sections, lambda _: (song, {}), args)
    if skipped:
        out["skipped"] = skipped
    return out

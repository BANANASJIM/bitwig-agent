"""Running project metrics over a song and shaping the result: the third layer of project.analyze.

Sections go the shared core's way: `sections_from_args` reads them (or the one top-level span), each `Bound` resolves to
beats through the song's tempo map, and `evaluate` hands them to every metric with the song (`Whole`). A top-level span
crops the song first; the cue markers inside it are then the sections.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from bitwig_agent.analysis.metrics import REGISTRY, MissingExtra, evaluate
from bitwig_agent.analysis.sections import ConstantTempo, Section, sections_from_args
from bitwig_agent.errors import bridge_error
from bitwig_agent.project_analysis import acquire
from bitwig_agent.project_analysis.metrics import NAMES, PREFIX
from bitwig_agent.project_analysis.metrics.base import rounded
from bitwig_agent.project_analysis.model import Song, beat_section, beats, crop, marker_sections


async def handle(client: Any, args: dict[str, Any], timeout_ms: int) -> dict[str, Any]:
    if "midiPath" in args:
        song = acquire.from_midi(args["midiPath"])
    else:
        song = await acquire.from_host(client, timeout_ms)
    return analyze(song, args)


def resolve(song: Song, section: Section) -> tuple[Section, dict[str, Any]]:
    """section with both bounds in beats, clamped to the song (a missing start or end is the song's, seconds go
    through the tempo map), and the clamp flags to report. A section entirely outside the song is refused."""
    try:
        start = song.start if section.start is None else section.start.beat(song.tempo)
        end = song.end if section.end is None else section.end.beat(song.tempo)
    except ValueError as exc:  # a bound in seconds without a project tempo
        raise bridge_error("invalid_params", f"{section.label}: {exc}") from exc
    if end <= start:
        raise bridge_error(
            "invalid_params", f"{section.label} is empty: it ends at beat {end:g}, not after its start {start:g}."
        )
    if start >= song.end or end <= song.start:
        raise bridge_error(
            "invalid_params",
            f"{section.label} ({start:g}-{end:g}) lies outside the song (beats {song.start:g}-{song.end:g}).",
        )
    clamped = {}
    if start < song.start:
        start, clamped["startClamped"] = song.start, True
    if end > song.end:
        end, clamped["endClamped"] = song.end, True
    return beat_section(section.name, start, end), clamped


def view(song: Song, args: dict[str, Any]) -> tuple[Song, list[Section], dict[str | None, dict[str, Any]]]:
    """The song as the call asks to see it (offsetBeats, the named tracks, a top-level span), its sections, and the
    clamp flags of each given section (by name; None for a top-level span)."""
    if isinstance(song.tempo, ConstantTempo) and "offsetBeats" in args:
        song = replace(song, tempo=ConstantTempo(song.tempo.bpm, float(args["offsetBeats"])))
    if "tracks" in args:
        names = [t.name for t in song.tracks]
        unknown = [name for name in args["tracks"] if name not in names]
        if unknown:
            raise bridge_error("invalid_params", f"No track with notes or clips named {unknown}.", tracks=names)
        song = replace(song, tracks=tuple(t for t in song.tracks if t.name in args["tracks"]))
    resolved = [resolve(song, section) for section in sections_from_args(args)]
    given = [section for section, _ in resolved]
    clamps = {section.name: flags for section, flags in resolved if flags}
    if "sections" in args:
        return song, given, clamps
    if given:  # a top-level span
        song = crop(song, *beats(given[0]))
    return song, marker_sections(song), clamps


def summary(song: Song, sections: list[Section], clamps: dict[str | None, dict[str, Any]]) -> dict[str, Any]:
    seconds = song.seconds(song.end)
    return {
        "span": {"startBeat": song.start, "endBeat": song.end, **clamps.get(None, {})},
        "source": song.source,
        "bpm": song.tempo.bpm if isinstance(song.tempo, ConstantTempo) else None,
        "beatsPerBar": song.beats_per_bar,
        "startBeat": song.start,
        "endBeat": song.end,
        "bars": rounded((song.end - song.start) / song.beats_per_bar),
        "endSeconds": None if seconds is None else rounded(seconds, 2),
        "sections": [{**s.fields(), **clamps.get(s.name, {})} for s in sections],
        "tracks": [
            {"name": t.name, "kind": t.kind, "notes": len(t.notes), "clips": len(t.regions), "drums": t.drums}
            for t in song.tracks
        ],
    }


def analyze(song: Song, args: dict[str, Any]) -> dict[str, Any]:
    names = args.get("metrics")
    unknown = sorted(set(names or ()) - set(NAMES))
    if unknown:
        raise bridge_error("invalid_params", f"Unknown project metrics {unknown}.", metrics=list(NAMES))
    song, sections, clamps = view(song, args)
    try:
        run, skipped = REGISTRY.select(None if names is None else [PREFIX + n for n in names], PREFIX)
    except MissingExtra as exc:
        raise bridge_error("unsupported_platform", str(exc)) from exc
    out: dict[str, Any] = {"song": summary(song, sections, clamps), "metrics": {}}

    def cut(section: Section | None) -> tuple[Song, dict[str, Any]]:
        return (song if section is None else crop(song, *beats(section))), {}

    for metric in run:
        out["metrics"][metric.name.removeprefix(PREFIX)] = evaluate(metric, {}, sections, cut, args)
    if skipped:
        out["skipped"] = skipped
    return out

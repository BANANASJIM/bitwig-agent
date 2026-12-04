"""Running project metrics over a song and shaping the result: the third layer of project.analyze."""

from __future__ import annotations

import importlib.util
from dataclasses import replace
from typing import Any

from bitwig_agent.analysis.metrics import REGISTRY, envelope
from bitwig_agent.analysis.sections import ConstantTempo, sections_from_args
from bitwig_agent.errors import bridge_error
from bitwig_agent.project_analysis import acquire
from bitwig_agent.project_analysis.metrics import NAMES, REQUIRES
from bitwig_agent.project_analysis.metrics.base import rounded
from bitwig_agent.project_analysis.model import Song, SongSection, crop


async def handle(client: Any, args: dict[str, Any], timeout_ms: int) -> dict[str, Any]:
    if "midiPath" in args:
        song = acquire.from_midi(args["midiPath"])
    else:
        song = await acquire.from_host(client, timeout_ms)
    return analyze(song, args)


def view(song: Song, args: dict[str, Any]) -> Song:
    """The song as the call asks to see it: offsetBeats on the tempo, the named tracks, the span, the given sections."""
    if isinstance(song.tempo, ConstantTempo) and "offsetBeats" in args:
        song = replace(song, tempo=ConstantTempo(song.tempo.bpm, float(args["offsetBeats"])))
    if "tracks" in args:
        names = [t.name for t in song.tracks]
        unknown = [name for name in args["tracks"] if name not in names]
        if unknown:
            raise bridge_error("invalid_params", f"No track with notes or clips named {unknown}.", tracks=names)
        song = replace(song, tracks=tuple(t for t in song.tracks if t.name in args["tracks"]))
    try:
        given = sections_from_args(args)
        resolved = [
            (s.name, s.start.beat(song.tempo) if s.start else song.start, s.end.beat(song.tempo) if s.end else song.end)
            for s in given
        ]
    except ValueError as exc:  # a bound in seconds without a project tempo
        raise bridge_error("invalid_params", str(exc)) from exc
    if "sections" in args:
        return replace(song, sections=tuple(SongSection(name or "", start, end) for name, start, end in resolved))
    if resolved:
        _, start, end = resolved[0]
        return crop(song, start, end)
    return song


def summary(song: Song) -> dict[str, Any]:
    seconds = song.seconds(song.end)
    return {
        "source": song.source,
        "bpm": song.tempo.bpm if isinstance(song.tempo, ConstantTempo) else None,
        "beatsPerBar": song.beats_per_bar,
        "startBeat": song.start,
        "endBeat": song.end,
        "bars": rounded((song.end - song.start) / song.beats_per_bar),
        "endSeconds": None if seconds is None else rounded(seconds, 2),
        "sections": [{"name": s.name, "startBeat": s.start, "endBeat": s.end} for s in song.sections],
        "tracks": [
            {"name": t.name, "kind": t.kind, "notes": len(t.notes), "clips": len(t.regions), "drums": t.drums}
            for t in song.tracks
        ],
    }


def analyze(song: Song, args: dict[str, Any]) -> dict[str, Any]:
    song = view(song, args)
    requested = args.get("metrics")
    out: dict[str, Any] = {"song": summary(song), "metrics": {}}
    for name in requested or NAMES:
        module, extra = REQUIRES.get(name, (None, None))
        if module and importlib.util.find_spec(module) is None:
            message = f"project.{name} needs the optional {extra} extra: pip install 'bitwig-agent[{extra}]'"
            if requested:
                raise bridge_error("unsupported_platform", message)
            out.setdefault("skipped", []).append({"metric": name, "reason": message})
            continue
        metric = REGISTRY[f"project.{name}"]
        out["metrics"][name] = envelope({}, metric, [metric.compute(song, args)], sectioned=False)
    return out

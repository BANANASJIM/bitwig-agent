from __future__ import annotations

import json
from dataclasses import replace
from typing import Any, cast

from bitwig_agent.analysis.paging import page
from bitwig_agent.client import HostClient
from bitwig_agent.core.serialize import canonical_key, is_number
from bitwig_agent.errors import BridgeError, bridge_error
from bitwig_agent.project_analysis import acquire
from bitwig_agent.project_analysis.model import Song
from bitwig_agent.protocol import TOOLS
from bitwig_agent.protocol.base import InputError
from bitwig_agent.protocol.song import DEFAULT_FINDINGS
from bitwig_agent.song import diff, diff_energy, view
from bitwig_agent.song.chords import ChordError
from bitwig_agent.song.constants import GRID_LEVEL, LEVELS, MIX_LEVEL, NOTES_LEVEL
from bitwig_agent.song.diff_mix import LevelError
from bitwig_agent.song.findings import Reads, Scope

ALL_NOTES = 100000
BAR_BOUNDS = 2
LEVEL_KEYS = ((GRID_LEVEL, "bars"), (NOTES_LEVEL, "notes"), (MIX_LEVEL, "mix"))


def view_args(intent: dict[str, Any], args: dict[str, Any], levels: list[int]) -> dict[str, Any]:
    level = (
        MIX_LEVEL
        if MIX_LEVEL in levels and "mix" in intent
        else NOTES_LEVEL
        if NOTES_LEVEL in levels and "notes" in intent
        else GRID_LEVEL
        if GRID_LEVEL in levels and "bars" in intent
        else 0
    )
    origin = args.get("originBeat", (intent.get("timeline") or {}).get("originBeat"))
    return {"level": level, "maxNotes": ALL_NOTES, **({"originBeat": origin} if origin is not None else {})}


def _valid_view(seen: Any) -> bool:
    if not isinstance(seen, dict):
        return False
    level = seen.get("level")
    if isinstance(level, bool) or level not in LEVELS:
        return False
    song, source = seen.get("song"), seen.get("source")
    if not isinstance(song, dict) or not isinstance(source, dict):
        return False
    if not (
        is_number(song.get("originBeat"))
        and is_number(song.get("beatsPerBar"))
        and song["beatsPerBar"] > 0
        and is_number(song.get("endBeat"))
        and isinstance(song.get("key"), dict)
        and isinstance(song["key"].get("declared"), dict)
    ):
        return False
    if not (
        isinstance(source.get("viewHash"), str)
        and isinstance(source.get("complete"), bool)
        and isinstance(source.get("unknown"), list)
    ):
        return False
    tracks = seen.get("tracks")
    return (
        isinstance(seen.get("sections"), list)
        and isinstance(seen.get("markers"), list)
        and isinstance(tracks, list)
        and all(
            isinstance(t, dict) and isinstance(t.get("name"), str) and isinstance(t.get("ref"), dict) for t in tracks
        )
    )


def _check_bar_range(seen: dict[str, Any], need: int, bars: tuple[int, int] | None) -> None:
    if need < GRID_LEVEL or "barRange" not in seen:
        return
    bar_range = seen["barRange"]
    if not isinstance(bar_range, dict):
        raise bridge_error("invalid_file", "viewFile has a malformed barRange.")
    lo, hi, song_bars = bar_range.get("from"), bar_range.get("to"), bar_range.get("songBars")
    if (
        isinstance(lo, bool)
        or isinstance(hi, bool)
        or not isinstance(lo, int)
        or not isinstance(hi, int)
        or not isinstance(song_bars, list)
        or len(song_bars) != BAR_BOUNDS
        or any(isinstance(b, bool) or not isinstance(b, int) for b in song_bars)
    ):
        raise bridge_error("invalid_file", "viewFile has a malformed barRange.")
    s_lo, s_hi = song_bars
    if lo > hi or s_lo > s_hi or lo < s_lo or hi > s_hi:
        raise bridge_error("invalid_file", "viewFile has a malformed barRange.")
    if (lo, hi) == (s_lo, s_hi):
        return
    if bars is not None and (lo == s_lo or lo <= bars[0]) and (hi == s_hi or bars[1] <= hi):
        return
    raise bridge_error(
        "invalid_file",
        f"viewFile covers only bars {lo}-{hi} of {s_lo}-{s_hi}; provide a full-song song.view or a bars scope within {lo}-{hi}.",
    )


def _check_track_filter(seen: dict[str, Any]) -> None:
    if "trackFilter" not in seen:
        return
    track_filter = seen["trackFilter"]
    names = {t["name"] for t in seen["tracks"]}
    if (
        not isinstance(track_filter, list)
        or not track_filter
        or not all(isinstance(t, str) and t in names for t in track_filter)
    ):
        raise bridge_error("invalid_file", "viewFile has a malformed trackFilter.")


async def load_view_file(
    path: str,
    view_for: dict[str, Any],
    bars: tuple[int, int] | None = None,
) -> dict[str, Any]:
    seen = await acquire.load_json_file(path, "viewFile")
    if not _valid_view(seen):
        raise bridge_error("invalid_file", "viewFile is not a usable song.view result.")
    need = view_for["level"]
    if seen["level"] < need:
        raise bridge_error("invalid_file", f"viewFile has level {seen['level']}, but this intent needs level {need}.")
    for level, key in LEVEL_KEYS:
        if need >= level and not isinstance(seen.get(key), list):
            raise bridge_error("invalid_file", f"viewFile lacks the {key} array required for level {need}.")
    if "originBeat" in view_for and seen["song"]["originBeat"] != view_for["originBeat"]:
        raise bridge_error(
            "invalid_params",
            f"viewFile has originBeat {seen['song']['originBeat']}, but originBeat {view_for['originBeat']} was requested.",
        )
    _check_bar_range(seen, need, bars)
    _check_track_filter(seen)
    return cast(dict[str, Any], seen)


def _reads_of(song: Song) -> Reads:
    return Reads(
        {t.name: list(t.regions) for t in song.tracks},
        {canonical_key(lane.target): lane for lane in song.lanes or () if lane.target is not None},
    )


async def look_up(client: HostClient, wanted: set[str], timeout_ms: int) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key in sorted(wanted):
        kind, _, what = key.partition(":")
        method, params, field = (
            ("devices.catalog", {"query": what}, "devices")
            if kind == "catalog"
            else ("parameters.list", {"target": json.loads(what)}, "parameters")
        )
        try:
            out[key] = (await client.call(method, params, TOOLS[method].bound(timeout_ms)))[field]
        except BridgeError as exc:
            out[key] = {"unknown": exc.error["reason"]}
    return out


def lookup_reads(lookups: dict[str, Any]) -> list[dict[str, str]]:
    return [{"method": "devices.catalog" if k.startswith("catalog:") else "parameters.list", "for": k} for k in lookups]


async def handle(client: HostClient, args: dict[str, Any], timeout_ms: int) -> dict[str, Any]:
    intent = args["intent"]
    levels = sorted(set(args.get("levels", LEVELS)))
    view_for = view_args(intent, args, levels)
    audio_source: tuple[str, float, float | None] | None = None
    if "audioPath" in args:
        audio_source = (args["audioPath"], float(args.get("offsetBeats", 0.0)), None)
    elif "analyzeTreeRun" in args:
        audio_source = diff_energy.resolve_analyze_tree_run(args["analyzeTreeRun"], args.get("cacheDir"))
    requested_bars = view.parse_bars(args["bars"]) if "bars" in args else None
    if "viewFile" in args:
        seen = await load_view_file(args["viewFile"], view_for, requested_bars)
        reads = Reads()
        lookup_client: HostClient = acquire.Saved([])
    elif "file" in args:
        reading, saved = await view.read_file(args["file"], timeout_ms, view_for["level"] >= MIX_LEVEL)
        seen = view.build(reading, view_for)
        reads = _reads_of(reading.song)
        lookup_client = saved
    else:
        reading = await view.read(client, timeout_ms, view_for["level"] >= MIX_LEVEL)
        seen = view.build(reading, view_for)
        reads = _reads_of(reading.song)
        lookup_client = client
    names = [t["name"] for t in seen["tracks"]]
    absent = [n for n in args.get("tracks", []) if n not in names]
    if absent:
        raise bridge_error("invalid_params", f"No track named {absent}.", tracks=names)
    scope = Scope(
        frozenset(levels),
        requested_bars,
        frozenset(args["tracks"]) if "tracks" in args else None,
    )
    if audio_source is not None and "energy" in intent and scope.tracks is None:
        needed = {name for entry in intent["energy"] for name in (entry["section"], entry["vsSection"])}
        path, offset, floor = audio_source
        energy_readings = await diff_energy.measure_sections(seen, path, offset, needed, floor)
        reads = replace(reads, energy=energy_readings)
    lookups: dict[str, Any] = {}
    try:
        done, wanted = diff.diff(intent, seen, scope, reads)
        if wanted:
            lookups = await look_up(lookup_client, wanted, timeout_ms)
            done, _ = diff.diff(intent, seen, scope, replace(reads, lookups=lookups))
    except (ChordError, LevelError, InputError) as exc:
        raise bridge_error("invalid_params", str(exc)) from exc
    shown, cut = page(done["findings"], args.get("offset", 0), args.get("limit", DEFAULT_FINDINGS))
    return {
        "summary": done["summary"],
        "findings": shown,
        **({"truncated": cut} if cut else {}),
        **({"lookups": lookup_reads(lookups)} if lookups else {}),
        "source": seen["source"],
    }

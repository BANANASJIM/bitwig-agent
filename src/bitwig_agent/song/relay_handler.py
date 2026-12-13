"""The song.beatRelay handler: read the song (host or a saved project.read file), find the relay, confirm on stems."""

from __future__ import annotations

import asyncio
import math
from pathlib import Path
from typing import Any

from bitwig_agent.analysis.paging import page
from bitwig_agent.analysis.sections import ConstantMeter
from bitwig_agent.audio import pipewire
from bitwig_agent.client import load_json
from bitwig_agent.errors import BridgeError, bridge_error
from bitwig_agent.project_analysis import acquire, analyze
from bitwig_agent.project_analysis.model import Song, Track
from bitwig_agent.protocol import song as spec
from bitwig_agent.song import relay, view

FILE_NEEDS = ("tracks.list", "arranger.list", "notes.get")
STEM_MARGIN_SECONDS = 0.25  # onset detection needs audio on both sides of a window edge
STEM_REFINE_MS = 10.0  # beyond the onset detector's envelope hop: hits mode moves each onset to its first sample
LISTS = {"tracks.list": "tracks", "arranger.list": "clips", "notes.get": "notes"}  # the array each needed read carries
NOTE_FIELDS = ("beat", "duration", "pitch", "velocity")
MAPPING = ("tempoLane", "timeSignatureLane")


class _NoHost:
    async def call(self, method: str, _params: dict[str, Any], _timeout_ms: int) -> dict[str, Any]:
        raise BridgeError({"reason": "limit_reached", "message": f"{method} was left out of the saved page"})


def _number(value: Any) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def defect(method: str, result: Any) -> str | None:
    """Why a saved read's result cannot stand for the host's (None when it can)."""
    key = LISTS[method]
    if not isinstance(result, dict) or not isinstance(result.get(key), list):
        return f"result is not an object with a {key} array"
    if method != "notes.get":
        return None
    if not isinstance(result.get("complete", True), bool):
        return "complete is not a boolean"
    if not all(isinstance(n, dict) and all(_number(n.get(f)) for f in NOTE_FIELDS) for n in result[key]):
        return f"a note lacks a numeric {'/'.join(NOTE_FIELDS)}"
    return None


class Saved:
    """The reads of a saved project.read; a read the file lacks or holds as an error is recorded in missing."""

    def __init__(self, entries: list[dict[str, Any]]):
        self.replay = acquire.Replay(entries, _NoHost())
        self.missing: list[dict[str, Any]] = []

    async def call(self, method: str, params: dict[str, Any], timeout_ms: int) -> dict[str, Any]:
        try:
            result = await self.replay.call(method, params, timeout_ms)
            if method in FILE_NEEDS and (why := defect(method, result)):
                error = {"reason": "invalid_result", "message": f"the file's {method} read is unusable: {why}"}
            else:
                return result
        except KeyError:
            error = {"reason": "not_in_file", "message": f"the file has no {method} read for this target"}
        except BridgeError as exc:
            error = exc.error
        if method in FILE_NEEDS:
            self.missing.append({"method": method, "target": params.get("target"), "reason": error["reason"]})
        raise BridgeError(error)


async def read_file(path: str, timeout_ms: int) -> Song:
    saved = Saved([])
    try:
        pages = load_json(await asyncio.to_thread(Path(path).read_text, encoding="utf-8"))
        saved = Saved([e for p in (pages if isinstance(pages, list) else [pages]) for e in p["reads"]])
        song = await acquire.acquire(saved, timeout_ms, keep_unreadable=True)
    except (OSError, ValueError, KeyError, TypeError, BridgeError) as exc:
        raise bridge_error(
            "invalid_file", f"file is not a usable project.read result: {exc!r}.", missing=saved.missing
        ) from exc
    if saved.missing:
        raise bridge_error("invalid_file", "file lacks reads song.beatRelay needs.", missing=saved.missing)
    return song


def pick(song: Song, wanted: list[str]) -> list[Track]:
    """The tracks named (or given by id), refusing an unknown, ambiguous or repeated one."""
    found, absent, ambiguous = [], [], {}
    for key in wanted:
        hits = [t for t in song.tracks if t.id == key] or [t for t in song.tracks if t.name == key]
        if not hits:
            absent.append(key)
        elif len(hits) > 1:
            ambiguous[key] = [t.ref for t in hits]
        else:
            found.append(hits[0])
    if absent:
        names = [t.name for t in song.tracks]
        raise bridge_error("invalid_params", f"No unmuted track with notes or clips named {absent}.", tracks=names)
    if ambiguous:
        raise bridge_error("ambiguous_name", "Several tracks have this name: give a track id.", candidates=ambiguous)
    if len({t.id for t in found}) < len(found):
        raise bridge_error("invalid_params", f"A track is given more than once in {wanted}.")
    return found


def bar_range(song: Song, bars: Any) -> dict[str, Any]:
    """The asked bars cut to the song's (as song.view), refused when none is left."""
    first, last = view.parse_bars(bars)
    have = (math.floor(song.bar_of(song.start) + relay.EPS), round(song.bar_of(song.end)) - 1)
    lo, hi = max(first, have[0]), min(last, have[1])
    if lo > hi:
        raise bridge_error(
            "invalid_params", f"bars {first}-{last} lie outside the song: it has bars {have[0]}-{have[1]}."
        )
    return {"from": lo, "to": hi, "songBars": list(have), "clamped": (lo, hi) != (first, last)}


async def heard(song: Song, run: dict[str, Any], path: str) -> dict[str, Any]:
    """The onsets audio.analyze finds in the run's window of a stem (detected with a margin, counted inside)."""
    start, end = song.seconds(run["startBeat"]), song.seconds(run["endBeat"])
    if start is None or end is None:
        return {"skipped": "no_tempo"}
    window = {"startSeconds": round(start, 3), "endSeconds": round(end, 3)}
    caveats = [u["reason"] for u in song.source.get("unknown", ()) if u.get("element") in MAPPING]
    try:
        out = await pipewire.analyze(
            {
                "path": path,
                "mode": "onsets",
                "startSeconds": max(0.0, start - STEM_MARGIN_SECONDS),
                "endSeconds": end + STEM_MARGIN_SECONDS,
            }
        )
    except BridgeError as exc:
        return window | {"skipped": exc.error["message"]}
    rate, times = out["sampleRate"], out["onsets"]
    exact = (
        await pipewire.analyze(
            {
                "path": path,
                "mode": "hits",
                "hits": [{"seconds": t, "key": i} for i, t in enumerate(times)],
                "refineMs": STEM_REFINE_MS,
                "maxHits": len(times),
            }
        )
        if times
        else {"hits": []}
    )
    frames = [round(times[h["key"]] * rate) + round(h["offsetMs"] * rate / 1000) for h in exact["hits"]]
    first, stop = round(start * rate), round(end * rate)
    return (
        window
        | {"onsets": None if out["truncated"] else sum(1 for f in frames if first <= f < stop)}
        | ({"audioEndsAt": out["durationSeconds"]} if out["durationSeconds"] < end else {})
        | ({"mappingCaveats": caveats} if caveats else {})
    )


async def shape(song: Song, finding: dict[str, Any], stems: dict[str, str], args: dict[str, Any]) -> None:
    """Page each run's positions and count the stem onsets of each stopped track's runs."""
    for stopped in finding["stopped"]:
        path = stems.get(stopped["ref"]["id"])
        for run in stopped["runs"]:
            if path:
                run["audio"] = await heard(song, run, path)
    for run in [r for s in finding["stopped"] for r in s["runs"]] + finding["union"]:
        for key in ("missedAt", "soundingAt"):
            run[key], cut = page(
                run[key], args.get("positionOffset", 0), args.get("positionLimit", spec.DEFAULT_RELAY_POSITIONS)
            )
            if cut:
                run[key + "Truncated"] = cut


def params(args: dict[str, Any]) -> relay.Params:
    return relay.Params(
        spec.RELAY_GRID_STEPS[args.get("grid", spec.DEFAULT_RELAY_GRID)],
        args.get("toleranceBeats", spec.DEFAULT_TOLERANCE_BEATS),
        args.get("minVelocity", spec.DEFAULT_MIN_VELOCITY),
        args.get("lookbackBars", spec.DEFAULT_LOOKBACK_BARS),
        args.get("steadyShare", spec.DEFAULT_STEADY_SHARE),
        args.get("minRun", spec.DEFAULT_MIN_RUN),
    )


def per_bar(song: Song, p: relay.Params, grid: str) -> int:
    cells = relay.positions_per_bar(song, p.spb)
    if cells is None:
        fits = [g for g, spb in spec.RELAY_GRID_STEPS.items() if relay.positions_per_bar(song, spb)]
        raise bridge_error("invalid_params", f"grid {grid} does not divide the bar evenly.", grids=fits)
    return cells


async def handle(client: Any, args: dict[str, Any], timeout_ms: int) -> dict[str, Any]:
    song = await read_file(args["file"], timeout_ms) if "file" in args else await acquire.from_host(client, timeout_ms)
    song, _, _ = analyze.view(song, {k: args[k] for k in ("originBeat",) if k in args})
    tracks = pick(song, args["tracks"])
    given = args.get("stems", {})
    stems = {t.id: given[key] for t, key in zip(pick(song, list(given)), given, strict=True)}
    p, grid = params(args), args.get("grid", spec.DEFAULT_RELAY_GRID)
    cells = per_bar(song, p, grid)
    found = relay.find(song, tracks, p, cells)
    findings, bars = found["findings"], None
    if "bars" in args:
        bars = bar_range(song, args["bars"])
        lo, hi = song.meter.beat_of(bars["from"]), song.meter.beat_of(bars["to"] + 1)
        findings = [f for f in findings if f["startBeat"] < hi and f["endBeat"] > lo]
    if "event" in args:
        findings = [f for f in findings if f["id"] == args["event"]]
        if not findings:
            raise bridge_error("invalid_params", f"No finding {args['event']} in these bars with these parameters.")
    ranked = relay.ranked(findings)
    shown, cut = page(ranked, args.get("offset", 0), args.get("limit", spec.DEFAULT_RELAY_FINDINGS))
    for finding in shown:
        await shape(song, finding, stems, args)
    return {
        "grid": grid,
        "positionsPerBar": cells,
        "originBeat": song.meter.origin_beat if isinstance(song.meter, ConstantMeter) else None,
        "meter": {"timeSignature": song.source.get("timeSignature"), "beatsPerBar": cells / p.spb},
        "params": {
            "toleranceBeats": p.tolerance,
            "minVelocity": p.min_velocity,
            "lookbackBars": p.lookback,
            "steadyShare": p.steady,
            "minRun": p.min_run,
        },
        "analyzed": {"startBeat": found["startBeat"], "endBeat": found["endBeat"]},
        **({"barRange": bars} if bars else {}),
        "tracks": found["tracks"],
        "silentTracks": [t["track"] for t in found["tracks"] if not t["onsets"] and "unknownSpans" not in t],
        **(
            {"source": {k: v for k, v in song.source.items() if k in ("unknown", "partialClips")}}
            if not song.source.get("complete", True)
            else {}
        ),
        "summary": {"findings": len(ranked), "offGrid": sum(t["offGrid"] for t in found["tracks"])},
        "findings": shown,
        **({"truncated": cut} if cut else {}),
    }

"""The song.beatRelay handler: read the song (host or a saved project.read file), find the relay, confirm on stems."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from bitwig_agent.analysis.paging import page
from bitwig_agent.audio import pipewire
from bitwig_agent.errors import bridge_error
from bitwig_agent.project_analysis import acquire, analyze
from bitwig_agent.project_analysis.model import Song
from bitwig_agent.protocol import song as spec
from bitwig_agent.song import relay, view


async def read_song(client: Any, args: dict[str, Any], timeout_ms: int) -> Song:
    if "file" not in args:
        return await acquire.from_host(client, timeout_ms)
    try:
        saved = json.loads(await asyncio.to_thread(Path(args["file"]).read_text))
        pages = saved if isinstance(saved, list) else [saved]
        return await acquire.acquire(acquire.Replay([e for p in pages for e in p["reads"]]), timeout_ms)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise bridge_error("invalid_params", f"file is not a usable project.read result: {exc!r}.") from exc


async def confirm(song: Song, finding: dict[str, Any], stems: dict[str, str]) -> dict[str, Any]:
    """Per stopped track with a stem: the onsets audio.analyze finds in the finding's window."""
    window = {"startSeconds": song.seconds(finding["startBeat"]), "endSeconds": song.seconds(finding["endBeat"])}
    out = {}
    for stopped in finding["stopped"]:
        if stopped["track"] in stems:
            heard = await pipewire.analyze({"path": stems[stopped["track"]], "mode": "onsets", **window})
            out[stopped["track"]] = {"onsets": heard["count"]}
    return out


async def handle(client: Any, args: dict[str, Any], timeout_ms: int) -> dict[str, Any]:
    song = await read_song(client, args, timeout_ms)
    song, _, _ = analyze.view(song, {k: args[k] for k in ("originBeat",) if k in args})
    have = [t.name for t in song.tracks]
    absent = [n for n in args["tracks"] if n not in have]
    if absent:
        raise bridge_error("invalid_params", f"No unmuted track with notes or clips named {absent}.", tracks=have)
    found = relay.find(
        song,
        args["tracks"],
        view.parse_bars(args["bars"]) if "bars" in args else None,
        relay.Params(
            spec.RELAY_GRID_STEPS[args.get("grid", spec.DEFAULT_RELAY_GRID)],
            args.get("toleranceBeats", spec.DEFAULT_TOLERANCE_BEATS),
            args.get("minVelocity", spec.DEFAULT_MIN_VELOCITY),
            args.get("lookbackBars", spec.DEFAULT_LOOKBACK_BARS),
            args.get("steadyShare", spec.DEFAULT_STEADY_SHARE),
            args.get("minRun", spec.DEFAULT_MIN_RUN),
        ),
    )
    ranked = relay.ranked(found["findings"])
    shown, cut = page(ranked, args.get("offset", 0), args.get("limit", spec.DEFAULT_RELAY_FINDINGS))
    for finding in shown:
        if args.get("stems"):
            finding["audio"] = await confirm(song, finding, args["stems"])
    return {
        "grid": args.get("grid", spec.DEFAULT_RELAY_GRID),
        "positionsPerBar": found["positionsPerBar"],
        "tracks": args["tracks"],
        "silentTracks": found["silent"],
        "summary": {"findings": len(ranked), "offGrid": found["offGrid"]},
        "findings": shown,
        **({"truncated": cut} if cut else {}),
    }

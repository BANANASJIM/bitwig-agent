"""The song.diff handler: one acquisition (the view's), the pure comparison, a page of findings."""

from __future__ import annotations

import json
from dataclasses import replace
from typing import Any

from bitwig_agent.analysis.paging import page
from bitwig_agent.errors import BridgeError, bridge_error
from bitwig_agent.protocol import TOOLS
from bitwig_agent.protocol.song import DEFAULT_FINDINGS
from bitwig_agent.song import diff, view
from bitwig_agent.song.chords import ChordError
from bitwig_agent.song.constants import GRID_LEVEL, LEVELS, MIX_LEVEL, NOTES_LEVEL
from bitwig_agent.song.findings import Reads, Scope
from bitwig_agent.song.mix import ref_key

ALL_NOTES = 100000  # the most song.view maxNotes takes: a cut view is reported unknown past the cut, never compared


def view_args(intent: dict[str, Any], args: dict[str, Any], levels: list[int]) -> dict[str, Any]:
    """What the view needs to show for what the intent asks about (the deepest level with something to compare)."""
    level = (
        MIX_LEVEL
        if MIX_LEVEL in levels and "mix" in intent
        else NOTES_LEVEL
        if NOTES_LEVEL in levels and "notes" in intent
        else GRID_LEVEL
        if GRID_LEVEL in levels and "bars" in intent
        else 0
    )
    origin = args.get("originBeat", intent.get("timeline", {}).get("originBeat"))
    return {"level": level, "maxNotes": ALL_NOTES, **({"originBeat": origin} if origin is not None else {})}


async def look_up(client: Any, wanted: set[str], timeout_ms: int) -> dict[str, Any]:
    """The reads suggestions asked for: devices.catalog by name, parameters.list of a device ref. A read that fails is
    {unknown: reason}: the finding then has no suggestion."""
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


async def handle(client: Any, args: dict[str, Any], timeout_ms: int) -> dict[str, Any]:
    intent = args["intent"]
    levels = sorted(set(args.get("levels", LEVELS)))
    view_for = view_args(intent, args, levels)
    reading = await view.read(client, timeout_ms, view_for["level"] >= MIX_LEVEL)
    song = reading.song
    seen = view.build(reading, view_for)
    names = [t["name"] for t in seen["tracks"]]
    absent = [n for n in args.get("tracks", []) if n not in names]
    if absent:
        raise bridge_error("invalid_params", f"No track named {absent}.", tracks=names)
    scope = Scope(
        frozenset(levels),
        view.parse_bars(args["bars"]) if "bars" in args else None,
        frozenset(args["tracks"]) if "tracks" in args else None,
    )
    reads = Reads(
        {t.name: list(t.regions) for t in song.tracks},
        {ref_key(lane.target): lane for lane in song.lanes or () if lane.target is not None},
    )
    lookups: dict[str, Any] = {}
    try:
        done, wanted = diff.diff(intent, seen, scope, reads)
        if wanted:
            lookups = await look_up(client, wanted, timeout_ms)
            done, _ = diff.diff(intent, seen, scope, replace(reads, lookups=lookups))
    except ChordError as exc:
        raise bridge_error("invalid_params", str(exc)) from exc
    shown, cut = page(done["findings"], args.get("offset", 0), args.get("limit", DEFAULT_FINDINGS))
    return {
        "summary": done["summary"],
        "findings": shown,
        **({"truncated": cut} if cut else {}),
        **({"lookups": lookup_reads(lookups)} if lookups else {}),
        "source": seen["source"],
    }

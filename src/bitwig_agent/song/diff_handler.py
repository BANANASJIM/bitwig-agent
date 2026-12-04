"""The song.diff handler: one acquisition (the view's), the pure comparison, a page of findings."""

from __future__ import annotations

from typing import Any

from bitwig_agent.analysis_tree.findings import page  # the one paging shape: truncated {shown, total, nextOffset?}
from bitwig_agent.errors import bridge_error
from bitwig_agent.protocol.song import DEFAULT_FINDINGS
from bitwig_agent.song import diff, view
from bitwig_agent.song.chords import ChordError
from bitwig_agent.song.findings import Scope

NOTES_LEVEL, GRID_LEVEL = 2, 1
ALL_NOTES = 100000  # the most song.view maxNotes takes: a cut view is reported unknown past the cut, never compared


def view_args(intent: dict[str, Any], args: dict[str, Any], levels: list[int]) -> dict[str, Any]:
    """What the view needs to show for what the intent asks about (the deepest level with something to compare)."""
    level = (
        NOTES_LEVEL
        if NOTES_LEVEL in levels and "notes" in intent
        else GRID_LEVEL
        if GRID_LEVEL in levels and "bars" in intent
        else 0
    )
    origin = args.get("originBeat", intent.get("timeline", {}).get("originBeat"))
    return {"level": level, "maxNotes": ALL_NOTES, **({"originBeat": origin} if origin is not None else {})}


async def handle(client: Any, args: dict[str, Any], timeout_ms: int) -> dict[str, Any]:
    intent = args["intent"]
    levels = sorted(set(args.get("levels", (0, 1, 2))))
    song, declared, gap, reads = await view.read(client, timeout_ms)
    seen = view.build(song, declared, gap, reads, view_args(intent, args, levels))
    names = [t["name"] for t in seen["tracks"]]
    absent = [n for n in args.get("tracks", []) if n not in names]
    if absent:
        raise bridge_error("invalid_params", f"No track named {absent}.", tracks=names)
    scope = Scope(
        frozenset(levels),
        view.parse_bars(args["bars"]) if "bars" in args else None,
        frozenset(args["tracks"]) if "tracks" in args else None,
    )
    spans = {t.name: [(r.start, r.end) for r in t.regions] for t in song.tracks}
    try:
        done = diff.diff(intent, seen, scope, spans)
    except ChordError as exc:
        raise bridge_error("invalid_params", str(exc)) from exc
    shown, cut = page(done["findings"], args.get("offset", 0), args.get("limit", DEFAULT_FINDINGS))
    return {
        "summary": done["summary"],
        "findings": shown,
        **({"truncated": cut} if cut else {}),
        "source": seen["source"],
    }

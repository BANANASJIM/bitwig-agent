"""A phrase given as a note clip: its notes, as clips.insert takes them, and its loop length, read once before any write."""

from __future__ import annotations

from typing import Any

from bitwig_agent.analysis_tree.execute import Host
from bitwig_agent.errors import bridge_error

ROLLED = ("chance", "velocitySpread", "repeat", "recurrence", "occurrence")


async def read_clip(host: Host, clip: dict[str, Any]) -> tuple[list[dict[str, Any]], float, list[str]]:
    """The notes inside the clip's loop, rebased to the loop start, the loop length in beats and what a reader should
    know about how they were read."""
    got = await host.call("notes.get", {"target": clip}, host.remaining_ms())
    loop = got.get("loop") or {}
    start, length = float(loop.get("start") or 0), float(loop.get("length") or 0)
    notes = [
        {**n, "beat": n["beat"] - start, "duration": min(n["duration"], start + length - n["beat"])} if length else n
        for n in got["notes"]
        if not length or start <= n["beat"] < start + length
    ]
    if not notes:
        raise bridge_error("no_notes", "The phrase clip has no notes inside its loop.")
    warnings = []
    if unread := got.get("unreadFields") or (["expressions"] if got.get("exact") is False else []):
        warnings.append(f"The clip's {', '.join(unread)} were not read: the phrase plays without them.")
    if got.get("complete") is False:
        warnings.append("The clip has more notes than one read returns: the phrase is cut.")
    if rolled := sorted({k for n in notes for k in ROLLED if n.get(k) is not None}):
        warnings.append(
            f"The phrase uses {', '.join(rolled)}, which Bitwig rolls per play: every track rolls its own, so the "
            "tracks do not play the same notes."
        )
    return notes, length, warnings

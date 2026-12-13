"""notes.get voice: the top or bottom note of each chord, selected from the notes the host read."""

from __future__ import annotations

from typing import Any

from bitwig_agent.protocol.clips import CHORD_TOLERANCE

PICK = {"top": max, "bottom": min}


def chords(notes: list[dict[str, Any]], tolerance: float) -> list[list[dict[str, Any]]]:
    """Notes by onset: a chord is every note starting within tolerance of its first."""
    groups: list[list[dict[str, Any]]] = []
    for note in sorted(notes, key=lambda n: (n["beat"], n["pitch"])):
        if groups and note["beat"] - groups[-1][0]["beat"] <= tolerance:
            groups[-1].append(note)
        else:
            groups.append([note])
    return groups


async def notes_get(client: Any, args: dict[str, Any], timeout_ms: int) -> dict[str, Any]:
    voice = args.pop("voice", None)
    tolerance = args.pop("chordTolerance", CHORD_TOLERANCE)
    result: dict[str, Any] = await client.call("notes.get", args, timeout_ms)
    if voice is None or "notes" not in result:
        return result
    groups = chords(result["notes"], tolerance)
    kept: list[dict[str, Any]] = []
    ties: list[dict[str, Any]] = []
    for group in groups:
        pitch = PICK[voice](note["pitch"] for note in group)
        same = [note for note in group if note["pitch"] == pitch]
        kept += same
        if len(same) > 1:
            ties.append({"pitch": pitch, "beats": [note["beat"] for note in same]})
    return {
        **result,
        "count": len(kept),
        "notes": kept,
        "voice": {"voice": voice, "chordTolerance": tolerance, "chords": len(groups), "ties": ties},
    }

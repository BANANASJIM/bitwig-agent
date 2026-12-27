"""song.view level 2: the written notes of each track, bar by bar, with where each one comes from.

A pure function of the song model. A note belongs to the bar it starts in and is placed by its beat from that bar's
start (0-based, as the note records are). Each note names its clip ref, the beat of its content (what notes.set
addresses), the loop pass it plays in and `alias` (None: unknown, Bitwig lists no pattern identity). Notes off the
1/64 beat grid are also listed exactly under `offGrid`. Past `max_notes` the result is cut at a bar line and says
which bars were left out.
"""

from __future__ import annotations

import math
from collections import defaultdict
from fractions import Fraction
from typing import Any

from bitwig_agent.core.text_cells import on_grid
from bitwig_agent.project_analysis.model import Note, Song, Track

GRID = Fraction(1, 64)
MAX_NOTES = 2000


def bar_of(song: Song, note: Note) -> int:
    return math.floor(song.bar_of(note.start) + 1e-9)


def record(song: Song, bar: int, note: Note) -> dict[str, Any]:
    out: dict[str, Any] = {
        "beat": note.start - song.meter.beat_of(bar),
        "pitch": note.pitch,
        "duration": note.duration,
        "velocity": note.velocity,
        "channel": note.channel,
        **{k: v for k, v in (("chance", note.chance), ("velocitySpread", note.velocity_spread)) if v is not None},
    }
    if note.origin:
        out |= {
            "clip": note.origin.clip,
            "contentBeat": note.origin.content_beat,
            "pass": note.origin.loop_pass,
            "alias": note.origin.alias,
        }
    return out


def track_notes(song: Song, track: Track, window: tuple[int, int] | None) -> dict[int, list[dict[str, Any]]]:
    by_bar: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for note in track.notes:  # already ordered by (start, channel, pitch)
        bar = bar_of(song, note)
        if window is None or window[0] <= bar <= window[1]:
            by_bar[bar].append(record(song, bar, note))
    return by_bar


def gap_matches_track(gap: dict[str, Any], track: Track) -> bool:
    clip_track_id = ((gap.get("clip") or {}).get("track") or {}).get("id")
    if clip_track_id is not None:
        return bool(clip_track_id == track.id)
    return bool(gap.get("track") == track.name)


def unreadable(
    track: Track, gaps: list[dict[str, Any]], song: Song, window: tuple[int, int] | None
) -> list[dict[str, Any]]:
    out = []
    for gap in gaps:
        first, last = math.floor(song.bar_of(gap["startBeat"]) + 1e-9), math.floor(song.bar_of(gap["endBeat"]) - 1e-9)
        if gap_matches_track(gap, track) and (window is None or (first <= window[1] and last >= window[0])):
            out.append({k: gap[k] for k in ("clip", "startBeat", "endBeat", "reason")})
    return out


def view(
    song: Song, wanted: set[str], window: tuple[int, int] | None, max_notes: int, gaps: list[dict[str, Any]]
) -> dict[str, Any]:
    """{notes: [{track, ref, mute?, bars: [{bar, notes}], unknown?}], offGrid, truncated?}"""
    per_track = [
        (t, track_notes(song, t, window), unreadable(t, gaps, song, window)) for t in song.tracks if t.name in wanted
    ]
    per_track = [(t, by_bar, lost) for t, by_bar, lost in per_track if by_bar or lost]
    counts: dict[int, int] = defaultdict(int)
    for _, by_bar, _ in per_track:
        for bar, rows in by_bar.items():
            counts[bar] += len(rows)
    kept, total, cut = 0, sum(counts.values()), None
    for bar in sorted(counts):
        if kept and kept + counts[bar] > max_notes:
            cut = bar
            break
        kept += counts[bar]
    tracks, off_grid = [], []
    for track, by_bar, lost in per_track:
        bars: list[dict[str, Any]] = [
            {"bar": bar, "notes": rows} for bar, rows in sorted(by_bar.items()) if cut is None or bar < cut
        ]
        for entry in bars:
            off_grid += [
                {"track": track.name, "bar": entry["bar"], "beat": n["beat"], "pitch": n["pitch"]}
                for n in entry["notes"]
                if not on_grid(Fraction(n["beat"]), GRID)
            ]
        tracks.append(
            {"track": track.name, "ref": track.ref, **({"mute": True} if track.mute else {}), "bars": bars}
            | ({"unknown": lost} if lost else {})
        )
    out: dict[str, Any] = {"notes": tracks, "offGrid": off_grid}
    if cut is not None:
        last = max(counts)
        out["truncated"] = {"shown": kept, "total": total, "nextBars": f"{cut}-{last}" if cut < last else str(cut)}
    return out

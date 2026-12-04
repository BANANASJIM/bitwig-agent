"""Where a bar's notes live in the clips: timeline beat to clip content beat, and who else an edit changes.

`notes.set` addresses a note by its beat in the clip's content, so a note that is not there yet is placed through the
clip's passes (play start, loop wrap): bar-relative beat 3 of a 6-beat loop that starts mid-bar is content beat 1, not
7. Bitwig lists no pattern identity, so an alias cannot be seen; clips with equal content might be aliases and an
edit to one might change the others, which is why such an edit is not suggested (unequal content is never an alias).
"""

from __future__ import annotations

import math
from typing import Any

from bitwig_agent.project_analysis.model import Region
from bitwig_agent.song.findings import EPS, Context

NO_CLIP = "no_clip"


class Placement:
    def __init__(self, c: Context) -> None:
        self.c = c
        self.regions: list[tuple[str, Region]] = [
            (track, r) for track, rows in c.clips.items() for r in rows if r.segments
        ]

    def region(self, track: str, ref: dict[str, Any]) -> Region | None:
        return next((r for t, r in self.regions if t == track and r.ref == ref), None)

    def covering(self, track: str, start: float, end: float) -> list[Region]:
        return [r for t, r in self.regions if t == track and r.start < end and r.end > start]

    def locate(self, track: str, beat: float, duration: float) -> tuple[Region, float] | str:
        """(the clip, the content beat) of a timeline beat, or why not: no_clip, overlapping_clips, crosses_pass_end."""
        found = [r for r in self.covering(track, beat, beat + EPS) if r.start <= beat]
        if not found:
            return NO_CLIP
        if len(found) > 1:
            return "overlapping_clips"
        region = found[0]
        for offset, content_start, content_end in region.segments:
            start = region.start + offset
            end = start + content_end - content_start
            if start <= beat < end:
                return (region, beat - start + content_start) if beat + duration <= end + EPS else "crosses_pass_end"
        return NO_CLIP  # pragma: no cover - the passes cover the whole clip

    def room(self, region: Region, note: dict[str, Any]) -> float:
        """The beats from the note's content beat to the end of the pass it plays in (a note is cut there)."""
        return float(region.segments[note["pass"]][2] - note["contentBeat"])

    def bars(self, region: Region, content: float) -> list[int]:
        """The song bars where the clip's content beat sounds (every loop pass that plays it)."""
        out = set()
        for offset, content_start, content_end in region.segments:
            if content_start <= content < content_end:
                at = region.start + offset + content - content_start
                out.add(math.floor((at - self.c.origin) / self.c.beats_per_bar + EPS) + 1)
        return sorted(out)

    def twins(self, region: Region) -> list[dict[str, Any]]:
        """The refs of the other clips whose content equals this clip's: possible aliases."""
        if region.content is None:
            return []
        return [r.ref for _, r in self.regions if r.content == region.content and r.ref != region.ref and r.ref]

"""What one audition plays: the timeline of the phrase and the key sweep, each item's notes and the spans measured."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from bitwig_agent.protocol.presets import (
    SCAN_DURATION,
    SCAN_GAP,
    SCAN_HIGH,
    SCAN_LOW,
    SCAN_STEP,
    SCAN_VELOCITY,
    TAIL_CEILING_BEATS,
    AuditionScan,
)

DRUM_MACHINE = "Drum Machine"
INSTRUMENT = "instrument"
NOTE_EFFECT = "note-effect"
CLIP_NAME = "Audition"
TRACK_NAME = "Audition"
PADS, RANGE = "pads", "range"


@dataclass(frozen=True)
class Scan:
    low: int
    high: int
    step: int
    duration: float
    gap: float
    velocity: int

    @property
    def stride(self) -> float:
        return self.duration + self.gap

    def keys(self) -> list[int]:
        return list(range(self.low, self.high + 1, self.step))


def resolve_scan(given: dict[str, Any] | bool | None) -> Scan | None:
    """The sweep with the defaults filled in; None when the call turned it off."""
    if given is False:
        return None
    chosen = AuditionScan.model_validate(given or {})
    return Scan(
        low=SCAN_LOW if chosen.low is None else chosen.low,
        high=SCAN_HIGH if chosen.high is None else chosen.high,
        step=SCAN_STEP if chosen.step is None else chosen.step,
        duration=SCAN_DURATION if chosen.duration is None else chosen.duration,
        gap=SCAN_GAP if chosen.gap is None else chosen.gap,
        velocity=SCAN_VELOCITY if chosen.velocity is None else chosen.velocity,
    )


@dataclass(frozen=True)
class Timeline:
    """Beats of the render: pre-roll, phrase, then the sweep, then the tail. Every track shares the phrase."""

    bar: float
    pre_roll: float
    phrase_notes: list[dict[str, Any]]
    phrase_end: float
    scan: Scan | None
    tail: float


def timeline(args: dict[str, Any], bar: float, phrase_beats: float = 0.0) -> Timeline:
    """phrase_beats: the exact loop length of a phrase that is a clip; a phrase of notes is padded to whole bars."""
    pre_roll = float(args.get("preRollBeats", bar))
    phrase = args.get("phrase", [])
    length = phrase_beats or math.ceil(max((n["beat"] + n["duration"] for n in phrase), default=0) / bar) * bar
    return Timeline(
        bar=bar,
        pre_roll=pre_roll,
        phrase_notes=[{**n, "beat": n["beat"] + pre_roll} for n in phrase],
        phrase_end=pre_roll + length,
        scan=resolve_scan(args.get("scan")),
        tail=float(args.get("tailBeats", TAIL_CEILING_BEATS)),
    )


@dataclass(frozen=True)
class ItemPlan:
    """One track's notes, each sweep note's window and the spans (beats) measured: noise floor, loudness, sweep, tail."""

    notes: list[dict[str, Any]]
    windows: list[dict[str, Any]]
    floor: tuple[float, float] | None
    source: str | None
    scan_velocity: int | None
    scan_duration: float | None
    phrase: tuple[float, float] | None
    scan_span: tuple[float, float] | None
    end: float
    clip_length: float
    origin: float = 0.0


def clip_request(track: dict[str, Any], item: ItemPlan) -> dict[str, Any]:
    """The clips.insert arguments that put an item's notes on its track, the clip starting at the item's origin."""
    return {
        "to": {"track": track, "start": item.origin},
        "name": CLIP_NAME,
        "length": item.clip_length,
        "notes": item.notes,
    }


def item_plan(line: Timeline, pads: list[int], origin: float = 0.0) -> ItemPlan:
    """The plan of a track whose Drum Machine has these pads (none: the key range is swept). Notes are relative to the
    clip, which starts at origin; every measured span is on the render's own beats."""
    scan = line.scan
    keys = pads or (scan.keys() if scan else [])
    scan_notes = (
        [
            {
                "beat": line.phrase_end + i * scan.stride,
                "pitch": key,
                "velocity": scan.velocity,
                "duration": scan.duration,
            }
            for i, key in enumerate(keys)
        ]
        if scan
        else []
    )
    scan_end = line.phrase_end + len(scan_notes) * scan.stride if scan and scan_notes else None
    end = scan_end if scan_end is not None else line.phrase_end
    has_phrase = bool(line.phrase_notes)
    scan_span = (line.phrase_end, scan_end) if scan_end is not None else None
    phrase = (line.pre_roll, line.phrase_end) if has_phrase else None
    return ItemPlan(
        notes=[*line.phrase_notes, *scan_notes],
        windows=[
            {
                "key": n["pitch"],
                "start": origin + n["beat"],
                "note_end": origin + n["beat"] + scan.duration,
                "end": origin + n["beat"] + scan.stride,
            }
            for n in scan_notes
        ]
        if scan
        else [],
        floor=(origin, origin + line.pre_roll) if line.pre_roll > 0 else None,
        source=(PADS if pads else RANGE) if scan_notes else None,
        scan_velocity=scan.velocity if scan and scan_notes else None,
        scan_duration=scan.duration if scan and scan_notes else None,
        phrase=shifted(phrase, origin),
        scan_span=shifted(scan_span, origin),
        end=origin + end,
        clip_length=max(math.ceil(end / line.bar) * line.bar, line.bar),
        origin=origin,
    )


def shifted(span: tuple[float, float] | None, origin: float) -> tuple[float, float] | None:
    return None if span is None else (origin + span[0], origin + span[1])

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
    AuditionScan,
)

DRUM_MACHINE = "Drum Machine"
INSTRUMENT = "instrument"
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


def timeline(args: dict[str, Any], bar: float) -> Timeline:
    pre_roll = float(args.get("preRollBeats", bar))
    phrase = args.get("phrase", [])
    length = math.ceil(max((n["beat"] + n["duration"] for n in phrase), default=0) / bar) * bar
    return Timeline(
        bar=bar,
        pre_roll=pre_roll,
        phrase_notes=[{**n, "beat": n["beat"] + pre_roll} for n in phrase],
        phrase_end=pre_roll + length,
        scan=resolve_scan(args.get("scan")),
        tail=float(args.get("tailBeats", bar)),
    )


@dataclass(frozen=True)
class ItemPlan:
    """One track's notes, the hits the sweep expects and the spans (beats) measured: loudness, sweep and tail."""

    notes: list[dict[str, Any]]
    hits: list[dict[str, Any]]
    source: str | None
    scan_velocity: int | None
    scan_duration: float | None
    loudness: tuple[float, float]
    scan_span: tuple[float, float] | None
    end: float
    clip_length: float


def item_plan(line: Timeline, pads: list[int]) -> ItemPlan:
    """The plan of a track whose Drum Machine has these pads (none: the key range is swept)."""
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
    loudness = (line.pre_roll, line.phrase_end) if has_phrase else scan_span or (line.pre_roll, line.phrase_end)
    return ItemPlan(
        notes=[*line.phrase_notes, *scan_notes],
        hits=[{"beat": n["beat"], "key": n["pitch"], "velocity": n["velocity"]} for n in scan_notes],
        source=(PADS if pads else RANGE) if scan_notes else None,
        scan_velocity=scan.velocity if scan and scan_notes else None,
        scan_duration=scan.duration if scan and scan_notes else None,
        loudness=loudness,
        scan_span=scan_span,
        end=end,
        clip_length=max(math.ceil(end / line.bar) * line.bar, line.bar),
    )

"""The beats of a grid (multiples of a step, from beat 0) inside a clip, as sample indices of the whole file."""

from __future__ import annotations

import math

from bitwig_agent.audio.spans import Clip

EPSILON = 1e-9  # beats: absorbs the float error of seconds -> beats -> seconds at a clip edge


def grid_beats(clip: Clip, step_beats: float) -> list[float]:
    """Every beat that is a multiple of step_beats and whose sample lies in [clip.start, clip.end)."""
    tempo, rate = clip.tempo, clip.rate
    assert tempo is not None  # the schema requires bpm or tempoChanges wherever a beat grid is read
    first = math.ceil(tempo.beat(clip.start / rate) / step_beats - EPSILON)
    last = math.floor(tempo.beat(clip.end / rate) / step_beats + EPSILON)
    beats = (k * step_beats for k in range(first, last + 1))
    return [b for b in beats if clip.start <= round(tempo.seconds(b) * rate) < clip.end]


def grid_samples(clip: Clip, step_beats: float) -> list[int]:
    """Sample index in the analyzed signal of every beat that is a multiple of step_beats and lies in [clip.start, clip.end)."""
    tempo = clip.tempo
    assert tempo is not None  # the schema requires bpm or tempoChanges wherever a beat grid is read
    return [round(tempo.seconds(b) * clip.rate) for b in grid_beats(clip, step_beats)]

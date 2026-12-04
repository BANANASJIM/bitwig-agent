"""The beats of a grid (multiples of a step, from beat 0) inside a clip, as sample indices of the whole file."""

from __future__ import annotations

import math

from bitwig_agent.audio.spans import Clip

EPSILON = 1e-9  # beats: absorbs the float error of seconds -> beats -> seconds at a clip edge


def grid_samples(clip: Clip, step_beats: float) -> list[int]:
    """Sample index in the analyzed signal of every beat that is a multiple of step_beats and lies in [clip.start, clip.end)."""
    tempo, rate = clip.tempo, clip.rate
    assert tempo is not None  # the schema requires bpm wherever a beat grid is read
    first = math.ceil(tempo.beat(clip.start / rate) / step_beats - EPSILON)
    last = math.floor(tempo.beat(clip.end / rate) / step_beats + EPSILON)
    samples = (round(tempo.seconds(k * step_beats) * rate) for k in range(first, last + 1))
    return [s for s in samples if clip.start <= s < clip.end]

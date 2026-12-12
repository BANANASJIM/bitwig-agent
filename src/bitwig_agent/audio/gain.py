"""Quieter and shorter copies of rendered stems: the optional audio extra (numpy, soundfile) loads with this module."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import soundfile as sf


def attenuate(source: Path, gain_db: float, target: Path) -> None:
    """Write source scaled by gain_db to target as FLAC 24-bit."""
    samples, rate = sf.read(source, always_2d=True, dtype="float64")
    sf.write(target, samples * np.float64(10 ** (gain_db / 20)), rate, format="FLAC", subtype="PCM_24")


def trim(source: Path, seconds: float | None, target: Path) -> None:
    """Write the first seconds of source (all of it when None) to target as FLAC 24-bit."""
    samples, rate = sf.read(source, always_2d=True, dtype="float64")
    kept = samples if seconds is None else samples[: max(1, round(seconds * rate))]
    sf.write(target, kept, rate, format="FLAC", subtype="PCM_24")

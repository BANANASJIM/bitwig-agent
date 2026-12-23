"""Quieter and shorter copies of rendered stems: the optional audio extra (numpy, soundfile) loads with this module."""

from __future__ import annotations

import contextlib
import math
import os
import tempfile
from pathlib import Path

import numpy as np
import soundfile as sf
from numpy.typing import NDArray

FORMATS = {".flac": ("FLAC", "PCM_24"), ".wav": ("WAV", "PCM_24")}


def _format_for(target: Path) -> tuple[str, str]:
    spec = FORMATS.get(target.suffix.lower())
    if spec is None:
        raise ValueError(f"unsupported output format for {target.name!r}; expected .flac or .wav")
    return spec


def _write_atomic(target: Path, samples: NDArray[np.float64], rate: int, fmt: str, subtype: str) -> None:
    fd, raw_tmp = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.", suffix=target.suffix)
    os.close(fd)
    tmp_path = Path(raw_tmp)
    try:
        sf.write(tmp_path, samples, rate, format=fmt, subtype=subtype)
        os.replace(tmp_path, target)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp_path.unlink(missing_ok=True)
        raise


def attenuate(source: Path, gain_db: float, target: Path) -> None:
    """Write source scaled by gain_db to target as 24-bit FLAC or WAV."""
    if isinstance(gain_db, bool) or not math.isfinite(gain_db):
        raise ValueError(f"gain_db must be finite, got {gain_db!r}")
    fmt, subtype = _format_for(target)
    samples, rate = sf.read(source, always_2d=True, dtype="float64")
    _write_atomic(target, samples * np.float64(10 ** (gain_db / 20)), rate, fmt, subtype)


def trim(source: Path, seconds: float | None, target: Path) -> None:
    """Write the first seconds of source (all of it when None) to target as 24-bit FLAC or WAV."""
    if seconds is not None and (isinstance(seconds, bool) or not math.isfinite(seconds) or seconds <= 0):
        raise ValueError(f"seconds must be positive and finite, got {seconds!r}")
    fmt, subtype = _format_for(target)
    samples, rate = sf.read(source, always_2d=True, dtype="float64")
    kept = samples if seconds is None else samples[: max(1, round(seconds * rate))]
    _write_atomic(target, kept, rate, fmt, subtype)

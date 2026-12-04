"""Decoding an audio file and deriving the analyzed signal: the first layer of audio.analyze.

numpy and soundfile are the optional [audio] extra; the caller imports this module only on first use.
"""

from __future__ import annotations

import io
import os
from dataclasses import dataclass
from typing import Literal

import numpy as np
import soundfile as sf
from numpy.typing import NDArray

Signal = NDArray[np.float64]
Channel = Literal["mid", "left", "right", "side"]

MAX_BYTES = 256 * 1024 * 1024
MIN_SAMPLE_RATE = 8000
HEADER_BYTES = 65536  # a WAV's data chunk header lies well within this
STREAMED_SIZE = b"\xff\xff\xff\xff"


class WavError(ValueError):
    pass


def _streamed_wav(path: str) -> io.BytesIO | None:
    """pw-record/parec can leave data size 0 in a WAV header they never finalized. libsndfile reads such a file as
    empty but reads 0xFFFFFFFF as "to the end of the file": for that file only, a copy with the second size."""
    with open(path, "rb") as handle:
        head = handle.read(HEADER_BYTES)
        if head[:4] != b"RIFF" or head[8:12] != b"WAVE":
            return None
        pos = 12
        while pos + 8 <= len(head):
            size = int.from_bytes(head[pos + 4 : pos + 8], "little")
            if head[pos : pos + 4] == b"data":
                if size:
                    return None
                handle.seek(0)
                data = bytearray(handle.read())
                data[pos + 4 : pos + 8] = STREAMED_SIZE
                return io.BytesIO(data)
            pos += 8 + size + (size & 1)
    return None


def rms(x: Signal) -> float:
    """Root mean square of x; 0 for an empty signal."""
    return float(np.sqrt(np.mean(x * x))) if len(x) else 0.0


@dataclass(frozen=True)
class Source:
    """A decoded file: every channel as floats in -1..1."""

    path: str
    rate: int
    channels: list[Signal]

    @property
    def frames(self) -> int:
        return len(self.channels[0])

    def signal(self, channel: Channel) -> Signal:
        """left = channel 0, right = channel 1 (channel 0 of a mono file), mid = (L+R)/2, side = (L-R)/2."""
        left = self.channels[0]
        right = self.channels[1] if len(self.channels) > 1 else left
        if channel == "left":
            return left
        if channel == "right":
            return right
        return (left + right) / 2 if channel == "mid" else (left - right) / 2


def load(path: str) -> Source:
    """Decode every format libsndfile reads (WAV, RF64, FLAC, ...); tolerates streamed headers."""
    try:
        if os.path.getsize(path) > MAX_BYTES:
            raise WavError("Audio file exceeds 256 MiB")
        stream = _streamed_wav(path) or path
    except OSError as exc:
        raise WavError(f"Cannot read {path}: {exc.strerror}") from exc
    try:
        samples, rate = sf.read(stream, dtype="float64", always_2d=True)
    except sf.SoundFileError as exc:
        raise WavError(f"Cannot decode {path}: {exc}") from exc
    if not np.isfinite(samples).all():
        raise WavError(f"{path} holds NaN or infinite samples")
    if rate < MIN_SAMPLE_RATE:
        raise WavError("Unsupported sample rate")
    return Source(path, rate, [np.ascontiguousarray(samples[:, c]) for c in range(samples.shape[1])])

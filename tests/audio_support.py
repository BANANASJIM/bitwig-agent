"""Shared support for the audio.analyze tests: synthetic signals, writing them to a file and running the call."""

import asyncio
import math
from pathlib import Path

import numpy as np
import soundfile as sf

from bitwig_agent.audio import pipewire
from bitwig_agent.protocol import validate_call

RATE = 48000
BPM = 120.0  # two beats per second
V3 = Path.home() / "Dev/bitwig-hosts/showcase/kawaii-bass-v3/kawaii-bass-v3.wav"


def tone(seconds, db=-6.0, hz=997.0, rate=RATE):
    t = np.arange(int(seconds * rate)) / rate
    return 10 ** (db / 20) * np.sin(2 * math.pi * hz * t)


def write(path, *channels, rate=RATE):
    sf.write(path, np.stack(channels, axis=1), rate, subtype="FLOAT")
    return path


def run(path, **args):
    params, _ = validate_call("audio.analyze", {"path": str(path), **args})
    return asyncio.run(pipewire.analyze(params))


def steps(*levels, seconds=2.0):
    """A 997 Hz tone whose level changes every `seconds` (one 4-beat bar at 120 bpm)."""
    return np.concatenate([tone(seconds, db) for db in levels])

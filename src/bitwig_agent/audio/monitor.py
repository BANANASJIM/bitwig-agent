"""Monitoring simulation: what an arrangement keeps on a narrow-band or mono playback device.

Order of operations: mono fold, then the high-pass and low-pass (causal Butterworth, scipy sosfilt), then loudness
measurement and matching by the caller, then the output gain. No speaker impulse response is modelled.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from typing import Any

import numpy as np
from scipy import signal

from bitwig_agent.audio.source import Signal, Source
from bitwig_agent.errors import bridge_error
from bitwig_agent.protocol.monitor import DEFAULT_ORDER, PRESETS, Preset

NYQUIST_MARGIN = 0.99
NOTE = "Simulated condition: conclusions hold for this band and fold only, not for a real device."
DUAL_MONO = (
    "channel=stereo writes the folded signal on 2 identical channels, which measures 3.01 LU louder than one channel; "
    "use channel=mid for a one-channel comparison"
)
ONE_CHANNEL = "one channel"


def resolve(args: Mapping[str, Any]) -> Preset | None:
    """The effective settings of args["monitor"]: the preset's numbers with the explicitly given fields on top."""
    given = args.get("monitor")
    if given is None:
        return None
    base = PRESETS[given["preset"]] if "preset" in given else Preset(None, None, DEFAULT_ORDER, False, 0.0)
    return base._replace(**{k: v for k, v in given.items() if k != "preset"})


def check(monitor: Preset, rate: int) -> None:
    limit = rate / 2 * NYQUIST_MARGIN
    for cutoff in (monitor.highpassHz, monitor.lowpassHz):
        if cutoff is not None and cutoff >= limit:
            raise bridge_error(
                "invalid_params",
                f"monitor cutoff {cutoff:g} Hz must be below {limit:g} Hz "
                f"(sample rate {rate} Hz, Nyquist {rate / 2:g} Hz, implementation limit {NYQUIST_MARGIN} x Nyquist)",
            )
    if monitor.highpassHz is not None and monitor.lowpassHz is not None and monitor.highpassHz >= monitor.lowpassHz:
        raise bridge_error("invalid_params", "monitor highpassHz must be below lowpassHz")


def _filter(x: Signal, monitor: Preset, rate: int) -> Signal:
    for kind, cutoff in (("highpass", monitor.highpassHz), ("lowpass", monitor.lowpassHz)):
        if cutoff is not None:
            x = signal.sosfilt(signal.butter(monitor.order, cutoff, kind, fs=rate, output="sos"), x)
    return np.asarray(x, dtype=np.float64)


def apply(channels: list[Signal], monitor: Preset, rate: int) -> list[Signal]:
    """The channels after the mono fold and the filters (the output gain is the caller's, after loudness matching)."""
    check(monitor, rate)
    if monitor.mono:
        channels = [np.mean(channels, axis=0)]
    return [_filter(c, monitor, rate) for c in channels]


def monitored(source: Source, monitor: Preset) -> Source:
    return replace(source, channels=apply(source.channels, monitor, source.rate))


def layout(monitor: Preset, written: int, duplicated: bool = False) -> str:
    """The output layout text for `written` channels; duplicated: the mono fold was copied onto two channels."""
    if duplicated and monitor.mono:
        return DUAL_MONO
    return ONE_CHANNEL if written == 1 else f"{written} channels"


def describe(monitor: Preset, channels: int, layout: str) -> dict[str, Any]:
    """The effective numbers, as echoed in a result: channels is how many source channels the fold averages."""
    return {
        "simulated": True,
        **monitor._asdict(),
        "nominalSlopeDbPerOctave": 6 * monitor.order,
        "filter": "Butterworth, causal; highpassHz and lowpassHz are each filter stage's -3 dB point; "
        "the slope is the nominal asymptotic one",
        "operations": [
            f"mono fold: mean of the {channels} source channels" if monitor.mono else "no mono fold",
            "filters",
            "loudness measurement and match (ab)",
            "gainDb",
        ],
        "outputLayout": layout,
        "note": NOTE,
    }

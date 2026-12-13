"""The monitoring simulation of audio.excerpt and audio.ab: its argument and the one table of presets."""

from __future__ import annotations

from typing import Annotated, Literal, NamedTuple, Self

from pydantic import Field, model_validator

from bitwig_agent.protocol.base import StrictModel, omitted

DEFAULT_ORDER = 2
MAX_ORDER = 8
MAX_HZ = 24000


class Preset(NamedTuple):
    """A rough band of one kind of playback device; a Butterworth band from highpassHz to lowpassHz (None: open)."""

    highpassHz: float | None
    lowpassHz: float | None
    order: int
    mono: bool
    gainDb: float


# Band-limit test conditions loosely inspired by consumer devices, not measurements of any device; the effective
# numbers are echoed in every result.
PRESETS: dict[str, Preset] = {
    "phone": Preset(350, 8000, 2, True, 0.0),
    "laptop": Preset(180, 16000, 2, False, 0.0),
    "small_speaker": Preset(110, 14000, 2, True, 0.0),
}
Hz = Annotated[float, Field(gt=0, lt=MAX_HZ)]


class MonitorArgs(StrictModel):
    """Fields given here replace the preset's; the rest come from the preset, else the defaults."""

    preset: Literal[tuple(PRESETS)] = omitted(  # type: ignore[valid-type]
        description="A device approximation (its numbers are echoed in the result): " + ", ".join(PRESETS) + "."
    )
    highpassHz: Hz = omitted(description="High-pass cutoff in Hz (the filter stage's -3 dB point).")
    lowpassHz: Hz = omitted(description="Low-pass cutoff in Hz (the filter stage's -3 dB point).")
    order: Annotated[int, Field(ge=1, le=MAX_ORDER)] = omitted(
        description=f"Butterworth order of each filter (nominal asymptotic slope 6 dB per octave per order) (default {DEFAULT_ORDER})."
    )
    mono: bool = omitted(
        description="Fold to one channel, the mean of all source channels ((L+R)/2 for stereo), before the filters (false overrides a preset). excerpt channel=stereo then writes it on 2 identical channels (3.01 LU louder than one channel; use channel=mid for one channel); ab writes one channel."
    )
    gainDb: Annotated[float, Field(ge=-60, le=24)] = omitted(
        description="Output gain in dB after filtering, applied to the whole output after any loudness match (default 0)."
    )

    @model_validator(mode="after")
    def validate_monitor(self) -> Self:
        if not self.model_fields_set:
            raise ValueError("give a preset or at least one of highpassHz, lowpassHz, order, mono, gainDb")
        if self.highpassHz is not None and self.lowpassHz is not None and self.highpassHz >= self.lowpassHz:
            raise ValueError("highpassHz must be below lowpassHz")
        return self

"""Value convention: a write takes the bare `value` a read returned, or {display} / {label}."""

from __future__ import annotations

from typing import Self

from pydantic import model_validator

from bitwig_agent.protocol.base import Nonempty, StrictModel, UnitValue


class Display(StrictModel):
    """A value as the host displays it ("-6 dB", "800 Hz"), resolved by the host; text displays are unsupported_unit."""

    display: Nonempty


class Label(StrictModel):
    """An enum option by label, only where the label differs from the option value."""

    label: Nonempty


Normalized = UnitValue | Display
"""A host parameter (volume, pan, send, device or Remote Control parameter): normalized 0..1 or its display."""


class Expect(StrictModel):
    """Optional value compare-and-set: bare values only, keyed like the write; a mismatch is stale/target_changed."""

    @model_validator(mode="after")
    def validate_nonempty(self) -> Self:
        if not self.model_fields_set:
            raise ValueError("expect names at least one field")
        return self

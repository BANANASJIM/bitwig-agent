"""Section and span arguments shared by every analysis tool (audio.analyze; project analysis)."""

from __future__ import annotations

from typing import Annotated, Self

from pydantic import Field, model_validator

from bitwig_agent.protocol.base import StatusArgs, StrictModel, omitted

Beat = Annotated[float, Field(ge=-65536, le=65536)]
Seconds = Annotated[float, Field(ge=0, le=3600)]
SPAN_BOUNDS = ("startBeat", "endBeat", "startSeconds", "endSeconds")


def check_bounds(model: StrictModel, label: str) -> None:
    """At most one form of each bound; a span with both bounds in one unit must end after it starts."""
    for side in ("start", "end"):
        if getattr(model, f"{side}Beat") is not None and getattr(model, f"{side}Seconds") is not None:
            raise ValueError(f"{label}: give {side}Beat or {side}Seconds, not both")
    for unit in ("Beat", "Seconds"):
        start, end = getattr(model, f"start{unit}"), getattr(model, f"end{unit}")
        if start is not None and end is not None and end <= start:
            raise ValueError(f"{label}: end{unit} must be after start{unit}")


class AnalysisSection(StrictModel):
    name: Annotated[str, Field(min_length=1, max_length=64)]
    startBeat: Beat = omitted()
    endBeat: Beat = omitted()
    startSeconds: Seconds = omitted()
    endSeconds: Seconds = omitted()

    @model_validator(mode="after")
    def validate_bounds(self) -> Self:
        check_bounds(self, f"section {self.name!r}")
        if (self.startBeat is None and self.startSeconds is None) or (self.endBeat is None and self.endSeconds is None):
            raise ValueError(f"section {self.name!r} needs a start (startBeat or startSeconds) and an end")
        return self


SECTIONS_FIELD = Annotated[list[AnalysisSection], Field(min_length=1, max_length=128)]


class SpanArgs(StatusArgs):
    """One span (start*/end*) or sections[]; subclasses add how beats map to seconds and say what their result
    holds per section (redeclare sections with their own description)."""

    sections: SECTIONS_FIELD = omitted(
        description="Named sections [{name, startBeat|startSeconds, endBeat|endSeconds}]; a section past either end of the input is clamped to it (startClamped/endClamped), one outside it is refused."
    )
    startBeat: Beat = omitted(description="Analyze from this beat (see offsetBeats).")
    endBeat: Beat = omitted(description="Analyze up to this beat.")
    startSeconds: Seconds = omitted(description="Analyze from this time (seconds from the start).")
    endSeconds: Seconds = omitted(
        description="Analyze up to this time; an end past the input is clamped to it (endClamped)."
    )
    offsetBeats: Beat = omitted(
        description="The beat at second 0 (default 0; -4 = one 4/4 bar of lead-in before beat 0). Shifts every beat given or reported."
    )

    @model_validator(mode="after")
    def validate_span(self) -> Self:
        check_bounds(self, "span")
        if self.sections is not None and self.given_bounds():
            raise ValueError("sections replaces startBeat/endBeat/startSeconds/endSeconds")
        return self

    def given_bounds(self) -> list[str]:
        return [name for name in SPAN_BOUNDS if getattr(self, name) is not None]

    def uses_beats(self) -> bool:
        ends = [b for s in self.sections or () for b in (s.startBeat, s.endBeat)]
        return any(b is not None for b in (self.startBeat, self.endBeat, self.offsetBeats, *ends))

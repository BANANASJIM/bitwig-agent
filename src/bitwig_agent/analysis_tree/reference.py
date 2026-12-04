"""Reference ranges as data: schema v1, the importer for external summaries and the emitter from finished runs.

A reference holds, per level ("mix", "group:drums", "cat:kick", ...), one range per metric field ("loudness.plrLu"):
{min, max, median, p10?, p90?, n}. Nothing here knows a genre; a genre is a file.
"""

from __future__ import annotations

import json
import math
import statistics
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Annotated, Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

VERSION = 1
Number = Annotated[float, Field(allow_inf_nan=False)]


class Stat(BaseModel):
    """The range of one field over the sources a reference was built from."""

    model_config = ConfigDict(extra="forbid")

    min: Number
    max: Number
    median: Number
    n: Annotated[int, Field(ge=1)]
    p10: Number | None = None
    p90: Number | None = None

    @model_validator(mode="after")
    def ordered(self) -> Self:
        inside = [v for v in (self.p10, self.p90) if v is not None]
        if not self.min <= self.median <= self.max or any(not self.min <= v <= self.max for v in inside):
            raise ValueError("a range needs min <= median <= max, with p10 and p90 inside them")
        if self.p10 is not None and self.p90 is not None and self.p10 > self.p90:
            raise ValueError("p10 must not exceed p90")
        return self


class Source(BaseModel):
    """Where the numbers come from: external (imported), runs (emitted from finished runs) or request (inline)."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["external", "runs", "request"]
    label: Annotated[str, Field(min_length=1, max_length=256)]


class Reference(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: Literal[1] = 1
    source: Source
    levels: dict[str, dict[str, Stat]]

    def level(self, name: str) -> dict[str, Stat]:
        if name not in self.levels:
            raise ValueError(f"the reference has no level {name!r}; it has {sorted(self.levels)}")
        return self.levels[name]


def parse(text: str) -> Reference:
    try:
        return Reference.model_validate_json(text)
    except ValidationError as exc:
        raise ValueError(f"not a version {VERSION} reference: {exc}") from exc


def load(path: str) -> Reference:
    return parse(Path(path).read_text(encoding="utf-8"))


def dump(reference: Reference) -> str:
    return json.dumps(reference.model_dump(exclude_none=True), indent=1) + "\n"


def _is_stat(node: Any) -> bool:
    return (
        isinstance(node, Mapping)
        and all(
            isinstance(node.get(k), int | float) and not isinstance(node.get(k), bool) for k in ("min", "max", "median")
        )
        and isinstance(node.get("n"), int)
    )


def _stats(node: Mapping[str, Any], prefix: str, aliases: Mapping[str, str]) -> dict[str, Stat]:
    found: dict[str, Stat] = {}
    for key, child in node.items():
        path = f"{prefix}.{key}" if prefix else key
        if _is_stat(child):
            found[aliases.get(path, path)] = Stat(**{k: child[k] for k in ("min", "max", "median", "n")})
        elif isinstance(child, Mapping):
            found.update(_stats(child, path, aliases))
    return found


def import_summary(
    summary: Mapping[str, Any], *, label: str, level: str = "mix", aliases: Mapping[str, str] | None = None
) -> Reference:
    """One external summary as a reference level. Every {min, max, median, n} object at any depth is a range,
    named by its dotted path, or by `aliases[path]` where the summary's name differs from the metric field's."""
    stats = _stats(summary, "", aliases or {})
    if not stats:
        raise ValueError("the summary holds no {min, max, median, n} range")
    return Reference(source=Source(kind="external", label=label), levels={level: stats})


def stat_of(values: Sequence[float]) -> Stat:
    ordered = sorted(values)
    p10, p90 = (
        (min(max(statistics.quantiles(ordered, n=10, method="inclusive")[i], ordered[0]), ordered[-1]) for i in (0, 8))
        if len(ordered) > 1
        else (None, None)
    )  # interpolation can land an ulp outside two equal values; a percentile never leaves min..max
    return Stat(min=ordered[0], max=ordered[-1], median=statistics.median(ordered), n=len(ordered), p10=p10, p90=p90)


def emit(runs: Sequence[Mapping[str, Mapping[str, float | None]]], *, label: str) -> Reference:
    """A reference from finished runs, each {level: {field: value}}: the range of every field over the runs that
    measured it (a missing or non-finite value is skipped)."""
    collected: dict[str, dict[str, list[float]]] = {}
    for run in runs:
        for level, fields in run.items():
            for name, value in fields.items():
                if isinstance(value, int | float) and not isinstance(value, bool) and math.isfinite(value):
                    collected.setdefault(level, {}).setdefault(name, []).append(float(value))
    if not collected:
        raise ValueError("the runs hold no measured value to build a reference from")
    levels = {level: {name: stat_of(vs) for name, vs in fields.items()} for level, fields in collected.items()}
    return Reference(source=Source(kind="runs", label=label), levels=levels)


def from_targets(targets: Mapping[str, Mapping[str, float]], *, level: str) -> Reference:
    """Inline {field: {min, max}} ranges of one request; the median is their midpoint."""
    stats = {
        name: Stat(min=t["min"], max=t["max"], median=(t["min"] + t["max"]) / 2, n=1) for name, t in targets.items()
    }
    return Reference(source=Source(kind="request", label="request"), levels={level: stats})

"""Metric protocol, the one registry and the result envelope."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

Fields = dict[str, Any]


@dataclass(frozen=True)
class Metric:
    """A pure measurement: compute(input, params) -> result fields. inputs names what it needs (e.g. "audio",
    "notes"); method is its provenance (the standard or algorithm, cited); shared lists fields that are the same in
    every section and are stated once."""

    name: str
    inputs: tuple[str, ...]
    method: str
    compute: Callable[[Any, Mapping[str, Any]], Fields]
    units: Mapping[str, str] = field(default_factory=dict)
    shared: tuple[str, ...] = ()


class Registry:
    def __init__(self) -> None:
        self._metrics: dict[str, Metric] = {}

    def register(self, metric: Metric) -> Metric:
        if metric.name in self._metrics:
            raise ValueError(f"metric {metric.name} is already registered")
        self._metrics[metric.name] = metric
        return metric

    def __getitem__(self, name: str) -> Metric:
        return self._metrics[name]

    def __iter__(self) -> Iterator[str]:
        return iter(self._metrics)


REGISTRY = Registry()


def envelope(base: Fields, metric: Metric, spans: Sequence[Fields], sectioned: bool) -> Fields:
    """base, provenance and units, then the one span's fields at the top level, or sections[] with the metric's
    shared fields lifted out of every section."""
    out: Fields = {
        **base,
        "provenance": {"metric": metric.name, "inputs": list(metric.inputs), "method": metric.method},
    }
    if metric.units:
        out["units"] = dict(metric.units)
    if not sectioned:
        return {**out, **spans[0]}
    rows = [dict(row) for row in spans]
    for name in metric.shared:
        if name in rows[0]:
            out[name] = rows[0][name]
            for row in rows:
                row.pop(name, None)
    return {**out, "sections": rows}

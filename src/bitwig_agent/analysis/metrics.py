"""Metric protocol, the one registry, evaluation over sections and the result envelope."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from importlib.util import find_spec
from typing import Any, Literal

from bitwig_agent.analysis.sections import Section

Fields = dict[str, Any]
Scope = Literal["span", "whole"]
EXTRAS = {
    "audio": ("numpy", "scipy", "soundfile"),
    "analysis": ("music21",),
}  # optional extra -> the modules it installs


@dataclass(frozen=True)
class Whole:
    """The input of a whole-scope metric: the unsliced input and every requested section."""

    data: Any
    sections: Sequence[Section]


@dataclass(frozen=True)
class Metric:
    """A pure measurement: compute(input, params) -> result fields.

    inputs names what it needs (e.g. "audio", "notes"); method is its provenance (the standard or algorithm, cited);
    units maps result fields to units; resolution maps result fields to the smallest step the metric reports (its
    rounding), the least change worth calling a change; shared lists fields that are the same in every section and are stated once.
    scope "span" computes once per section; "whole" computes once on Whole(input, sections) and returns its own
    sections[] rows (for comparisons across sections). requires names the optional extra it needs, if any.
    """

    name: str
    inputs: tuple[str, ...]
    method: str
    compute: Callable[[Any, Mapping[str, Any]], Fields]
    units: Mapping[str, str] = field(default_factory=dict)
    shared: tuple[str, ...] = ()
    scope: Scope = "span"
    requires: str | None = None
    resolution: Mapping[str, float] = field(default_factory=dict)

    def missing(self) -> list[str]:
        """Modules of the required extra that are not installed."""
        if self.requires is None:
            return []
        return [m for m in EXTRAS.get(self.requires, (self.requires,)) if find_spec(m) is None]


class MissingExtra(Exception):
    def __init__(self, metric: Metric, modules: list[str]) -> None:
        super().__init__(
            f"{metric.name} needs the optional {metric.requires} extra ({', '.join(modules)} missing): "
            f"pip install 'bitwig-agent[{metric.requires}]'"
        )
        self.metric, self.modules = metric, modules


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

    def select(self, names: Sequence[str] | None, prefix: str = "") -> tuple[list[Metric], list[Fields]]:
        """The metrics to run and the ones skipped. Named metrics must be runnable (a missing extra raises
        MissingExtra); with names None, every metric under prefix runs whose extra is installed, the others are
        skipped with the reason."""
        if names is not None:
            chosen = [self[n] for n in names]
            for metric in chosen:
                if missing := metric.missing():
                    raise MissingExtra(metric, missing)
            return chosen, []
        run: list[Metric] = []
        skipped: list[Fields] = []
        for name in self:
            if not name.startswith(prefix):
                continue
            metric = self[name]
            if missing := metric.missing():
                skipped.append({"metric": name, "reason": str(MissingExtra(metric, missing))})
            else:
                run.append(metric)
        return run, skipped


REGISTRY = Registry()


def envelope(base: Fields, metric: Metric, fields: Fields) -> Fields:
    """base, provenance and units, then the metric's fields; the metric's shared fields are lifted out of every
    sections[] row and stated once, when every row has the same value (else each row keeps its own)."""
    out: Fields = {
        **base,
        "provenance": {"metric": metric.name, "inputs": list(metric.inputs), "method": metric.method},
    }
    if metric.units:
        out["units"] = dict(metric.units)
    if metric.resolution:
        out["resolution"] = dict(metric.resolution)
    rows = fields.get("sections")
    if not rows:
        return {**out, **fields}
    rows = [dict(row) for row in rows]
    for name in metric.shared:
        if name in rows[0] and all(row.get(name) == rows[0][name] for row in rows):
            out[name] = rows[0][name]
            for row in rows:
                row.pop(name, None)
    return {**out, **fields, "sections": rows}


def evaluate(
    metric: Metric,
    base: Fields,
    sections: Sequence[Section],
    cut: Callable[[Section | None], tuple[Any, Fields]],
    params: Mapping[str, Any],
) -> Fields:
    """Run one metric and wrap it in the envelope. cut(section) returns (input, the section's echoed fields), and
    for None the whole input. A span metric runs once per section, or once on the whole input when there are none;
    one unnamed section (a top-level span) puts its fields at the top level. A whole metric runs once."""
    if metric.scope == "whole":
        return envelope(base, metric, metric.compute(Whole(cut(None)[0], sections), params))
    if not sections:
        return envelope(base, metric, metric.compute(cut(None)[0], params))
    rows = []
    for section in sections:
        data, echoed = cut(section)
        rows.append({**echoed, **metric.compute(data, params)})
    if len(sections) == 1 and sections[0].name is None:
        return envelope(base, metric, rows[0])
    return envelope(base, metric, {"sections": rows})

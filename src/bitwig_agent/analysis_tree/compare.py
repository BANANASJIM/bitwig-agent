"""Compare metric envelopes against reference ranges and against a previous run: pure functions, no I/O.

`flatten` turns an envelope into {"mode.field": number} (list fields by name, `mode.bands[0-120].field`), `against`
puts each requested range's value in it (a field that was not measured is unknown, never silently in), `delta`
judges a change against the measurement noise and its resolution, `finding` shapes a row like a song.diff finding
(node, range, deviation, refs, suggestion) and `evaluate` runs them over the measurements of one comparison. The
adapter that measures files (`audio_compare`) delivers audio.compare; ranges are data (`reference`), nothing here
knows a genre.
"""

from __future__ import annotations

import itertools
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal, TypeGuard

from bitwig_agent.analysis_tree.reference import Stat
from bitwig_agent.core.serialize import is_number

Verdict = Literal["in", "low", "high", "unknown"]
ENVELOPE_KEYS = frozenset({"sections", "overall", "units", "resolution", "provenance"})
"""The envelope's own tables and the section rows: read for what they say, never compared."""
LIST_KEYS = {"stereo.bands": "band", "pump.bands": "band", "hits.pads": "key"}
"""The lists of items that are compared, by the field naming each item: path -> key. A list not here (windows, bars,
spikes, the hits themselves) has no stable address between two renders and is not compared."""
SERIES = {"ltasDb": "ltasCentersHz", "thirdOctaveDb": "thirdOctaveCentersHz"}
"""The number lists that are compared, each value by the centre frequency in Hz that the named list holds at the same
index (in the same node, or stated once at the top of the result)."""
DEFAULT_LIMIT = 10
QUIET = ("unchanged", "within_noise", "unknown_noise")
Values = dict[str, float]
ITEM = re.compile(r"\[[^\]]*\]")


def _number(value: Any) -> TypeGuard[int | float]:
    return is_number(value) and math.isfinite(value)


def _stated(table: Mapping[str, Any] | None, path: str) -> Any:
    """What an envelope's units or resolution table says of a field: the entry of its own name, else of the nearest
    enclosing name (`bandShares.0-120` takes `bandShares`)."""
    stated = table or {}
    names = ITEM.sub("", path).split(".")[1:]
    return next((stated[n] for n in reversed(names) if n in stated), None)


def flatten(node: Mapping[str, Any], prefix: str = "", context: Mapping[str, Any] | None = None) -> Values:
    """Every finite number of an envelope that the `resolution` table of `context` (the result) declares a
    measurement, by dotted path under its mode: the entry of the field's own name or of the nearest enclosing name
    counts, so the echoes of the call, the file and a band's edges (which have none) are not compared. The items of
    a LIST_KEYS list go by the name they carry (`pump.bands[0-120].medianDipDb`) and a SERIES by centre frequency
    (`spectrum.ltasDb[1000]`). Other lists (windows, bars, sections) are not compared. `context` is also where the
    centres stated once live."""
    out: Values = {}
    resolution = (context or {}).get("resolution")
    for key, value in node.items():
        path = f"{prefix}.{key}" if prefix else key
        if _number(value):
            if _stated(resolution, path) is not None:
                out[path] = float(value)
        elif isinstance(value, Mapping):
            out.update(flatten(value, path, context))
        elif isinstance(value, list) and ITEM.sub("", path) in LIST_KEYS:
            for item in value:
                out.update(flatten(item, f"{path}[{item[LIST_KEYS[ITEM.sub('', path)]]}]", context))
        elif key in SERIES and isinstance(value, list) and _stated(resolution, path) is not None:
            centres = node.get(SERIES[key]) or (context or {})[SERIES[key]]
            out.update({f"{path}[{c:g}]": float(v) for c, v in zip(centres, value, strict=True) if _number(v)})
    return out


@dataclass(frozen=True)
class Row:
    """One value against its range."""

    field: str
    value: float | None
    stat: Stat
    verdict: Verdict

    @property
    def distance(self) -> float:
        """How far outside the range (0 inside, or without a value)."""
        if self.value is None:
            return 0.0
        return _distance(self.value, self.stat)

    @property
    def range_widths(self) -> float | None:
        """The distance in range widths (max - min); None for a range of zero width."""
        width = self.stat.max - self.stat.min
        return round(self.distance / width, 3) if width > 0 else None


def against(values: Mapping[str, float], ranges: Mapping[str, Stat]) -> list[Row]:
    """A row for each range, in the order of ranges: the value inside min..max (ends included) is in, else low or
    high; a range whose field is not among the values (null, not finite, not measured) is unknown, so a missing
    measurement can never pass. Values without a range are not compared."""
    rows = []
    for name, stat in ranges.items():
        value = values.get(name)
        verdict: Verdict = (
            "unknown" if value is None else "low" if value < stat.min else "high" if value > stat.max else "in"
        )
        rows.append(Row(name, value, stat, verdict))
    return rows


def noise_threshold(first: float, second: float, resolution: float = 0.0) -> float:
    """The change a repeat render can show without anything changing: the larger of twice the difference of two
    renders of the same state and the metric's resolution."""
    return max(_exact(2 * abs(first - second)), resolution)


def _exact(amount: float) -> float:
    """A difference of two rounded values with the float error of the subtraction removed, so that one rounding step
    compares equal to the resolution (-16 against -16.01 is 0.01, not 0.010000000000000675)."""
    return round(amount, 9)


def _distance(value: float, stat: Stat) -> float:
    return max(stat.min - value, value - stat.max, 0.0)


def delta(
    before: float, after: float, *, stat: Stat | None = None, noise: float | None = None, resolution: float = 0.0
) -> dict[str, Any]:
    """{before, after, noise, verdict} for one field between two runs.

    unchanged: within the metric's resolution; unknown_noise: no noise measured; within_noise: moved, but not past
    the noise. A move past the noise is closed (back inside the range), improved or worsened (nearer or farther from
    it) or, without a range or inside one, moved."""
    change = _exact(abs(after - before))
    verdict: str
    if change <= resolution:
        verdict = "unchanged"
    elif noise is None:
        verdict = "unknown_noise"
    elif change <= _exact(noise):
        verdict = "within_noise"
    elif stat is None:
        verdict = "moved"
    else:
        was, now = _distance(before, stat), _distance(after, stat)
        verdict = (
            "closed" if was > 0 and now == 0 else "improved" if now < was else "worsened" if now > was else "moved"
        )
    return {"before": before, "after": after, "noise": noise, "verdict": verdict}


@dataclass(frozen=True)
class Where:
    """What a finding says about its row: the node compared, the range's source, the units of the fields and refs."""

    node: str
    source: str
    units: Mapping[str, str]
    refs: Mapping[str, Any]


def finding(
    row: Row, where: Where, section: str | None = None, change: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    """A row as a song.diff finding: kind different (outside the range) or unknown (not measured), the range with its
    source, the deviation in units and range widths, refs, and suggestion null (a call is only offered where the value
    to set is derivable, which a comparison alone does not know). `change` is the delta against a previous run."""
    out: dict[str, Any] = {
        "id": f"{where.node}.{section or '-'}.{row.field}",
        "node": where.node,
        "section": section,
        "field": row.field,
        "kind": "unknown" if row.verdict == "unknown" else "different",
        "value": row.value,
        "range": {"lo": row.stat.min, "hi": row.stat.max, "median": row.stat.median, "source": where.source},
        "verdict": row.verdict,
        "refs": dict(where.refs),
        "suggestion": None,
    }
    if row.value is not None:
        out["deviation"] = {
            "units": where.units.get(row.field),
            "amount": round(row.distance, 4),
            "rangeWidths": row.range_widths,
        }
    if change is not None:
        out["delta"] = dict(change)
    return out


def rank(findings: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Deterministic order: the most range widths outside first (times the attribution share, where a parent
    attributes one), then by id. A range of zero width ranks by its amount; unknown findings go last."""

    def score(f: Mapping[str, Any]) -> float:
        if f["kind"] == "unknown":
            return -1.0
        deviation = f["deviation"]
        widths = deviation["rangeWidths"]
        share = float((f.get("attribution") or {}).get("share", 1.0))
        return float(deviation["amount"] if widths is None else widths) * share

    return sorted(findings, key=lambda f: (-score(f), f["id"]))


def summarize(rows: Sequence[Row]) -> dict[str, int]:
    out = {"in": 0, "low": 0, "high": 0, "unknown": 0}
    for row in rows:
        out[row.verdict] += 1
    return out


# ---- one comparison -----------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Measured:
    """What audio.analyze measured of one render: per section (None: the span or the whole file) {"mode.field":
    value}, and the unit and resolution of each field."""

    values: dict[str | None, Values]
    units: dict[str, str]
    resolution: dict[str, float]

    def scopes(self) -> list[str | None]:
        """The named sections, or None for the one span: the lifted shared fields of a sectioned result are not a
        scope of their own."""
        return [s for s in self.values if s is not None] or [None]


def measurements(results: Mapping[str, Mapping[str, Any]]) -> Measured:
    """The comparable numbers of each mode's audio.analyze result, per section, with the unit and resolution the
    envelope states for each field's own name (`bands[0-120].medianDipDb` takes those of `medianDipDb`)."""
    values: dict[str | None, Values] = {}
    units: dict[str, str] = {}
    resolution: dict[str, float] = {}
    for mode, result in results.items():
        whole = {k: v for k, v in result.items() if k not in ENVELOPE_KEYS}
        scopes = {None: flatten(whole, mode, result)}
        scopes.update({row["name"]: flatten(row, mode, result) for row in result.get("sections", ())})
        for scope, found in scopes.items():
            values.setdefault(scope, {}).update(found)
        for path in {p for found in scopes.values() for p in found}:
            if isinstance(unit := _stated(result.get("units"), path), str):
                units[path] = unit
            if (step := _stated(result.get("resolution"), path)) is not None:
                resolution[path] = float(step)
    return Measured(values, units, resolution)


def split_ranges(ranges: Mapping[str, Stat], modes: Sequence[str]) -> tuple[dict[str, Stat], list[str]]:
    """The ranges of the measured modes (each is checked), and the names of the others (nothing measured them)."""
    mine = {n: r for n, r in ranges.items() if n.split(".")[0] in modes}
    return mine, sorted(set(ranges) - set(mine))


def noise_floors(renders: Sequence[Measured]) -> dict[str, float]:
    """The noise threshold of each whole-span field every render of the same state measured: twice the largest
    difference over all pairs of renders, or the metric's resolution (the first render's) if that is larger."""
    first, *rest = renders
    return {
        name: noise_threshold(
            min(spread := [value, *(r.values[None][name] for r in rest)]),
            max(spread),
            first.resolution.get(name, 0.0),
        )
        for name, value in first.values.get(None, {}).items()
        if all(name in r.values.get(None, {}) for r in rest)
    }


def changes(
    before: Measured,
    after: Measured,
    again: Measured | None,
    ranges: Mapping[str, Stat],
    floors: Mapping[str, float] | None = None,
) -> dict[tuple[str | None, str], dict[str, Any]]:
    """The delta of every field both runs measured; its noise comes from floors (the thresholds of an earlier A/A
    calibration, by field) or else from the repeat render of the first, and its resolution from the metric."""
    out = {}
    for section in after.scopes():
        for name, value in after.values[section].items():
            base = before.values.get(section, {}).get(name)
            if base is None:
                continue
            resolution = before.resolution.get(name, 0.0)
            if floors is not None:
                noise = floors.get(name)
            else:
                repeat = None if again is None else again.values.get(section, {}).get(name)
                noise = None if repeat is None else noise_threshold(base, repeat, resolution)
            out[(section, name)] = delta(base, value, stat=ranges.get(name), noise=noise, resolution=resolution)
    return out


@dataclass(frozen=True)
class Runs:
    """The renders of one comparison: before (a), after (b, the change) and again (a repeat render of before), or
    floors in place of again: the noise thresholds already measured for the fields."""

    before: Measured
    after: Measured | None = None
    again: Measured | None = None
    floors: Mapping[str, float] | None = None


def is_series_bin(field: str) -> bool:
    return ITEM.sub("", field).rsplit(".", 1)[-1] in SERIES


def evaluate(runs: Runs, ranges: Mapping[str, Stat], where: Where, limit: int = DEFAULT_LIMIT) -> dict[str, Any]:
    before, after = runs.before, runs.after
    current = before if after is None else after
    rows = [(section, row) for section in current.scopes() for row in against(current.values[section], ranges)]
    moved = {} if after is None else changes(before, after, runs.again, ranges, runs.floors)
    outside = {(section, row.field) for section, row in rows if row.verdict != "in"}
    found = [
        finding(row, where, section, moved.get((section, row.field))) for section, row in rows if row.verdict != "in"
    ]
    out: dict[str, Any] = {
        "pass": not found and not any(c["verdict"] == "worsened" for c in moved.values()),
        "summary": summarize([row for _, row in rows]),
        "unranged": sorted({n for s in current.scopes() for n in current.values[s] if n not in ranges}),
        "findings": rank(found)[:limit],
        "truncated": max(0, len(found) - limit),
    }
    if after is not None:
        out["deltas"] = [
            {"section": s, "field": f, **c}
            for (s, f), c in sorted(moved.items(), key=lambda kv: (str(kv[0][0]), kv[0][1]))
            if c["verdict"] not in QUIET and (s, f) not in outside
        ]
        out["quiet"] = {v: sum(c["verdict"] == v for c in moved.values()) for v in QUIET}
        raw = [
            {
                "section": s,
                "field": f,
                "units": where.units.get(f),
                "before": c["before"],
                "after": c["after"],
                "delta": change,
                "verdict": c["verdict"],
            }
            for (s, f), c in moved.items()
            if c["verdict"] == "unknown_noise"
            and not is_series_bin(f)
            and (change := round(c["after"] - c["before"], 6)) != 0
        ]
        raw.sort(key=lambda row: (-abs(row["delta"]), str(row["section"]), row["field"]))
        has_noise = runs.again is not None or runs.floors is not None
        if not has_noise or raw:
            out["noiseModel"] = None if not has_noise else "partial"
            out["rawDeltas"] = raw
    return out


def section_contrast(
    sections: Sequence[Mapping[str, Any]],
    per_node: Mapping[str, Mapping[str, Values]],
) -> list[dict[str, Any]]:
    out = []
    for before, after in itertools.pairwise(sections):
        first_name, second_name = str(before["name"]), str(after["name"])
        nodes: dict[str, dict[str, float]] = {}
        for node_id, by_section in per_node.items():
            va, vb = by_section.get(first_name, {}), by_section.get(second_name, {})
            deltas = {
                field: round(vb[field] - va[field], 4) for field in va if field in vb and not is_series_bin(field)
            }
            if deltas:
                nodes[node_id] = deltas
        out.append({"from": first_name, "to": second_name, "mix": nodes.get("mix", {}), "nodes": nodes})
    return out

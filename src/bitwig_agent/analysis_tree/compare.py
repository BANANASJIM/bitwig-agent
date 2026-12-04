"""Compare metric envelopes against reference ranges and against a previous run, and deliver audio.compare.

One module for both: `flatten` turns an envelope into {"mode.field": number}, `against` puts each value in its range,
`delta` judges a change against the measurement noise, `finding` shapes a row like a song.diff finding (node, range,
deviation, refs, suggestion) and `handle` is audio.compare, which measures files with audio.analyze and runs the same
functions. Ranges are data (`reference`); nothing here knows a genre.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from bitwig_agent.analysis_tree import reference as refs
from bitwig_agent.analysis_tree.reference import Reference, Stat
from bitwig_agent.audio import pipewire
from bitwig_agent.errors import bridge_error
from bitwig_agent.protocol import validate_call

Verdict = Literal["in", "low", "high", "unknown"]
META = frozenset({"sampleRate", "channels", "startSeconds", "endSeconds", "startBeat", "endBeat", "bpm", "offsetBeats"})
"""Envelope keys that describe the call or the file, not the audio: never compared."""
COMPARE_KEYS = frozenset(
    {"a", "b", "repeat", "modes", "reference", "level", "targets", "limit", "emitReference", "overwrite"}
)
DEFAULT_LIMIT = 10
QUIET = ("unchanged", "within_noise", "unknown_noise")


def _number(value: Any) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool) and math.isfinite(value)


def flatten(node: Mapping[str, Any], prefix: str = "") -> dict[str, float]:
    """Every finite number of an envelope by dotted path; lists (windows, bars, sections) are not compared."""
    out: dict[str, float] = {}
    for key, value in node.items():
        if key in META:
            continue
        path = f"{prefix}.{key}" if prefix else key
        if _number(value):
            out[path] = float(value)
        elif isinstance(value, Mapping):
            out.update(flatten(value, path))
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
        return max(self.stat.min - self.value, self.value - self.stat.max, 0.0)

    @property
    def range_widths(self) -> float | None:
        """The distance in range widths (max - min); None for a range of zero width."""
        width = self.stat.max - self.stat.min
        return round(self.distance / width, 3) if width > 0 else None


def against(values: Mapping[str, float | None], ranges: Mapping[str, Stat]) -> list[Row]:
    """A row for each value that has a range, in the order of values: inside min..max (ends included) is in, else
    low or high; a value that was not measured is unknown. Values without a range are not compared."""
    rows = []
    for name, value in values.items():
        if name not in ranges:
            continue
        stat = ranges[name]
        verdict: Verdict = (
            "unknown" if value is None else "low" if value < stat.min else "high" if value > stat.max else "in"
        )
        rows.append(Row(name, value, stat, verdict))
    return rows


def noise_threshold(first: float, second: float, resolution: float = 0.0) -> float:
    """The change a repeat render can show without anything changing: the larger of twice the difference of two
    renders of the same state and the metric's resolution."""
    return max(2 * abs(first - second), resolution)


def _distance(value: float, stat: Stat) -> float:
    return max(stat.min - value, value - stat.max, 0.0)


def delta(
    before: float, after: float, *, stat: Stat | None = None, noise: float | None = None, resolution: float = 0.0
) -> dict[str, Any]:
    """{before, after, noise, verdict} for one field between two runs.

    unchanged: within the metric's resolution; unknown_noise: no noise measured; within_noise: moved, but not past
    the noise. A move past the noise is closed (back inside the range), improved or worsened (nearer or farther from
    it) or, without a range or inside one, moved."""
    change = abs(after - before)
    verdict: str
    if change <= resolution:
        verdict = "unchanged"
    elif noise is None:
        verdict = "unknown_noise"
    elif change <= noise:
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


# ---- audio.compare ----------------------------------------------------------------------------------------
Measured = dict[str | None, dict[str, float]]


def measurements(results: Mapping[str, Mapping[str, Any]]) -> tuple[Measured, dict[str, str]]:
    """Per section (None: the span or whole file) the numbers of each mode's result as {"mode.field": value}, and the
    unit of each field."""
    values: Measured = {}
    units: dict[str, str] = {}
    for mode, result in results.items():
        shared = flatten({k: v for k, v in result.items() if k != "sections"}, mode)
        values.setdefault(None, {}).update(shared)
        for row in result.get("sections", ()):
            values.setdefault(row["name"], {}).update(flatten(row, mode))
        units.update({f"{mode}.{k}": u for k, u in (result.get("units") or {}).items() if isinstance(u, str)})
    return values, units


async def _measure(path: str, modes: Sequence[str], analyze_args: Mapping[str, Any]) -> tuple[Measured, dict[str, str]]:
    results = {}
    for mode in modes:
        params, _ = validate_call("audio.analyze", {**analyze_args, "path": path, "mode": mode})
        results[mode] = await pipewire.analyze(params)
    return measurements(results)


def _ranges(args: Mapping[str, Any]) -> tuple[Reference | None, str]:
    level = args.get("level", "mix")
    try:
        loaded = refs.load(args["reference"]) if "reference" in args else None
        if "targets" in args:
            request = refs.from_targets(args["targets"], level=level)
            if loaded is None:
                return request, level
            loaded.level(level).update(request.levels[level])
        return loaded, level
    except (OSError, ValueError) as exc:
        raise bridge_error("invalid_params", f"reference: {exc}") from exc


async def handle(client: Any, args: dict[str, Any], timeout_ms: int) -> dict[str, Any]:
    """audio.compare: measure a (and b, and a repeat render of a for the noise) with audio.analyze, then compare b's
    values (a's without b) against the reference level and, with b, against a."""
    modes = args.get("modes", ["loudness"])
    analyze_args = {k: v for k, v in args.items() if k not in COMPARE_KEYS}
    reference, level = _ranges(args)
    ranges = _level(reference, level)
    before, units = await _measure(args["a"], modes, analyze_args)
    after = (await _measure(args["b"], modes, analyze_args))[0] if "b" in args else None
    again = (await _measure(args["repeat"], modes, analyze_args))[0] if "repeat" in args else None
    current = after if after is not None else before
    source = reference.source.label if reference is not None else "request"
    path = args["b"] if after is not None else args["a"]

    rows = [(section, row) for section, values in current.items() for row in against(values, ranges)]
    changes = {} if after is None else _changes(before, after, again, ranges)
    outside = {(section, row.field) for section, row in rows if row.verdict != "in"}
    where = Where(level, source, units, {"file": path})
    findings = [
        finding(row, where, section, changes.get((section, row.field)))
        for section, row in rows
        if (section, row.field) in outside
    ]
    limit = args.get("limit", DEFAULT_LIMIT)
    out: dict[str, Any] = {
        "a": args["a"],
        "node": level,
        "modes": modes,
        "pass": not findings and not any(c["verdict"] == "worsened" for c in changes.values()),
        "summary": summarize([row for _, row in rows]),
        "unranged": sorted({n for v in current.values() for n in v if n not in ranges}),
        "findings": rank(findings)[:limit],
        "truncated": max(0, len(findings) - limit),
    }
    if after is not None:
        out["b"] = args["b"]
        out["deltas"] = [
            {"section": s, "field": f, **c}
            for (s, f), c in sorted(changes.items(), key=lambda kv: (str(kv[0][0]), kv[0][1]))
            if c["verdict"] not in QUIET and (s, f) not in outside
        ]
    if "emitReference" in args:
        out["emitted"] = _emit(args, [before] + ([after] if after is not None else []), level)
    return out


def _level(reference: Reference | None, level: str) -> dict[str, Stat]:
    if reference is None:
        return {}
    try:
        return reference.level(level)
    except ValueError as exc:
        raise bridge_error("invalid_params", str(exc)) from exc


def _changes(
    before: Measured, after: Measured, again: Measured | None, ranges: Mapping[str, Stat]
) -> dict[tuple[str | None, str], dict[str, Any]]:
    """The delta of every field both runs measured; the noise of one comes from the repeat render of a."""
    out = {}
    for section, values in after.items():
        for name, value in values.items():
            base = before.get(section, {}).get(name)
            if base is None:
                continue
            repeat = (again or {}).get(section, {}).get(name)
            noise = None if repeat is None else noise_threshold(base, repeat)
            out[(section, name)] = delta(base, value, stat=ranges.get(name), noise=noise)
    return out


def _emit(args: Mapping[str, Any], runs: Sequence[Measured], level: str) -> str:
    target = Path(args["emitReference"])
    if target.exists() and not args.get("overwrite"):
        raise bridge_error("invalid_params", f"{target} exists; pass overwrite: true to replace it")
    built = refs.emit([{level: values.get(None, {})} for values in runs], label=f"{len(runs)} run(s) of {args['a']}")
    target.write_text(refs.dump(built), encoding="utf-8")
    return str(target)

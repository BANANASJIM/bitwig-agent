"""Findings of the tree: each node's measurements against the range of its reference level, shaped as song.diff's
findings with the node, its method and the parent it is part of, ranked across the tree and paged. Pure."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import replace
from typing import Any

from bitwig_agent.analysis_tree import compare
from bitwig_agent.analysis_tree.compare import Measured
from bitwig_agent.analysis_tree.plan import Node
from bitwig_agent.analysis_tree.reference import Reference

EVERYTHING = 1_000_000


def node_result(
    node: Node,
    measured: Measured,
    reference: Reference | None,
    label: str,
    since: compare.Runs | None = None,
) -> dict[str, Any]:
    """One node's comparison: the evaluate() result with every finding, each carrying the node's level, method and
    parent. A node whose level the reference lacks is only measured (findings empty, summary zeros). `since` holds the
    node's earlier measurements and noise floors: the result then also judges each field's change."""
    ranges = reference.levels.get(node.level, {}) if reference is not None and node.level else {}
    where = compare.Where(node.id, label, measured.units, {"track": node.ref} if node.ref else {"source": "master"})
    runs = compare.Runs(measured) if since is None else replace(since, after=measured)
    done = compare.evaluate(runs, ranges, where, EVERYTHING)
    confidence = node.role.confidence if node.role is not None else "high"
    for f in done["findings"]:
        f.update(
            level=node.level,
            method="stem",
            confidence=confidence,
            attribution={"parent": node.parent} if node.parent else None,
        )
    return done


def page(items: Sequence[Any], offset: int, limit: int) -> tuple[list[Any], dict[str, int] | None]:
    """The slice of items and, when it is not all of them, truncated {shown, total, nextOffset?} (design 12.1)."""
    shown = list(items[offset : offset + limit])
    if len(shown) == len(items):
        return shown, None
    more = offset + limit < len(items)
    return shown, {"shown": len(shown), "total": len(items), **({"nextOffset": offset + limit} if more else {})}


def summary(per_node: Mapping[str, Mapping[str, Any]]) -> dict[str, int]:
    """Counts over every compared field of the tree: in, low, high, unknown."""
    total = {"in": 0, "low": 0, "high": 0, "unknown": 0}
    for done in per_node.values():
        for verdict, count in done["summary"].items():
            total[verdict] += count
    return total


VERDICTS = ("closed", "improved", "worsened", "moved", *compare.QUIET)


def changed_fields(node: str, done: Mapping[str, Any], units: Mapping[str, str], exact: bool) -> list[dict[str, Any]]:
    """The fields of one node that moved past their noise (the range findings carry theirs inline, the others are in
    `deltas`), each with its change, the noise, how many times over the noise it is, the unit and whether the node's
    two renders were identical (`noiseExact`: a zero noise is then measured, else one pair that happened to agree)."""
    moved = [
        {"field": d["field"], **{k: d[k] for k in ("before", "after", "noise", "verdict")}} for d in done["deltas"]
    ]
    moved += [
        {"field": f["field"], **f["delta"]}
        for f in done["findings"]
        if "delta" in f and f["delta"]["verdict"] not in compare.QUIET
    ]
    rows = []
    for m in moved:
        change = round(m["after"] - m["before"], 6)
        over = round(abs(change) / m["noise"], 1) if m["noise"] else None
        rows.append(
            {
                "id": f"{node}.{m['field']}",
                "node": node,
                "units": units.get(m["field"]),
                **m,
                "change": change,
                "overNoise": over,
                "noiseExact": exact,
            }
        )
    return rows


def rank_changes(rows: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Most times over the noise first, then by id: deterministic. A change with no noise at all ranks first when the
    node's renders were identical (any change is real) and after every measured ratio when they were not (one pair
    that agreed says little)."""

    def score(r: Mapping[str, Any]) -> float:
        if r["overNoise"] is None:
            return math.inf if r["noiseExact"] else -1.0
        return float(r["overNoise"])

    return sorted(rows, key=lambda r: (-score(r), r["id"]))


def verdict_counts(per_node: Mapping[str, Mapping[str, Any]], moved: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    """How many fields of the whole tree have each change verdict: the quiet ones counted by each node's evaluate,
    the others from the ranked changes."""
    total = dict.fromkeys(VERDICTS, 0)
    for done in per_node.values():
        for verdict, count in done["quiet"].items():
            total[verdict] += count
    for row in moved:
        total[row["verdict"]] += 1
    return total

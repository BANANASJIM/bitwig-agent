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
    three renders were identical (`noiseExact`: a zero noise is then measured, else all three pairs happened to agree)."""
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
        raw_change = m["after"] - m["before"]
        change = round(raw_change, 6)
        over = round(abs(raw_change) / m["noise"], 1) if m["noise"] else None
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
    def score(r: Mapping[str, Any]) -> float:
        if r["overNoise"] is None:
            return math.inf if r["noiseExact"] else -1.0
        return float(r["overNoise"])

    return sorted(rows, key=lambda r: (-score(r), r["id"]))


def raw_changes(node: str, done: Mapping[str, Any]) -> list[dict[str, Any]]:
    return [
        {
            "id": f"{node}.{row['field']}",
            "node": node,
            "field": row["field"],
            "units": row["units"],
            "before": row["before"],
            "after": row["after"],
            "change": row["delta"],
            "noise": None,
            "verdict": row["verdict"],
        }
        for row in done.get("rawDeltas", ())
    ]


def rank_raw_changes(rows: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(rows, key=lambda r: (-abs(float(r["change"])), r["id"]))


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

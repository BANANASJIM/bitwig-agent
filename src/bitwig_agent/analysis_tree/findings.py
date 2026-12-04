"""Findings of the tree: each node's measurements against the range of its reference level, shaped as song.diff's
findings with the node, its method and the parent it is part of, ranked across the tree and paged. Pure."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from bitwig_agent.analysis_tree import compare
from bitwig_agent.analysis_tree.compare import Measured
from bitwig_agent.analysis_tree.plan import Node
from bitwig_agent.analysis_tree.reference import Reference

EVERYTHING = 1_000_000


def node_result(node: Node, measured: Measured, reference: Reference | None, label: str) -> dict[str, Any]:
    """One node's comparison: the evaluate() result with every finding, each carrying the node's level, method and
    parent. A node whose level the reference lacks is only measured (findings empty, summary zeros)."""
    ranges = reference.levels.get(node.level, {}) if reference is not None and node.level else {}
    where = compare.Where(node.id, label, measured.units, {"track": node.ref} if node.ref else {"source": "master"})
    done = compare.evaluate(compare.Runs(measured), ranges, where, EVERYTHING)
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

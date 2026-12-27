"""audio.compare and audio.exportReference: the adapter between the audio tools and `compare`.

It measures the files through audio.analyze (the one measurement path), loads and validates the ranges, and hands the
numbers to the pure functions of `compare`. audio.compare only reads; audio.exportReference is the one place a
reference is written.
"""

from __future__ import annotations

import contextlib
import os
import tempfile
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from bitwig_agent.analysis_tree import compare
from bitwig_agent.analysis_tree import reference as refs
from bitwig_agent.analysis_tree.reference import Reference, Stat
from bitwig_agent.audio import checks, offline
from bitwig_agent.errors import bridge_error
from bitwig_agent.protocol import invalid_params_message, validate_call
from bitwig_agent.protocol.audio import METER_MODES, needs_grid

COMPARE_KEYS = frozenset({"a", "b", "repeat", "modes", "reference", "level", "targets", "limit"})
EXPORT_KEYS = frozenset({"paths", "outPath", "overwrite", "modes", "level"})


def analyze_params(args: Mapping[str, Any]) -> dict[str, Any]:
    """The validated audio.analyze arguments built from the caller's: a refusal is invalid_params, the caller's to fix."""
    try:
        return validate_call("audio.analyze", dict(args))[0]
    except ValueError as exc:
        raise bridge_error("invalid_params", invalid_params_message("audio.analyze", exc)) from exc


async def _measure(path: str, modes: Sequence[str], analyze_args: Mapping[str, Any]) -> compare.Measured:
    """Every mode through audio.analyze with the tempo, meter and hits the call gave (hits only to mode hits,
    beatsPerBar only to the modes that read bars)."""
    results = {}
    for mode in modes:
        own = {"hits": mode == "hits", "beatsPerBar": mode in METER_MODES}
        shared = {k: v for k, v in analyze_args.items() if own.get(k, True)}
        results[mode] = await offline.analyze(analyze_params({**shared, "path": path, "mode": mode}))
    return compare.measurements(results)


def _ranges(args: Mapping[str, Any], level: str) -> tuple[Reference | None, dict[str, Stat]]:
    """The reference file and/or the inline targets (which replace the file's ranges of the same fields), and the
    ranges of the level."""
    try:
        loaded = refs.from_request(args, level=level)
        return loaded, loaded.level(level) if loaded is not None else {}
    except (OSError, ValueError) as exc:
        raise bridge_error("invalid_params", f"reference: {exc}") from exc


async def compare_runs(client: Any, args: dict[str, Any], timeout_ms: int) -> dict[str, Any]:
    """audio.compare: measure a (and b, and a repeat render of a for the noise) with audio.analyze, then compare b's
    values (a's without b) against the reference level and, with b, against a."""
    modes = args.get("modes", ["loudness"])
    level = args.get("level", "mix")
    analyze_args = {k: v for k, v in args.items() if k not in COMPARE_KEYS}
    loaded, level_ranges = _ranges(args, level)
    ranges, unmeasured = compare.split_ranges(level_ranges, modes)
    if not ({"bpm", "tempoChanges"} & args.keys()) and (grid := sorted(filter(needs_grid, ranges))):
        raise bridge_error("invalid_params", f"{', '.join(grid)} need a beat grid: give bpm or tempoChanges")
    before = await _measure(args["a"], modes, analyze_args)
    after = await _measure(args["b"], modes, analyze_args) if "b" in args else None
    again = await _measure(args["repeat"], modes, analyze_args) if "repeat" in args else None
    where = compare.Where(
        level,
        loaded.source.label if loaded is not None else "request",
        before.units,
        {"file": args["b"] if after is not None else args["a"]},
    )
    out = {"a": args["a"], "node": level, "modes": modes}
    if after is not None:
        out["b"] = args["b"]
    out.update(
        compare.evaluate(compare.Runs(before, after, again), ranges, where, args.get("limit", compare.DEFAULT_LIMIT))
    )
    if unmeasured:
        out["unmeasuredRanges"] = unmeasured
    return out


async def export_reference(client: Any, args: dict[str, Any], timeout_ms: int) -> dict[str, Any]:
    """audio.exportReference: the ranges of the whole-span measurements of every path, written as a reference."""
    modes = args.get("modes", ["loudness"])
    level = args.get("level", "mix")
    target = Path(args["outPath"])
    if not target.parent.is_dir():
        raise bridge_error("invalid_params", f"output directory does not exist: {target.parent}")
    if target.is_dir():
        raise bridge_error("invalid_params", f"outPath is a directory: {target}")
    if target.exists() and not args.get("overwrite"):
        raise bridge_error("target_exists", f"{target} exists; pass overwrite: true to replace it")
    analyze_args = {k: v for k, v in args.items() if k not in EXPORT_KEYS}
    runs = [await _measure(path, modes, analyze_args) for path in args["paths"]]
    try:
        built = refs.emit([{level: run.values[None]} for run in runs], label=f"{len(runs)} file(s)")
    except ValueError as exc:
        raise bridge_error("invalid_params", str(exc)) from exc
    payload = refs.dump(built)
    tmp_path: Path | None = None
    try:
        fd, raw_tmp = tempfile.mkstemp(dir=target.parent, prefix=".bwa-ref-", suffix=".tmp")
        tmp_path = Path(raw_tmp)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
        checks.place_file(tmp_path, target, bool(args.get("overwrite")))
        tmp_path = None
        written = refs.load(str(target))
    except OSError as exc:
        if tmp_path is not None:
            with contextlib.suppress(OSError):
                tmp_path.unlink(missing_ok=True)
        raise bridge_error("job_failed", f"cannot write reference {target}: {exc}") from exc
    return {
        "outcome": "applied",
        "verification": "file_readback",
        "path": str(target),
        "level": level,
        "files": len(runs),
        "fields": len(written.levels[level]),
    }

"""song.diff energy comparison: per-section integrated LUFS differences against intent.energy."""

from __future__ import annotations

import json
from typing import Any

from bitwig_agent.analysis.sections import ConstantTempo, PiecewiseTempo, TempoMap, tempo_to_args
from bitwig_agent.analysis_tree import cache
from bitwig_agent.analysis_tree.compare import against
from bitwig_agent.analysis_tree.reference import Stat
from bitwig_agent.audio import offline
from bitwig_agent.errors import BridgeError, bridge_error
from bitwig_agent.song.findings import Context, EnergyReadings, finding

LEVEL = 4
LABEL = "energy"
DECIMALS = 6
DEFAULT_RESOLUTION = 0.01
BOUNDARY_EPSILON_SECONDS = 0.002


def tempo_from_view(song: dict[str, Any], offset: float) -> TempoMap | None:
    changes = song.get("tempoChanges")
    if changes:
        return PiecewiseTempo(tuple((float(beat), float(bpm)) for beat, bpm in changes), offset_beats=offset)
    if song.get("bpm") is not None:
        return ConstantTempo(float(song["bpm"]), offset_beats=offset)
    return None


def _parse_mix_run(tree: Any, run_id: str) -> tuple[str, float, float | None]:
    if not isinstance(tree, dict):
        raise TypeError("tree.json root must be an object")
    nodes = tree.get("nodes", [])
    mix_node = next((node for node in nodes if isinstance(node, dict) and node.get("id") == "mix"), None)
    if mix_node is None or not isinstance(mix_node.get("file"), str):
        raise bridge_error("invalid_file", f"project.analyzeTree run {run_id} has no rendered mix stem.")
    span = tree["span"]
    if not isinstance(span, dict):
        raise TypeError("tree.json span must be an object")
    offset = max(0.0, float(span["start"]) - float(span.get("prerollBeats", 0.0)))
    thresholds = mix_node.get("thresholds")
    raw_floor = thresholds.get("loudness.integratedLufs") if isinstance(thresholds, dict) else None
    floor = float(raw_floor) if isinstance(raw_floor, int | float) and not isinstance(raw_floor, bool) else None
    return mix_node["file"], offset, floor


def resolve_analyze_tree_run(run_id: str, cache_dir: str | None) -> tuple[str, float, float | None]:
    run_dir = cache.find_run(cache.root(cache_dir), run_id)
    if run_dir is None or not (run_dir / "result.json").is_file() or not (run_dir / "tree.json").is_file():
        raise bridge_error(
            "invalid_params",
            f"No finished project.analyzeTree run {run_id}; its folder was pruned, still running, or cacheDir differs.",
        )
    try:
        tree = json.loads((run_dir / "tree.json").read_text(encoding="utf-8"))
        return _parse_mix_run(tree, run_id)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
        raise bridge_error("invalid_file", f"project.analyzeTree run {run_id} has an invalid tree.json: {exc}") from exc


def in_range_sections(
    seen: dict[str, Any], needed: set[str], tempo: TempoMap, duration: float
) -> list[tuple[str, dict[str, Any]]]:
    by_name: dict[str, list[dict[str, Any]]] = {}
    for section in seen["sections"]:
        by_name.setdefault(section["name"], []).append(section)
    targets = [rows[0] for name, rows in by_name.items() if name in needed and len(rows) == 1]
    out: list[tuple[str, dict[str, Any]]] = []
    for index, section in enumerate(targets):
        start_s = tempo.seconds(float(section["startBeat"]))
        end_s = tempo.seconds(float(section["endBeat"]))
        if end_s > start_s >= -BOUNDARY_EPSILON_SECONDS and end_s <= duration + BOUNDARY_EPSILON_SECONDS:
            out.append((f"s{index}", section))
    return out


async def measure_sections(
    seen: dict[str, Any],
    path: str,
    offset: float,
    needed: set[str],
    floor: float | None = None,
) -> EnergyReadings:
    if not needed:
        return EnergyReadings(resolution=DEFAULT_RESOLUTION, floor=floor)
    tempo = tempo_from_view(seen["song"], offset)
    if tempo is None:
        return EnergyReadings(error_reason="tempo_not_observed")
    duration = offline.duration_seconds(path)
    if duration is None:
        try:
            await offline.analyze({"path": path, "mode": "loudness"})
        except BridgeError as exc:
            return EnergyReadings(error_reason=str(exc.error["reason"]))
        return EnergyReadings(resolution=DEFAULT_RESOLUTION, floor=floor)
    in_range = in_range_sections(seen, needed, tempo, duration)
    if not in_range:
        return EnergyReadings(resolution=DEFAULT_RESOLUTION, floor=floor)
    return await _analyze_sections(path, tempo, in_range, floor)


async def _analyze_sections(
    path: str,
    tempo: TempoMap,
    in_range: list[tuple[str, dict[str, Any]]],
    floor: float | None,
) -> EnergyReadings:
    request = {
        "path": path,
        "mode": "loudness",
        "sections": [
            {"name": tag, "startBeat": float(sec["startBeat"]), "endBeat": float(sec["endBeat"])}
            for tag, sec in in_range
        ],
        **tempo_to_args(tempo, include_offset=True),
    }
    try:
        analyzed = await offline.analyze(request)
    except BridgeError as exc:
        return EnergyReadings(error_reason=str(exc.error["reason"]))
    resolution = float((analyzed.get("resolution") or {}).get("integratedLufs", DEFAULT_RESOLUTION))
    by_tag = dict(in_range)
    measured: dict[tuple[str, float], float | None] = {}
    for row in analyzed.get("sections", ()):
        sec = by_tag[row["name"]]
        measured[(str(sec["name"]), float(sec["startBeat"]))] = row["integratedLufs"]
    return EnergyReadings(sections=measured, resolution=resolution, floor=floor)


def section_lufs(readings: EnergyReadings, section: dict[str, Any]) -> float | str:
    key = (str(section["name"]), float(section["startBeat"]))
    if key not in readings.sections:
        return "not_rendered"
    value = readings.sections[key]
    return "silent" if value is None else float(value)


def resolve_pair(
    c: Context, name: str, other: str, id: str, base: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, Any]] | dict[str, Any]:
    found = {n: [s for s in c.view["sections"] if s["name"] == n] for n in (name, other)}
    if lost := [n for n, rows in found.items() if not rows]:
        return finding(id, LEVEL, "missing", **base, missing=lost)
    if shared := [n for n, rows in found.items() if len(rows) > 1]:
        refs = [r["marker"] for n in shared for r in found[n]]
        return finding(id, LEVEL, "ambiguous", **base, candidates=refs, refs={"markers": refs})
    return found[name][0], found[other][0]


def energy_finding(c: Context, want: dict[str, Any]) -> dict[str, Any] | None:
    name, other = want["section"], want["vsSection"]
    low, high = want["deltaLu"]
    id = f"energy.{name}-vs-{other}"
    base = {
        "path": "energy",
        "expected": {"section": name, "vsSection": other, "deltaLu": [low, high]},
        "source": want.get("source"),
    }
    resolved = resolve_pair(c, name, other, id, base)
    if isinstance(resolved, dict):
        return resolved
    readings = c.reads.energy
    if readings is None:
        return None
    first, second = resolved
    bar = round(first["startBar"])
    if readings.error_reason is not None:
        return finding(id, LEVEL, "unknown", **base, bar=bar, reason=readings.error_reason)
    first_val, second_val = section_lufs(readings, first), section_lufs(readings, second)
    if isinstance(first_val, str) or isinstance(second_val, str):
        reason = first_val if isinstance(first_val, str) else str(second_val)
        actual = {
            name: None if isinstance(first_val, str) else first_val,
            other: None if isinstance(second_val, str) else second_val,
        }
        return finding(id, LEVEL, "unknown", **base, bar=bar, reason=reason, actual=actual)
    delta = round(first_val - second_val, DECIMALS)
    slack = round(2 * max(readings.resolution, readings.floor or 0.0), DECIMALS)
    stat = Stat(min=low - slack, max=high + slack, median=(low + high) / 2, n=1)
    row = against({"energy": delta}, {"energy": stat})[0]
    if row.verdict == "in":
        return None
    return finding(
        id,
        LEVEL,
        "different",
        **base,
        bar=bar,
        actual={"deltaLu": delta, "lufs": {name: first_val, other: second_val}},
        tolerance=slack,
        verdict=row.verdict,
        deviationLu=round(row.distance, DECIMALS),
    )


def energy_findings(c: Context) -> None:
    for want in c.intent["energy"]:
        found = energy_finding(c, want)
        if found is not None and (found["bar"] is None or c.scope.bar(found["bar"])):
            c.add(found)

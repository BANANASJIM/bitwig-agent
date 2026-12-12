"""The measurements of one stem, through audio.analyze: loudness over the phrase, which keys sound, the tail."""

from __future__ import annotations

import statistics
from collections.abc import Mapping
from typing import Any

from bitwig_agent.analysis_tree import audio_compare
from bitwig_agent.audio import pipewire


def requests(plan: Mapping[str, Any], tempo: Mapping[str, Any], file_end: float) -> dict[str, dict[str, Any]]:
    """The audio.analyze arguments of each mode of one stem, spans in beats of the render."""
    start, end = plan["loudness"]
    out: dict[str, dict[str, Any]] = {"loudness": {**tempo, "startBeat": start, "endBeat": end}}
    if plan["hits"]:
        first, last = plan["scan_span"]
        out["hits"] = {**tempo, "hits": plan["hits"], "startBeat": first, "endBeat": last, "maxHits": 0}
    if file_end > plan["end"]:
        out["level"] = {**tempo, "startBeat": plan["end"], "endBeat": file_end}
    return out


def analyze_stem(path: str, modes: Mapping[str, dict[str, Any]]) -> dict[str, Any]:
    """The audio.analyze result of each mode, as a pool worker measures one file."""
    return {
        mode: pipewire.analyze_sync(audio_compare.analyze_params({**params, "path": path, "mode": mode}))
        for mode, params in modes.items()
    }


def summarize(found: Mapping[str, Any]) -> dict[str, Any]:
    """The fields of an item's row that the measurements give."""
    from bitwig_agent.audio.analysis import QUIET_RMS  # noqa: PLC0415 - numpy is the optional audio extra

    loud = found["loudness"]
    row: dict[str, Any] = {
        "loudness": {
            "integratedLufs": loud["integratedLufs"],
            "truePeakDbtp": loud["truePeakDbtp"],
            "lra": loud["loudnessRangeLu"],
        }
    }
    keys: list[int] = []
    if "hits" in found:
        pads = found["hits"]["pads"]
        keys = sorted(p["key"] for p in pads if p["detected"])
        attacks = [p["features"]["attackMs"] for p in pads if p["detected"] and "attackMs" in p.get("features", {})]
        row["soundingKeys"] = keys
        row["detectedHits"] = found["hits"]["detectedCount"]
        if keys:
            row["range"] = {"low": keys[0], "high": keys[-1]}
        if attacks:
            row["attackMs"] = statistics.median(attacks)
    row["silent"] = loud["integratedLufs"] is None and not keys
    if "level" in found and found["level"]["windows"]:
        row["tailCut"] = found["level"]["windows"][-1]["rms"] >= QUIET_RMS
    return row

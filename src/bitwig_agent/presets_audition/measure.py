"""The measurements of one stem, through audio.analyze: loudness over the phrase and over the sweep, the level of each
sweep note's window against the pre-roll's noise floor, and the tail."""

from __future__ import annotations

import math
import statistics
from collections.abc import Mapping
from typing import Any

from bitwig_agent.audio import pipewire
from bitwig_agent.protocol.presets import ATTACK_WINDOW_SECONDS, ATTACK_WITHIN_DB, SCAN_MARGIN_DB, SCAN_SILENCE_DB

PHRASE, SCAN = "phrase", "scan"
LOUDNESS, SCAN_LOUDNESS, NOTES, FLOOR, TAIL = "loudness", "loudness:scan", "level:notes", "level:floor", "level"


def span(tempo: Mapping[str, Any], start: float, end: float) -> dict[str, Any]:
    return {**tempo, "startBeat": start, "endBeat": end}


def requests(plan: Mapping[str, Any], tempo: Mapping[str, Any], file_end: float) -> dict[str, dict[str, Any]]:
    """The audio.analyze arguments of each measurement of one stem, spans in beats of the render."""
    out: dict[str, dict[str, Any]] = {}
    if plan["phrase"]:
        out[LOUDNESS] = span(tempo, *plan["phrase"])
    if plan["scan_span"]:
        out[SCAN_LOUDNESS] = span(tempo, *plan["scan_span"])
        out[NOTES] = {
            **tempo,
            "windowSeconds": ATTACK_WINDOW_SECONDS,
            "sections": [
                {"name": f"key{w['key']}", "startBeat": w["start"], "endBeat": w["end"]} for w in plan["windows"]
            ],
        }
    if plan["floor"]:
        out[FLOOR] = span(tempo, *plan["floor"])
    if file_end > plan["end"]:
        out[TAIL] = span(tempo, plan["end"], file_end)
    return out


def loudness_of(found: Mapping[str, Any]) -> tuple[Mapping[str, Any], str]:
    """The loudness an item is judged by and where it was measured: the phrase, or the sweep when the phrase is silent
    or absent."""
    phrase, scan = found.get(LOUDNESS), found.get(SCAN_LOUDNESS)
    if phrase is not None and (phrase["integratedLufs"] is not None or scan is None):
        return phrase, PHRASE
    assert scan is not None
    return scan, SCAN


def db(rms: float) -> float:
    return float(20 * math.log10(rms)) if rms > 0 else -math.inf


def attack_ms(windows: list[dict[str, Any]]) -> float:
    """Milliseconds from the start of a note's window to the first of its windows within ATTACK_WITHIN_DB of its
    loudest."""
    top: float = max(w["rmsDb"] for w in windows if w["rmsDb"] is not None)
    first = next(w for w in windows if w["rmsDb"] is not None and w["rmsDb"] >= top - ATTACK_WITHIN_DB)
    return float(round((first["t"] - windows[0]["t"]) * 1000, 1))


def sounding(found: Mapping[str, Any]) -> dict[str, Any]:
    """Which sweep notes sound: a key sounds when its window's level is SCAN_MARGIN_DB above the noise floor, the level
    of the pre-roll or SCAN_SILENCE_DB, whichever is louder."""
    measured = found[FLOOR]["rmsDb"] if FLOOR in found else None
    floor_db = SCAN_SILENCE_DB if measured is None else max(measured, SCAN_SILENCE_DB)
    threshold = floor_db + SCAN_MARGIN_DB
    rows = {int(s["name"].removeprefix("key")): s for s in found[NOTES]["sections"]}
    keys = sorted(k for k, s in rows.items() if s["rmsDb"] is not None and s["rmsDb"] >= threshold)
    out: dict[str, Any] = {
        "soundingKeys": keys,
        "noiseFloorDb": round(floor_db, 2),
        "keyLevelsDb": {str(k): None if s["rmsDb"] is None else round(s["rmsDb"], 1) for k, s in sorted(rows.items())},
    }
    if keys:
        out["range"] = {"low": keys[0], "high": keys[-1]}
        out["attackMs"] = statistics.median(attack_ms(rows[k]["windows"]) for k in keys)
    return out


def summarize(found: Mapping[str, Any]) -> dict[str, Any]:
    """The fields of an item's row that the measurements give."""
    loud, source = loudness_of(found)
    row: dict[str, Any] = {
        "loudness": {
            "integratedLufs": loud["integratedLufs"],
            "truePeakDbtp": loud["truePeakDbtp"],
            "lra": loud["loudnessRangeLu"],
        },
        "loudnessSource": source,
    }
    keys: list[int] = []
    if NOTES in found:
        row.update(sounding(found))
        keys = row["soundingKeys"]
    row["silent"] = loud["integratedLufs"] is None and not keys
    if TAIL in found and found[TAIL]["windows"]:
        row["tailCut"] = found[TAIL]["windows"][-1]["rms"] >= pipewire.load_analysis().QUIET_RMS
    return row


def warnings(row: Mapping[str, Any]) -> list[str]:
    """What a reader of the row should know about how it was measured."""
    out = []
    if row.get("identity") == "mismatch":
        out.append(f"The device reports preset {row['presetName']!r}, not the requested file.")
    if row["loudnessSource"] == SCAN and row["plan"]["phrase"]:
        out.append(
            "The phrase is silent on this instrument: loudness is measured over the sweep, silent keys gated out."
        )
    if row.get("tailCut"):
        out.append("The render ended while the sound was still ringing: raise tailBeats.")
    return out

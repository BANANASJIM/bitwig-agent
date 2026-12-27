"""The measurements of one stem, through audio.analyze: loudness over the phrase and over the sweep, the level of each
sweep note's window against the pre-roll's noise floor, and the tail."""

from __future__ import annotations

import math
import statistics
from collections.abc import Mapping
from typing import Any

from bitwig_agent.protocol.presets import (
    ATTACK_WINDOW_SECONDS,
    ATTACK_WITHIN_DB,
    SCAN_MARGIN_DB,
    SCAN_SILENCE_DB,
    TAIL_WINDOW_SECONDS,
)

PHRASE, SCAN = "phrase", "scan"
LOUDNESS, SCAN_LOUDNESS = "loudness", "loudness:scan"
PHRASE_LEFT, PHRASE_RIGHT = "level:phrase-left", "level:phrase-right"
NOTES_LEFT, NOTES_RIGHT = "level:notes-left", "level:notes-right"
ATTACK_LEFT, ATTACK_RIGHT = "level:attack-left", "level:attack-right"
FLOOR_LEFT, FLOOR_RIGHT = "level:floor-left", "level:floor-right"
TAIL_LEFT, TAIL_RIGHT = "level:tail-left", "level:tail-right"


def span(tempo: Mapping[str, Any], start: float, end: float) -> dict[str, Any]:
    return {**tempo, "startBeat": start, "endBeat": end}


def _stereo_pair(base: Mapping[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    return {**base, "channel": "left"}, {**base, "channel": "right"}


def _note_end(window: Mapping[str, Any], scan_duration: float | None) -> float:
    if "note_end" in window:
        return float(window["note_end"])
    if scan_duration is not None:
        return min(float(window["end"]), float(window["start"]) + float(scan_duration))
    return float(window["end"])


def requests(plan: Mapping[str, Any], tempo: Mapping[str, Any], tail_beats: float) -> dict[str, dict[str, Any]]:
    """The audio.analyze arguments of each measurement of one stem, spans in beats of the render; stereo-sensitive
    level checks run on left and right independently so opposite-polarity signals never cancel."""
    out: dict[str, dict[str, Any]] = {}
    if plan["phrase"]:
        phrase = span(tempo, *plan["phrase"])
        out[LOUDNESS] = phrase
        out[PHRASE_LEFT], out[PHRASE_RIGHT] = _stereo_pair(phrase)
    if plan["scan_span"]:
        out[SCAN_LOUDNESS] = span(tempo, *plan["scan_span"])
        notes = {
            **tempo,
            "sections": [
                {"name": f"key{w['key']}", "startBeat": w["start"], "endBeat": w["end"]} for w in plan["windows"]
            ],
        }
        out[NOTES_LEFT], out[NOTES_RIGHT] = _stereo_pair(notes)
        scan_duration = plan.get("scan_duration")
        attack = {
            **tempo,
            "windowSeconds": ATTACK_WINDOW_SECONDS,
            "sections": [
                {"name": f"key{w['key']}", "startBeat": w["start"], "endBeat": _note_end(w, scan_duration)}
                for w in plan["windows"]
            ],
        }
        out[ATTACK_LEFT], out[ATTACK_RIGHT] = _stereo_pair(attack)
    if plan["floor"]:
        out[FLOOR_LEFT], out[FLOOR_RIGHT] = _stereo_pair(span(tempo, *plan["floor"]))
    if tail_beats > 0:
        tail = {**span(tempo, plan["end"], plan["end"] + tail_beats), "windowSeconds": TAIL_WINDOW_SECONDS}
        out[TAIL_LEFT], out[TAIL_RIGHT] = _stereo_pair(tail)
    return out


def _max_db(*values: float | None) -> float | None:
    present = [float(v) for v in values if v is not None]
    return max(present) if present else None


def _pair_rms_db(found: Mapping[str, Any], left_key: str, right_key: str) -> float | None:
    if left_key not in found and right_key not in found:
        return None
    left = found[left_key]["rmsDb"] if left_key in found else None
    right = found[right_key]["rmsDb"] if right_key in found else None
    return _max_db(left, right)


def _peak_audible(entry: Mapping[str, Any] | None, threshold: float) -> bool:
    peak = None if entry is None else entry.get("truePeakDbtp")
    return peak is not None and float(peak) >= threshold


def _phrase_audible(found: Mapping[str, Any], threshold: float) -> bool:
    phrase = found.get(LOUDNESS)
    if phrase is None:
        return False
    if phrase["integratedLufs"] is not None:
        return True
    if PHRASE_LEFT in found or PHRASE_RIGHT in found:
        level = _pair_rms_db(found, PHRASE_LEFT, PHRASE_RIGHT)
        return level is not None and level >= threshold
    return _peak_audible(phrase, threshold)


def loudness_of(found: Mapping[str, Any]) -> tuple[Mapping[str, Any], str]:
    """The loudness an item is judged by and where it was measured: the phrase, or the sweep when the phrase lacks
    integrated LUFS and the sweep has it (or the phrase is silent/absent)."""
    phrase, scan = found.get(LOUDNESS), found.get(SCAN_LOUDNESS)
    if phrase is not None:
        if phrase["integratedLufs"] is not None or scan is None:
            return phrase, PHRASE
        if scan["integratedLufs"] is None and _phrase_audible(found, noise_floor_db(found) + SCAN_MARGIN_DB):
            return phrase, PHRASE
    assert scan is not None
    return scan, SCAN


def attack_ms(windows: list[dict[str, Any]], *, min_db: float | None = None) -> float | None:
    """Milliseconds from the start of a note's window to the first of its windows within ATTACK_WITHIN_DB of its
    loudest; None when no window rises to min_db (or all windows are silent)."""
    levels = [float(w["rmsDb"]) for w in windows if w["rmsDb"] is not None]
    if not levels:
        return None
    top = max(levels)
    if min_db is not None and top < min_db:
        return None
    first = next(w for w in windows if w["rmsDb"] is not None and w["rmsDb"] >= top - ATTACK_WITHIN_DB)
    return float(round((first["t"] - windows[0]["t"]) * 1000, 1))


def noise_floor_db(found: Mapping[str, Any]) -> float:
    """The louder channel's level over the pre-roll, or SCAN_SILENCE_DB when quieter or not measured."""
    measured = _pair_rms_db(found, FLOOR_LEFT, FLOOR_RIGHT)
    return SCAN_SILENCE_DB if measured is None else max(measured, SCAN_SILENCE_DB)


def _stereo_windows(left: list[dict[str, Any]], right: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{"t": a["t"], "rmsDb": _max_db(a["rmsDb"], b["rmsDb"])} for a, b in zip(left, right, strict=True)]


def release(found: Mapping[str, Any]) -> dict[str, Any]:
    """Where the sound after the stem's last note falls to the noise floor plus SCAN_MARGIN_DB on its louder channel:
    the seconds it rings after the tail began, the length of the file that keeps it, and whether it still rang in the
    last window of the tail."""
    left, right = found[TAIL_LEFT], found[TAIL_RIGHT]
    limit = noise_floor_db(found) + SCAN_MARGIN_DB
    levels = [
        max((d for d in (a["rmsDb"], b["rmsDb"]) if d is not None), default=-math.inf)
        for a, b in zip(left["windows"], right["windows"], strict=True)
    ]
    ringing = [i for i, level in enumerate(levels) if level >= limit]
    begin = left["windows"][0]["t"]
    ends = begin if not ringing else min(left["windows"][ringing[-1]]["t"] + left["windowSeconds"], left["endSeconds"])
    return {
        "releaseSeconds": round(ends - begin, 2),
        "fileSeconds": round(ends, 3),
        "tailCut": bool(ringing) and ringing[-1] == len(levels) - 1,
    }


def _sections_by_key(envelope: Mapping[str, Any]) -> dict[int, dict[str, Any]]:
    return {int(s["name"].removeprefix("key")): s for s in envelope["sections"]}


def _key_levels(found: Mapping[str, Any]) -> dict[int, float | None]:
    left = _sections_by_key(found[NOTES_LEFT])
    right = _sections_by_key(found[NOTES_RIGHT])
    return {k: _max_db(left[k]["rmsDb"], right[k]["rmsDb"]) for k in sorted(left)}


def _attack_windows(found: Mapping[str, Any], key: int) -> list[dict[str, Any]]:
    left = _sections_by_key(found[ATTACK_LEFT])[key]["windows"]
    right = _sections_by_key(found[ATTACK_RIGHT])[key]["windows"]
    return _stereo_windows(left, right)


def sounding(found: Mapping[str, Any]) -> dict[str, Any]:
    """Which sweep notes sound: a key sounds when its window's level on either channel is SCAN_MARGIN_DB above the
    noise floor, the level of the pre-roll or SCAN_SILENCE_DB, whichever is louder. Attack is measured on the note-on
    interval only."""
    floor_db = noise_floor_db(found)
    threshold = floor_db + SCAN_MARGIN_DB
    levels = _key_levels(found)
    keys = sorted(k for k, level in levels.items() if level is not None and level >= threshold)
    out: dict[str, Any] = {
        "soundingKeys": keys,
        "noiseFloorDb": round(floor_db, 2),
        "keyLevelsDb": {str(k): None if level is None else round(level, 1) for k, level in levels.items()},
    }
    if keys:
        out["range"] = {"low": keys[0], "high": keys[-1]}
        attacks = [a for k in keys if (a := attack_ms(_attack_windows(found, k), min_db=threshold)) is not None]
        if attacks:
            out["attackMs"] = statistics.median(attacks)
    return out


def summarize(found: Mapping[str, Any]) -> dict[str, Any]:
    """The fields of an item's row that the measurements give."""
    loud, source = loudness_of(found)
    threshold = noise_floor_db(found) + SCAN_MARGIN_DB
    row: dict[str, Any] = {
        "loudness": {
            "integratedLufs": loud["integratedLufs"],
            "truePeakDbtp": loud["truePeakDbtp"],
            "lra": loud["loudnessRangeLu"],
        },
        "loudnessSource": source,
    }
    keys: list[int] = []
    has_notes = NOTES_LEFT in found and NOTES_RIGHT in found
    if has_notes:
        row.update(sounding(found))
        keys = row["soundingKeys"]
    has_signal = (
        loud["integratedLufs"] is not None
        or bool(keys)
        or _phrase_audible(found, threshold)
        or (not has_notes and _peak_audible(found.get(SCAN_LOUDNESS), threshold))
    )
    row["silent"] = not has_signal
    if TAIL_LEFT in found and found[TAIL_LEFT]["windows"]:
        row.update(release(found))
    return row


def warnings(row: Mapping[str, Any], tail_beats: float) -> list[str]:
    """What a reader of the row should know about how it was measured."""
    out = []
    if row["loudnessSource"] == SCAN and row["plan"]["phrase"]:
        out.append(
            "The phrase is silent on this instrument: loudness is measured over the sweep, silent keys gated out."
        )
    if row.get("tailCut"):
        out.append(
            f"The release outlasted the {tail_beats:g}-beat tail and the render ended while the sound was still "
            f"ringing: raise tailBeats above {tail_beats:g}."
        )
    return out

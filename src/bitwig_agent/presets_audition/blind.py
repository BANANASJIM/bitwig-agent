"""Blind runs: the anonymous label of each item, the key file that maps labels back, and the rows and result a reader
sees before the reveal. The manifest still names everything; blindness is a presentation discipline."""

from __future__ import annotations

import hashlib
import json
from pathlib import PurePath
from typing import Any

from bitwig_agent.core.fs import atomic_write_text
from bitwig_agent.presets_audition.manifest import Manifest

KEY = "key.json"
SHOWN = (
    "label",
    "outcome",
    "reason",
    "message",
    "step",
    "verification",
    "file",
    "matchedFile",
    "gainDb",
    "silent",
    "loudness",
    "loudnessSource",
    "soundingKeys",
    "noiseFloorDb",
    "keyLevelsDb",
    "range",
    "attackMs",
    "tailCut",
    "releaseSeconds",
    "fileSeconds",
    "scanSource",
    "scanVelocity",
    "scanDuration",
    "warnings",
)
KEPT = (
    "outcome",
    "reason",
    "verification",
    "runId",
    "folder",
    "cost",
    "original",
    "items",
    "truncated",
    "stored",
    "job",
)
LEFT = "Inspect with tracks.list; still to look for: "
IDENTIFYING = ("requested", "track", "source", "device", "presetName", "identity", "automation")
PLAN_FIELDS = (
    ("scanSource", "source"),
    ("scanVelocity", "scan_velocity"),
    ("scanDuration", "scan_duration"),
)


def labels(run_id: str, count: int) -> list[int]:
    """1..count in an order drawn from the run id, so it is the same on every resume and the request order does not
    show in it."""
    order = sorted(range(count), key=lambda i: hashlib.sha256(f"{run_id}:{i}".encode()).hexdigest())
    return [order.index(i) + 1 for i in range(count)]


def write_key(manifest: Manifest) -> None:
    atomic_write_text(
        manifest.folder / KEY,
        json.dumps(
            {
                f"{row['label']:02d}": {"index": row["index"], **{k: row[k] for k in IDENTIFYING if k in row}}
                for row in sorted(manifest.rows, key=lambda r: r["label"])
            }
        ),
    )


def tag(row: dict[str, Any]) -> str:
    return f"item {row['label']:02d}"


def row_view(row: dict[str, Any]) -> dict[str, Any]:
    """A row as a blind reader sees it: its measurements, and for an item that did not end applied only how it ended,
    in words that name nothing."""
    out = {k: row[k] for k in SHOWN if k in row}
    plan = row.get("plan")
    if isinstance(plan, dict):
        for out_key, plan_key in PLAN_FIELDS:
            if out_key not in out and plan.get(plan_key) is not None:
                out[out_key] = plan[plan_key]
    if "message" in out:
        out["message"] = (
            f"{tag(row).capitalize()} ended {out.get('reason', out['outcome'])}; the manifest has the text."
        )
    out.pop("step", None)
    return out


def names(row: dict[str, Any]) -> list[str]:
    """What names an item: the name and file of a requested preset, the preset its device reports, and the id and name
    of its track and of the track it was copied from."""
    requested = row["requested"]
    path = (requested.get("insert") or {}).get("path")
    found = [requested.get("name"), row.get("presetName"), path, path and PurePath(path).stem]
    for track in (row.get("track"), row.get("source"), requested.get("track")):
        found += [] if track is None else [track["id"], track["name"]]
    return [n for n in found if n]


def hide(text: str, manifest: Manifest) -> str:
    """text with everything that names an item replaced by the item's tag, the longest names first."""
    for row in manifest.rows:
        for name in sorted(names(row), key=len, reverse=True):
            text = text.replace(name, tag(row))
    return text


def entries(found: list[dict[str, Any]], manifest: Manifest) -> list[dict[str, Any]]:
    """Cleanup entries by item tag instead of track ref or step."""
    by_track = {r["track"]["id"]: r for r in manifest.rows if "track" in r}
    by_index = {r["index"]: r for r in manifest.rows}
    out = []
    for entry in found:
        row = by_track[entry["track"]["id"]] if "track" in entry else by_index[entry["item"]]
        out.append({"item": row["label"], **{k: v for k, v in entry.items() if k in ("reason", "next")}})
    return sorted(out, key=lambda e: e["item"])


def conceal(result: dict[str, Any], manifest: Manifest) -> dict[str, Any]:
    """A result that names no item: the keys that carry no name, cleanup and warnings by item tag, the host's own
    words about a failure replaced by neutral ones, and the key file's path."""
    out = {k: result[k] for k in KEPT if k in result}
    if out.get("outcome") not in (None, "applied") and "message" in result:
        out["message"] = f"The run ended {out['outcome']}; the manifest has the text."
    if following := result.get("next"):
        follow = f"presets.audition run={manifest.data['runId']}"
        named = following.startswith((follow, LEFT))
        out["next"] = following if named else f"{follow} reveal=true names the items."
    if "warnings" in result:
        out["warnings"] = [hide(w, manifest) for w in result["warnings"]]
    if "cleanup" in result:
        cleanup = result["cleanup"]
        out["cleanup"] = {
            "deleted": len(cleanup["deleted"]),
            "unknown": entries(cleanup["unknown"], manifest),
            "refused": entries(cleanup.get("refused", []), manifest),
            "leftovers": entries(cleanup["leftovers"], manifest),
        }
    for key in ("kept", "tracks"):
        if key in result:
            out[f"{key}Count"] = len(result[key])
    return {**out, "blind": True, "key": str(manifest.folder / KEY)}

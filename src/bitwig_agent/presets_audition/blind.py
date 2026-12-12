"""Blind runs: the anonymous label of each item, the key file that maps labels back, and the rows and result a reader
sees before the reveal. The manifest still names everything; blindness is a presentation discipline."""

from __future__ import annotations

import hashlib
import json
from typing import Any

from bitwig_agent.analysis_tree import cache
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
IDENTIFYING = ("requested", "track", "source", "device", "presetName", "identity", "automation")


def labels(run_id: str, count: int) -> list[int]:
    """1..count in an order drawn from the run id, so it is the same on every resume and the request order does not
    show in it."""
    order = sorted(range(count), key=lambda i: hashlib.sha256(f"{run_id}:{i}".encode()).hexdigest())
    return [order.index(i) + 1 for i in range(count)]


def write_key(manifest: Manifest) -> None:
    cache.write_atomic(
        manifest.folder / KEY,
        json.dumps(
            {
                f"{row['label']:02d}": {"index": row["index"], **{k: row[k] for k in IDENTIFYING if k in row}}
                for row in sorted(manifest.rows, key=lambda r: r["label"])
            }
        ),
    )


def row_view(row: dict[str, Any]) -> dict[str, Any]:
    return {k: row[k] for k in SHOWN if k in row}


def conceal(result: dict[str, Any], manifest: Manifest) -> dict[str, Any]:
    """A result without the refs and paths that name an item: counts in their place, and the key file's path."""
    out = {k: v for k, v in result.items() if k not in ("manifest", "kept", "tracks")}
    for key in ("kept", "tracks"):
        if key in result:
            out[f"{key}Count"] = len(result[key])
    if "cleanup" in result:
        out["cleanup"] = {**result["cleanup"], "deleted": len(result["cleanup"]["deleted"])}
    return {**out, "blind": True, "key": str(manifest.folder / KEY)}

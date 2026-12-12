"""Equal-loudness copies: every sounding stem lowered to the quietest one, never raised, so none clips."""

from __future__ import annotations

import importlib
from collections.abc import Sequence
from pathlib import Path
from types import ModuleType
from typing import Any

from bitwig_agent.audio import pipewire

SUFFIX = "-matched"


def gain_module() -> ModuleType:
    pipewire.load_analysis()
    return importlib.import_module("bitwig_agent.audio.gain")


def target_lufs(rows: Sequence[dict[str, Any]]) -> float | None:
    """The integrated loudness of the quietest sounding stem."""
    levels = [r["loudness"]["integratedLufs"] for r in rows if _measured(r)]
    return min(levels) if levels else None


def _measured(row: dict[str, Any]) -> bool:
    return not row["silent"] and row["loudness"]["integratedLufs"] is not None


def write_copies(rows: Sequence[dict[str, Any]]) -> None:
    """matchedFile and gainDb on each measured row; the copy sits beside the stem."""
    goal = target_lufs(rows)
    for row in rows:
        if goal is None or not _measured(row):
            continue
        gain = round(goal - row["loudness"]["integratedLufs"], 2)
        source = Path(row["file"])
        target = source.with_name(f"{source.stem}{SUFFIX}{source.suffix}")
        gain_module().attenuate(source, gain, target)
        row.update(matchedFile=str(target), gainDb=gain)

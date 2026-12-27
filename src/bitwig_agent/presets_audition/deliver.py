"""The stems a run hands over: each rendered file cut where its release ended, named by its number or, in a blind run,
by its label; the render folder keeps the full files."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from bitwig_agent.presets_audition.match import gain_module

STEMS = "stems"


def name_of(row: Mapping[str, Any], rendered: Path, blind: bool) -> str:
    return f"{row['label']:02d}{rendered.suffix}" if blind else f"stem-{row['index'] + 1:02d}{rendered.suffix}"


def write(rows: Sequence[dict[str, Any]], rendered: Mapping[str, Path], folder: Path, blind: bool) -> None:
    """The file of each row: its rendered file up to fileSeconds (all of it without a measured tail)."""
    target = folder / STEMS
    target.mkdir(exist_ok=True)
    for row in rows:
        source = rendered[str(row["index"])]
        made = target / name_of(row, source, blind)
        seconds = row.get("fileSeconds")
        if isinstance(seconds, (int, float)) and not isinstance(seconds, bool) and seconds <= 0:
            seconds = 1e-6
        gain_module().trim(source, seconds, made)
        row["file"] = str(made)

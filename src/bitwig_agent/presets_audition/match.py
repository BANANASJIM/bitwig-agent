"""Equal-loudness copies: every sounding stem lowered to the quietest one, never raised, so none clips."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

SUFFIX = "-matched"


def target_lufs(rows: Sequence[dict[str, Any]]) -> float | None:
    """The integrated loudness of the quietest sounding stem."""
    levels = [r["loudness"]["integratedLufs"] for r in rows if _measured(r)]
    return min(levels) if levels else None


def _measured(row: dict[str, Any]) -> bool:
    return not row["silent"] and row["loudness"]["integratedLufs"] is not None


def attenuate(source: Path, gain_db: float, target: Path) -> None:
    import numpy as np  # noqa: PLC0415 - the optional audio extra
    import soundfile as sf  # noqa: PLC0415 - the optional audio extra

    samples, rate = sf.read(source, always_2d=True, dtype="float64")
    sf.write(target, samples * np.float64(10 ** (gain_db / 20)), rate, format="FLAC", subtype="PCM_24")


def write_copies(rows: Sequence[dict[str, Any]]) -> None:
    """matchedFile and gainDb on each measured row; the copy sits beside the stem."""
    goal = target_lufs(rows)
    for row in rows:
        if goal is None or not _measured(row):
            continue
        gain = round(goal - row["loudness"]["integratedLufs"], 2)
        source = Path(row["file"])
        target = source.with_name(f"{source.stem}{SUFFIX}{source.suffix}")
        attenuate(source, gain, target)
        row.update(matchedFile=str(target), gainDb=gain)

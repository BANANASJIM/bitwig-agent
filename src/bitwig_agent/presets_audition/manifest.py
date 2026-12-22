"""manifest.json of a run: every step is written down before the next one starts, so a killed client leaves the state
(refs inserted, the render's job, the cleanup) on disk for `run=`."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from bitwig_agent.core.fs import atomic_write_text

MANIFEST = "manifest.json"
WRITING, DISPATCHING, EXPORTING, RENDERED, DONE = "writing", "dispatching", "exporting", "rendered", "done"


class Manifest:
    def __init__(self, folder: Path, data: dict[str, Any]) -> None:
        self.folder = folder
        self.data = data

    @classmethod
    def create(cls, folder: Path, data: dict[str, Any]) -> Manifest:
        made = cls(folder, data)
        made.save()
        return made

    @classmethod
    def load(cls, folder: Path) -> Manifest:
        return cls(folder, json.loads((folder / MANIFEST).read_text(encoding="utf-8")))

    @property
    def path(self) -> Path:
        return self.folder / MANIFEST

    @property
    def rows(self) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = self.data["items"]
        return rows

    def stage(self, name: str) -> None:
        self.data["stage"] = name
        self.save()

    def save(self) -> None:
        atomic_write_text(self.path, json.dumps(self.data))


def finished(run: Path) -> bool:
    """Whether a run folder is a completed run of this tool: its manifest says done. Anything else, a manifest that is
    missing or unreadable included, is not."""
    try:
        return bool(json.loads((run / MANIFEST).read_text(encoding="utf-8"))["stage"] == DONE)
    except (OSError, ValueError, KeyError):
        return False

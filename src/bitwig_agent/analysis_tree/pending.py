"""pending.json of an unfinished tree run: what `run=` needs to follow a render that outlived its call, kept in the
run folder until result.json is written. It names the call's arguments, the render being waited on (its phase and
job) and the files of the renders already done; a phase that was dispatched without its job seen is never sent again."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from bitwig_agent.core.fs import atomic_write_text

PENDING = "pending.json"
WARMUP, STEMS = "warmup", "render"
REPEATS = 2


def repeat(i: int) -> str:
    return f"repeat{i}"


def phases(calibrate: bool) -> tuple[str, ...]:
    """The renders of a run in order: with calibrate a discarded warm-up, the stems and two repeats of them."""
    return (WARMUP, STEMS, *(repeat(i) for i in range(1, REPEATS + 1))) if calibrate else (STEMS,)


class Pending:
    def __init__(self, run: Path, data: dict[str, Any]) -> None:
        self.run = run
        self.data = data

    @classmethod
    def create(cls, run: Path, run_id: str, args: dict[str, Any], fingerprint: str) -> Pending:
        made = cls(
            run,
            {
                "runId": run_id,
                "args": args,
                "fingerprint": fingerprint,
                "phase": None,
                "job": None,
                "files": {},
                "cost": {"renders": 0, "seconds": 0.0},
            },
        )
        made.save()
        return made

    @classmethod
    def load(cls, run: Path) -> Pending | None:
        path = run / PENDING
        return cls(run, json.loads(path.read_text(encoding="utf-8"))) if path.is_file() else None

    @property
    def run_id(self) -> str:
        return str(self.data["runId"])

    @property
    def files(self) -> dict[str, dict[str, str]]:
        files: dict[str, dict[str, str]] = self.data["files"]
        return files

    def save(self) -> None:
        atomic_write_text(self.run / PENDING, json.dumps(self.data))

    def begin(self, phase: str) -> None:
        """Before a render is sent: a stored run that finds the phase begun and no job never sends it again."""
        self.data.update(phase=phase, job=None)
        self.save()

    def running(self, job: dict[str, Any]) -> None:
        self.data["job"] = job
        self.save()

    def abort(self) -> None:
        """The render was refused before it started: nothing runs, and the phase may be sent again."""
        self.data.update(phase=None, job=None)
        self.save()

    def finish(self, phase: str, files: dict[str, str]) -> None:
        self.files[phase] = files
        self.data.update(phase=None, job=None)
        self.save()

    def carry(self, renders: int, seconds: float) -> None:
        self.data["cost"] = {"renders": renders, "seconds": seconds}
        self.save()

    def close(self) -> None:
        (self.run / PENDING).unlink(missing_ok=True)

"""Where a tree analysis keeps its files: `$XDG_CACHE_HOME/bitwig-agent/analyze-tree/<project>/<runId>/` for the
renders (FLAC, 24-bit) and `tree.json`, and `metrics/` for measurements keyed by the file's sha256, the modes and the
analysis arguments, so a file already measured is not measured again. The project folder is kept under a size cap by
removing the oldest runs."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from bitwig_agent.analysis_tree.compare import Measured

CAP_BYTES = 4 << 30
METRICS = "metrics"


def root(override: str | None = None) -> Path:
    base = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    return Path(override) if override else base / "bitwig-agent" / "analyze-tree"


def project_dir(parent: Path, project: str) -> Path:
    return parent / (re.sub(r"[^\w.-]+", "_", project).strip("._") or "project")


def new_run(project: Path, fingerprint: str) -> tuple[str, Path]:
    """A fresh run folder named by time (to the microsecond) and fingerprint."""
    run_id = f"{datetime.now(UTC):%Y%m%dT%H%M%S%fZ}-{fingerprint[:8]}"
    path = project / run_id
    path.mkdir(parents=True)
    return run_id, path


def sha256(path: Path | str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def fingerprint(*parts: Any) -> str:
    """The SHA-256 of the canonical text of parts (dataclasses and dicts print in a fixed order)."""
    return hashlib.sha256(repr(parts).encode()).hexdigest()


def encode(measured: Measured) -> dict[str, Any]:
    return {
        "values": {"" if scope is None else scope: values for scope, values in measured.values.items()},
        "units": measured.units,
        "resolution": measured.resolution,
    }


def decode(data: Mapping[str, Any]) -> Measured:
    values = {scope or None: values for scope, values in data["values"].items()}
    return Measured(values, dict(data["units"]), dict(data["resolution"]))


def metric_key(file_sha: str, modes: list[str], arguments: Mapping[str, Any]) -> str:
    text = json.dumps([file_sha, modes, arguments], sort_keys=True)
    return hashlib.sha256(text.encode()).hexdigest()


def load_metric(project: Path, key: str) -> Measured | None:
    path = project / METRICS / f"{key}.json"
    return decode(json.loads(path.read_text(encoding="utf-8"))) if path.exists() else None


def store_metric(project: Path, key: str, measured: Measured) -> None:
    folder = project / METRICS
    folder.mkdir(exist_ok=True)
    (folder / f"{key}.json").write_text(json.dumps(encode(measured)), encoding="utf-8")


def size(path: Path) -> int:
    return sum(f.stat().st_size for f in path.rglob("*") if f.is_file())


def prune(project: Path, keep: Path, cap: int = CAP_BYTES) -> list[str]:
    """Remove the oldest run folders (never keep) until the project folder fits the cap; their names."""
    runs = sorted(p for p in project.iterdir() if p.is_dir() and p.name != METRICS and p != keep)
    removed = []
    while runs and size(project) > cap:
        oldest = runs.pop(0)
        shutil.rmtree(oldest)
        removed.append(oldest.name)
    return removed

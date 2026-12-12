"""Where a tree analysis keeps its files: `$XDG_CACHE_HOME/bitwig-agent/analyze-tree/<project>/<runId>/` for the
renders (FLAC, 24-bit) and `tree.json`, and `metrics/` for measurements keyed by the file's sha256, the modes and the
analysis arguments, so a file already measured is not measured again. The project folder is kept under a size cap by
removing the oldest runs."""

from __future__ import annotations

import functools
import hashlib
import json
import os
import re
import shutil
import tempfile
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from importlib import metadata
from pathlib import Path
from typing import Any

CAP_BYTES = 4 << 30
SCHEMA = 2  # the layout of what is stored
METRICS = "metrics"


ANALYZE_TREE = "analyze-tree"


def root(override: str | None = None, name: str = ANALYZE_TREE) -> Path:
    base = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    return Path(override) if override else base / "bitwig-agent" / name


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


@functools.cache
def analyzer_version() -> str:
    """Names the analyzer a measurement came from: the package version, the cache schema and the bytes of the audio
    and analysis code, so a changed metric is never served from an older measurement."""
    base = Path(__file__).resolve().parent.parent
    digest = hashlib.sha256(f"{metadata.version('bitwig-agent')}/{SCHEMA}".encode())
    for folder in ("audio", "analysis"):
        for source in sorted((base / folder).glob("*.py")):
            digest.update(source.read_bytes())
    return digest.hexdigest()


def metric_key(file_sha: str, modes: list[str], arguments: Mapping[str, Any]) -> str:
    text = json.dumps([analyzer_version(), file_sha, modes, arguments], sort_keys=True)
    return hashlib.sha256(text.encode()).hexdigest()


def load_metric(project: Path, key: str) -> dict[str, Any] | None:
    """The audio.analyze envelopes of the measurement, by mode."""
    path = project / METRICS / f"{key}.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def write_atomic(path: Path, text: str) -> None:
    """The file at path, never seen half written."""
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, suffix=".tmp", delete=False) as partial:
        partial.write(text)
    Path(partial.name).replace(path)


def store_metric(project: Path, key: str, results: Mapping[str, Any]) -> None:
    folder = project / METRICS
    folder.mkdir(exist_ok=True)
    write_atomic(folder / f"{key}.json", json.dumps(results))


def find_run(parent: Path, run_id: str) -> Path | None:
    """The folder of a stored run in any project folder under parent."""
    return next(parent.glob(f"*/{run_id}"), None)


def size(path: Path) -> int:
    return sum(f.stat().st_size for f in path.rglob("*") if f.is_file())


def prune(
    project: Path, keep: Path, cap: int = CAP_BYTES, unfinished: Callable[[Path], bool] | None = None
) -> list[str]:
    """Remove the oldest run folders (never keep, never one `unfinished` names) until the project folder fits the cap;
    their names."""
    runs = sorted(
        p
        for p in project.iterdir()
        if p.is_dir() and p.name != METRICS and p != keep and not (unfinished and unfinished(p))
    )
    removed = []
    while runs and size(project) > cap:
        oldest = runs.pop(0)
        shutil.rmtree(oldest)
        removed.append(oldest.name)
    return removed

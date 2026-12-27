"""Where a tree analysis keeps its files: `$XDG_CACHE_HOME/bitwig-agent/analyze-tree/<project>/<runId>/` for the
renders (FLAC, 24-bit) and `tree.json`, and `metrics/` for measurements keyed by the file's sha256, the modes and the
analysis arguments, so a file already measured is not measured again. The project folder is kept under a size cap by
removing the oldest runs."""

from __future__ import annotations

import contextlib
import dataclasses
import errno
import functools
import hashlib
import json
import os
import re
import shutil
import stat
import sys
import unicodedata
from collections.abc import Callable, Iterator, Mapping
from datetime import UTC, datetime
from importlib import metadata
from pathlib import Path
from typing import IO, Any

from bitwig_agent.core.fs import atomic_write_text
from bitwig_agent.errors import bridge_error

if sys.platform == "win32":  # pragma: no cover
    import msvcrt

    def _acquire(stream: IO[bytes]) -> None:
        stream.seek(0)
        try:
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as error:
            if error.errno in (errno.EACCES, errno.EDEADLK):
                raise BlockingIOError from None
            raise

    def _release(stream: IO[bytes]) -> None:
        stream.seek(0)
        msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
else:
    import fcntl

    def _acquire(stream: IO[bytes]) -> None:
        fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def _release(stream: IO[bytes]) -> None:
        pass


CAP_BYTES = 4 << 30
SCHEMA = 2  # the layout of what is stored
METRICS = "metrics"
LOCK = ".lock"


ANALYZE_TREE = "analyze-tree"
_MAX_PROJECT_BYTES = 120
_WINDOWS_RESERVED = frozenset(
    {"CON", "PRN", "AUX", "NUL"} | {f"COM{i}" for i in range(1, 10)} | {f"LPT{i}" for i in range(1, 10)}
)


def root(override: str | None = None, name: str = ANALYZE_TREE) -> Path:
    base = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    return Path(override) if override else base / "bitwig-agent" / name


def _truncate_utf8(text: str, max_bytes: int) -> str:
    raw = text.encode("utf-8")
    return text if len(raw) <= max_bytes else raw[:max_bytes].decode("utf-8", "ignore")


def project_dir(parent: Path, project: str) -> Path:
    normalized = unicodedata.normalize("NFC", project)
    slug = re.sub(r"[^\w.-]+", "_", normalized).strip("._") or "project"
    reserved = slug.split(".", 1)[0].upper() in _WINDOWS_RESERVED
    if reserved:
        slug = f"project_{slug}"
    if reserved or len(slug.encode("utf-8")) > _MAX_PROJECT_BYTES:
        digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:12]
        prefix = _truncate_utf8(slug, _MAX_PROJECT_BYTES - len(digest) - 1).rstrip("._")
        slug = f"{prefix}_{digest}" if prefix else f"project_{digest}"
    return parent / slug


def new_run(project: Path, fingerprint: str) -> tuple[str, Path]:
    """A fresh run folder named by time (to the microsecond) and fingerprint."""
    run_id = f"{datetime.now(UTC):%Y%m%dT%H%M%S%fZ}-{fingerprint[:8]}"
    path = project / run_id
    path.mkdir(parents=True)
    return run_id, path


def sha256(path: Path | str) -> str:
    with open(path, "rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _canonical(value: Any) -> Any:
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {
            "__type__": type(value).__qualname__,
            **{field.name: _canonical(getattr(value, field.name)) for field in dataclasses.fields(value)},
        }
    if isinstance(value, Mapping):
        return {str(k): _canonical(v) for k, v in sorted(value.items(), key=lambda item: str(item[0]))}
    if isinstance(value, set | frozenset):
        items = [_canonical(v) for v in value]
        return sorted(items, key=lambda item: json.dumps(item, sort_keys=True, separators=(",", ":"), default=repr))
    if isinstance(value, list | tuple):
        return [_canonical(v) for v in value]
    if isinstance(value, Path):
        return str(value)
    return value


def fingerprint(*parts: Any) -> str:
    payload = json.dumps(_canonical(parts), sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=repr)
    return hashlib.sha256(payload.encode()).hexdigest()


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


@contextlib.contextmanager
def exclusive(folder: Path, follow: str) -> Iterator[None]:
    """The run folder held by this call alone: a second resume of the same run is refused as busy, so one stored write
    or render is never sent twice."""
    with open(folder / LOCK, "a+b") as stream:
        try:
            _acquire(stream)
        except BlockingIOError:
            raise bridge_error(
                "busy", "Another call is following this run; it was not touched.", f"Wait for it, then {follow}."
            ) from None
        try:
            yield
        finally:
            _release(stream)


def store_metric(project: Path, key: str, results: Mapping[str, Any]) -> None:
    folder = project / METRICS
    folder.mkdir(exist_ok=True)
    atomic_write_text(folder / f"{key}.json", json.dumps(results))


def find_run(parent: Path, run_id: str) -> Path | None:
    """The folder of a stored run in any project folder under parent."""
    return next(parent.glob(f"*/{run_id}"), None)


def _file_size(path: Path) -> int:
    try:
        st = path.stat()
    except FileNotFoundError:
        return 0
    return st.st_size if stat.S_ISREG(st.st_mode) else 0


def size(path: Path) -> int:
    try:
        return sum(_file_size(f) for f in path.rglob("*"))
    except FileNotFoundError:
        return 0


def _is_finished_run(path: Path, keep: Path, finished: Callable[[Path], bool]) -> bool:
    if path.name == METRICS or path == keep:
        return False
    try:
        return path.is_dir() and finished(path)
    except FileNotFoundError:
        return False


def prune(project: Path, keep: Path, finished: Callable[[Path], bool], cap: int = CAP_BYTES) -> list[str]:
    """Remove the oldest run folders `finished` recognises as this tool's own completed runs (never keep, never any
    other folder) until the project folder fits the cap; their names."""
    try:
        entries = list(project.iterdir())
    except FileNotFoundError:
        return []
    runs = sorted(p for p in entries if _is_finished_run(p, keep, finished))
    if not runs:
        return []
    removed: list[str] = []
    total = size(project)
    while runs and total > cap:
        oldest = runs.pop(0)
        oldest_size = size(oldest)
        try:
            shutil.rmtree(oldest)
        except FileNotFoundError:
            total = size(project)
            continue
        total -= oldest_size
        removed.append(oldest.name)
    return removed

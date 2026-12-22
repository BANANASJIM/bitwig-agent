"""Atomic filesystem writes shared across local caches, state files and installation."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path


def atomic_write_bytes(
    path: Path,
    data: bytes,
    *,
    prefix: str = ".tmp-",
    suffix: str = ".tmp",
    fsync: bool = False,
) -> None:
    staging: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(prefix=prefix, suffix=suffix, dir=path.parent, delete=False) as stream:
            staging = Path(stream.name)
            stream.write(data)
            if fsync:
                stream.flush()
                os.fsync(stream.fileno())
        staging.replace(path)
        staging = None
    finally:
        if staging is not None:
            staging.unlink(missing_ok=True)


def atomic_write_text(
    path: Path,
    text: str,
    *,
    prefix: str = ".tmp-",
    suffix: str = ".tmp",
    fsync: bool = False,
) -> None:
    atomic_write_bytes(path, text.encode("utf-8"), prefix=prefix, suffix=suffix, fsync=fsync)

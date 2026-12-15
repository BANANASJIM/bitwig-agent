"""One harness run at a time: a flock whose descriptor the launched Bitwig and the run's link monitor inherit,
plus owner.json.

Two locks in the run directory: the sandbox lock, inherited by the sandbox alone, is free once every sandbox process
is gone; the closing lock is held by a native-down while it closes the run. The monitor ends itself once both are
free, so a crashed Bitwig or an abandoned run still releases the harness lock; a native-down ends the monitor itself
once the run is closed. Either way the next run starts only after that. A waiting native-up blocks in flock, so the
kernel hands the lock over without polling.
"""

import contextlib
import fcntl
import json
import math
import os
import signal
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any


def runtime() -> Path:
    return Path(os.environ["XDG_RUNTIME_DIR"])


def lock_path() -> Path:
    return runtime() / "bitwig-agent-native.lock"


def owner_path() -> Path:
    return runtime() / "bitwig-agent-native-owner.json"


def sandbox_path(run: Path) -> Path:
    return run / "sandbox.lock"


def closing_path(run: Path) -> Path:
    return run / "closing.lock"


def _open(path: Path) -> int:
    return os.open(path, os.O_RDWR | os.O_CREAT, 0o600)


@contextlib.contextmanager
def deadline(seconds: float) -> Iterator[None]:
    """Raise TimeoutError in a blocking call that outlasts seconds (math.inf: never)."""
    if sys.platform == "win32":  # pragma: no cover
        raise RuntimeError("native harness requires Linux")

    def expire(*_: object) -> None:
        raise TimeoutError

    previous = signal.signal(signal.SIGALRM, expire)
    signal.setitimer(signal.ITIMER_REAL, 0 if math.isinf(seconds) else seconds)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


def acquire(wait: float = 0) -> int | None:
    """An open descriptor holding the harness lock, or None when another run still holds it after wait seconds
    (0: do not wait, math.inf: until it is free)."""
    return take(lock_path(), wait)


def take(path: Path, wait: float = 0) -> int | None:
    """An open descriptor holding the lock at path, or None when it is still held after wait seconds."""
    if sys.platform == "win32":  # pragma: no cover
        raise RuntimeError("native harness requires Linux")
    fd = _open(path)
    try:
        if wait:
            with deadline(wait):
                fcntl.flock(fd, fcntl.LOCK_EX)
        else:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except (BlockingIOError, TimeoutError):
        os.close(fd)
        return None
    return fd


def hold(path: Path) -> int:
    """A descriptor holding a new lock at path, for the run's sandbox to inherit."""
    if sys.platform == "win32":  # pragma: no cover
        raise RuntimeError("native harness requires Linux")
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    return fd


def held(path: Path) -> bool:
    if sys.platform == "win32":  # pragma: no cover
        raise RuntimeError("native harness requires Linux")
    fd = _open(path)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    finally:
        os.close(fd)
    return False


def wait_ended(run: Path) -> None:
    """Block until the run's sandbox is gone and no native-down is closing the run, then keep the closing lock until
    this process exits: a native-down that gets the closing lock knows the monitor is not ending itself."""
    if sys.platform == "win32":  # pragma: no cover
        raise RuntimeError("native harness requires Linux")
    sandbox_fd = _open(sandbox_path(run))
    fcntl.flock(sandbox_fd, fcntl.LOCK_EX)
    os.close(sandbox_fd)
    fcntl.flock(_open(closing_path(run)), fcntl.LOCK_EX)


def owner() -> dict[str, Any] | None:
    path = owner_path()
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None


def write_owner(data: dict[str, Any]) -> None:
    owner_path().write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def clear_owner(run: Path) -> None:
    """Remove owner.json only while it names run, so closing one run never takes another run's owner."""
    if (owner() or {}).get("run") == str(run):
        owner_path().unlink()

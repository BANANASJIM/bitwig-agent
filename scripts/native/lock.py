"""One harness run at a time: a flock whose descriptor the launched Bitwig and the run's link monitor inherit,
plus owner.json.

The lock lives as long as any process of the sandbox or the monitor holds the descriptor, so a crash releases it, and
native-down releases it last, by ending the monitor once the run is closed: the next run never starts before that.
A waiting native-up blocks in flock, so the kernel hands the lock over without polling. A second lock in the run
directory, inherited by the sandbox alone, tells native-down when every sandbox process is gone.
"""

import contextlib
import fcntl
import json
import math
import os
import signal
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


def _open(path: Path) -> int:
    return os.open(path, os.O_RDWR | os.O_CREAT, 0o600)


@contextlib.contextmanager
def deadline(seconds: float) -> Iterator[None]:
    """Raise TimeoutError in a blocking call that outlasts seconds (math.inf: never)."""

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
    """An open descriptor holding the lock, or None when another run still holds it after wait seconds
    (0: do not wait, math.inf: until it is free)."""
    fd = _open(lock_path())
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
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    return fd


def held(path: Path) -> bool:
    fd = _open(path)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    finally:
        os.close(fd)
    return False


def owner() -> dict[str, Any] | None:
    path = owner_path()
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None


def write_owner(data: dict[str, Any]) -> None:
    owner_path().write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def clear_owner(run: Path) -> None:
    """Remove owner.json only while it names run, so closing one run never takes another run's owner."""
    if (owner() or {}).get("run") == str(run):
        owner_path().unlink()

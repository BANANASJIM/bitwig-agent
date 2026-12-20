from __future__ import annotations

import os
import re
import subprocess
import time
from collections.abc import Callable
from datetime import datetime

STUDIO = ".app/Contents/MacOS/BitwigStudio"
ELAPSED = re.compile(r"(?:(?:(\d+)-)?(\d+):)?([0-5]\d):([0-5]\d)")


def current_user_id() -> int | None:
    getuid: Callable[[], int] | None = getattr(os, "getuid", None)
    return getuid() if getuid is not None else None


def _elapsed(value: str) -> int:
    match = ELAPSED.fullmatch(value)
    if match is None:
        raise ValueError("missing process age")
    days, hours, minutes, seconds = map(int, match.groups("0"))
    return ((days * 24 + hours) * 60 + minutes) * 60 + seconds


def snapshot(pid: object, parent: object) -> tuple[datetime | None, int | None]:
    if type(pid) is not int or type(parent) is not int or pid <= 1 or parent <= 1 or pid == parent:
        return None, None
    try:
        uid = current_user_id()
        if uid is None:
            return None, None
        result = subprocess.run(
            ["/bin/ps", "-U", str(uid), "-ww", "-o", "pid=,ppid=,etime=,comm="],
            capture_output=True,
            check=True,
            timeout=2,
        )
        now = time.time()
        processes = {}
        for row in result.stdout.decode(errors="replace").splitlines():
            if row.endswith(STUDIO):
                child, ppid, elapsed, executable = row.split(None, 3)
                processes[int(child)] = (int(ppid), elapsed, executable)
        actual_parent, age, host = processes[pid]
        if actual_parent != parent or processes[parent][2] != host or not host.startswith("/"):
            return None, None
        others = set(processes) - {pid, parent}
        launchers = {processes[other][0] for other in others}
        return datetime.fromtimestamp(now - _elapsed(age)), 1 + len(others - launchers)
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, OverflowError):
        return None, None

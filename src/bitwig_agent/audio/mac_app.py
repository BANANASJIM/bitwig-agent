"""Build and launch the local Bitwig Agent Audio.app and serialize access across clients."""

from __future__ import annotations

import contextlib
import errno
import hashlib
import importlib
import os
import platform
import plistlib
import signal
import socket
import stat
import subprocess
import tempfile
import threading
import time
from collections.abc import Iterator
from enum import StrEnum
from pathlib import Path

from bitwig_agent.errors import bridge_error
from bitwig_agent.mac_processes import current_user_id

MINIMUM = (14, 2)
TIMEOUT = 5.0
TERMINATE_TIMEOUT = 1.0
MAX_SOCKET_PATH = 104
PS_FIELDS = 2
SIGKILL: int = getattr(signal, "SIGKILL", 9)
HELPER_EXECUTABLE_SUFFIX = "/Bitwig Agent Audio.app/Contents/MacOS/BitwigAgentAudio"
PERMISSION = (
    "Check System Settings > Privacy & Security > Screen & System Audio Recording for Bitwig Agent Audio. "
    "Allow system audio recording and check Bitwig's stereo output."
)


class LaunchCancelledError(Exception):
    """Raised internally when an in-flight helper build or launch is cancelled."""


class TerminateStatus(StrEnum):
    NOT_ATTEMPTED = "not_attempted"
    TERMINATED = "terminated"
    UNCONFIRMED = "unconfirmed"


def _check_cancelled(cancel: threading.Event | None) -> None:
    if cancel is not None and cancel.is_set():
        raise LaunchCancelledError


def pid_path(socket_path: Path) -> Path:
    return Path(f"{socket_path}.pid")


@contextlib.contextmanager
def _build_lock(cache: Path, cancel: threading.Event | None = None) -> Iterator[None]:
    fcntl = importlib.import_module("fcntl")
    with (cache / "build.lock").open("a", encoding="ascii") as lock:
        if cancel is None:
            fcntl.flock(lock, fcntl.LOCK_EX)
        else:
            while True:
                _check_cancelled(cancel)
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    cancel.wait(0.05)
        yield


def _private(path: Path) -> Path:
    uid = current_user_id()
    if uid is None:
        raise bridge_error("unsupported_platform", "Core Audio needs a user ID to verify private storage.")
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != uid or info.st_mode & 0o077:
        raise bridge_error("not_ready", f"Bitwig Agent needs a private directory owned by this user: {path}")
    return path


def _build_helper_bundle(cache: Path, helper: Path, source: Path, info: bytes, cancel: threading.Event | None) -> None:
    _check_cancelled(cancel)
    subprocess.run(["/usr/bin/xcode-select", "-p"], check=True, capture_output=True, timeout=TIMEOUT)
    _check_cancelled(cancel)
    with tempfile.TemporaryDirectory(dir=cache) as tmp:
        app = Path(tmp) / helper.name
        contents = app / "Contents"
        binary = contents / "MacOS/BitwigAgentAudio"
        binary.parent.mkdir(parents=True)
        (contents / "Info.plist").write_bytes(info)
        subprocess.run(
            [
                "/usr/bin/xcrun",
                "clang",
                "-mmacosx-version-min=14.2",
                "-fobjc-arc",
                "-O2",
                "-framework",
                "Foundation",
                "-framework",
                "CoreAudio",
                "-framework",
                "AudioToolbox",
                str(source),
                "-o",
                str(binary),
            ],
            check=True,
            capture_output=True,
            timeout=30,
        )
        _check_cancelled(cancel)
        subprocess.run(
            ["/usr/bin/codesign", "--force", "--sign", "-", str(app)],
            check=True,
            capture_output=True,
            timeout=TIMEOUT,
        )
        _check_cancelled(cancel)
        try:
            app.replace(helper)
        except OSError as exc:
            if exc.errno not in (errno.ENOTEMPTY, errno.EEXIST) or not helper.is_dir():
                raise


def _helper(cancel: threading.Event | None = None) -> Path:
    version = platform.mac_ver()[0]
    if not version or tuple(map(int, version.split(".")[:2])) < MINIMUM:
        raise bridge_error("unsupported_platform", "Core Audio process taps require macOS 14.2 or later.")
    source = Path(__file__).with_name("coreaudio.m")
    info = plistlib.dumps(
        {
            "CFBundleIdentifier": "dev.bitwigagent.audio",
            "CFBundleName": "Bitwig Agent Audio",
            "CFBundleDisplayName": "Bitwig Agent Audio",
            "CFBundleExecutable": "BitwigAgentAudio",
            "CFBundlePackageType": "APPL",
            "CFBundleVersion": "1",
            "LSUIElement": True,
            "NSAudioCaptureUsageDescription": "Capture only the selected Bitwig Studio audio engine for analysis.",
        }
    )
    digest = hashlib.sha256(source.read_bytes() + info + platform.machine().encode()).hexdigest()
    cache = _private(Path.home() / "Library/Caches/bitwig-agent/audio" / digest)
    helper = cache / "Bitwig Agent Audio.app"
    if helper.is_dir():
        return helper
    with _build_lock(cache, cancel):
        if helper.is_dir():
            return helper
        try:
            _build_helper_bundle(cache, helper, source, info, cancel)
        except (OSError, subprocess.SubprocessError) as exc:
            raise bridge_error(
                "unsupported_platform",
                "Cannot build Bitwig Agent Audio with Apple's clang and macOS SDK.",
                "Install or update Xcode Command Line Tools (xcode-select --install).",
            ) from exc
    return helper


def validate_socket_path(path: Path) -> Path:
    if len(os.fsencode(path)) >= MAX_SOCKET_PATH:
        raise bridge_error(
            "not_ready",
            f"Core Audio control socket path exceeds the {MAX_SOCKET_PATH - 1}-byte macOS limit: {path}",
        )
    return path


@contextlib.contextmanager
def locked(pid: int) -> Iterator[Path]:
    fcntl = importlib.import_module("fcntl")

    root = _private(Path.home() / "Library/Application Support/bitwig-agent/audio")
    socket_path = validate_socket_path(root / f"{pid}.sock")
    with (root / f"{pid}.lock").open("a", encoding="ascii") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise bridge_error("busy", "Another Bitwig Agent audio operation is active on this host.") from exc
        yield socket_path


def launch(
    pid: int,
    mode: str,
    path: Path,
    control: socket.socket,
    *,
    cancel: threading.Event | None = None,
) -> None:
    validate_socket_path(path)
    _check_cancelled(cancel)
    helper = _helper() if cancel is None else _helper(cancel)
    _check_cancelled(cancel)
    path.unlink(missing_ok=True)
    pid_path(path).unlink(missing_ok=True)
    _check_cancelled(cancel)
    try:
        subprocess.run(
            ["/usr/bin/open", "-n", "-g", str(helper), "--args", str(pid), mode, str(path)],
            capture_output=True,
            check=True,
            timeout=TIMEOUT,
        )
    except subprocess.SubprocessError as exc:
        raise bridge_error("job_failed", "macOS could not launch Bitwig Agent Audio in this login session.") from exc
    deadline = time.monotonic() + TIMEOUT
    while not connect(control, path):
        _check_cancelled(cancel)
        if time.monotonic() >= deadline:
            raise bridge_error("deadline", "Bitwig Agent Audio did not open its local control socket.")
        if cancel is not None:
            cancel.wait(0.05)
        else:
            time.sleep(0.05)
    _check_cancelled(cancel)


def connect(control: socket.socket, path: Path) -> bool:
    try:
        control.connect(str(path))
    except (FileNotFoundError, ConnectionRefusedError):
        return False
    return True


def _read_pid_file(path: Path, uid: int) -> int | None:
    try:
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != uid:
            return None
        raw = path.read_text(encoding="ascii").strip()
    except (OSError, UnicodeDecodeError):
        return None
    if not raw.isdigit():
        return None
    helper_pid = int(raw)
    return helper_pid if 1 < helper_pid <= 2**31 - 1 else None


def verified_helper_pid(host_pid: int, socket_path: Path) -> int | None:
    uid = current_user_id()
    if uid is None:
        return None
    helper_pid = _read_pid_file(pid_path(socket_path), uid)
    if helper_pid is None:
        return None
    expected = f"{HELPER_EXECUTABLE_SUFFIX} {host_pid} silent {socket_path}"
    try:
        result = subprocess.run(
            ["/bin/ps", "-U", str(uid), "-ww", "-o", "pid=,args="],
            capture_output=True,
            check=True,
            timeout=2,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    for row in result.stdout.decode("utf-8", errors="replace").splitlines():
        parts = row.strip().split(None, 1)
        if len(parts) != PS_FIELDS or not parts[0].isdigit() or int(parts[0]) != helper_pid:
            continue
        args = parts[1].strip()
        if args.startswith("/") and args.endswith(expected):
            return helper_pid
        return None
    return None


def _wait_gone(helper_pid: int, timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    while True:
        try:
            os.kill(helper_pid, 0)
        except ProcessLookupError:
            return True
        except OSError:
            return False
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.05)


def terminate_hung_helper(host_pid: int, socket_path: Path) -> TerminateStatus:
    helper_pid = verified_helper_pid(host_pid, socket_path)
    if helper_pid is None:
        return TerminateStatus.NOT_ATTEMPTED
    signaled = False
    for sig in (int(signal.SIGTERM), SIGKILL):
        if sig == SIGKILL and verified_helper_pid(host_pid, socket_path) != helper_pid:
            return TerminateStatus.UNCONFIRMED
        try:
            os.kill(helper_pid, sig)
        except ProcessLookupError:
            break
        except OSError:
            return TerminateStatus.UNCONFIRMED if signaled else TerminateStatus.NOT_ATTEMPTED
        signaled = True
        if _wait_gone(helper_pid, TERMINATE_TIMEOUT):
            break
    else:
        return TerminateStatus.UNCONFIRMED
    for item in (socket_path, pid_path(socket_path)):
        with contextlib.suppress(OSError):
            item.unlink(missing_ok=True)
    return TerminateStatus.TERMINATED

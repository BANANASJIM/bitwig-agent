"""Silent routing and recording on Linux with PipeWire.

Composed from the pw-link/pactl/pw-record CLIs with explicit argument lists and timeouts. Only the
links of the 'Bitwig Studio' output ports are ever touched; a capture only adds (and later removes) its own links.
"""

from __future__ import annotations

import asyncio
import contextlib
import errno
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from collections.abc import AsyncIterator, Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from typing import IO, Any

from bitwig_agent.audio import checks
from bitwig_agent.core.fs import atomic_write_text
from bitwig_agent.core.serialize import load_json
from bitwig_agent.errors import BridgeError, HostChanged, bridge_error, unknown_result
from bitwig_agent.protocol.base import Outcome, Verification

NODE = "Bitwig Studio"
SINK = "bwtest"
OUT_PORTS = {f"{NODE}:out1": f"{SINK}:playback_FL", f"{NODE}:out2": f"{SINK}:playback_FR"}
CAPTURE_PREFIX = "bwagent-capture-"
TOOLS_NEEDED = ("pw-link", "pactl", "pw-record")
RUN_TIMEOUT = 5.0
LOCK_POLL_SECONDS = 0.02
RATE = 48000


def capture_node() -> str:
    """A fresh name for the pw-record node of one capture: the prefix, this process id and 8 random hex digits."""
    return f"{CAPTURE_PREFIX}{os.getpid()}-{uuid.uuid4().hex[:8]}"


def is_capture_node(name: str) -> bool:
    """Whether a node name has the exact shape capture_node gives."""
    return re.fullmatch(rf"{CAPTURE_PREFIX}\d+-[0-9a-f]{{8}}", name) is not None


def _is_capture_target(target: str) -> bool:
    return is_capture_node(target.partition(":")[0])


def run(args: list[str], timeout: float = RUN_TIMEOUT) -> tuple[int, str, str]:
    try:
        done = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", timeout=timeout, check=False)
    except subprocess.TimeoutExpired as exc:
        raise bridge_error("deadline", f"{args[0]} did not finish within {timeout:g}s") from exc
    except OSError as exc:
        raise bridge_error("job_failed", f"Cannot run {args[0]}: {exc.strerror}") from exc
    return done.returncode, done.stdout, done.stderr


def spawn(args: list[str]) -> subprocess.Popen[bytes]:
    with contextlib.ExitStack() as stack:
        stderr = stack.enter_context(tempfile.TemporaryFile())
        proc = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=stderr)
        proc.stderr = stderr
        stack.pop_all()
        return proc


sleep = asyncio.sleep


def check_tools() -> None:
    missing = [t for t in TOOLS_NEEDED if shutil.which(t) is None]
    if missing:
        raise bridge_error("unsupported_platform", f"Missing PipeWire/PulseAudio tools: {', '.join(missing)}")


def state_path() -> Path:
    base = os.environ.get("XDG_CACHE_HOME") or os.path.join(os.path.expanduser("~"), ".cache")
    return Path(base) / "bitwig-agent" / "audio-route.json"


def lock_path() -> Path:
    return state_path().with_suffix(".lock")


class _RouteCancelledError(Exception):
    pass


def _check_cancelled(cancel: threading.Event | None) -> None:
    if cancel is not None and cancel.is_set():
        raise _RouteCancelledError


if sys.platform == "win32":  # pragma: no cover
    import msvcrt

    def _try_lock_stream(handle: IO[bytes]) -> bool:
        handle.seek(0)
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            return True
        except OSError as exc:
            if exc.errno in (errno.EACCES, errno.EDEADLK):
                return False
            raise

    def _unlock_stream(handle: IO[bytes]) -> None:
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
else:
    import fcntl

    def _try_lock_stream(handle: IO[bytes]) -> bool:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except BlockingIOError:
            return False

    def _unlock_stream(handle: IO[bytes]) -> None:
        fcntl.flock(handle, fcntl.LOCK_UN)


def _acquire_route_lock(
    handle: IO[bytes],
    path: Path,
    cancel: threading.Event | None,
    deadline: float | None,
) -> None:
    while True:
        _check_cancelled(cancel)
        try:
            if _try_lock_stream(handle):
                return
        except OSError as exc:
            raise bridge_error("job_failed", f"Cannot lock PipeWire route state {path}: {exc}") from exc
        wait = LOCK_POLL_SECONDS
        if deadline is not None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise bridge_error(
                    "deadline",
                    f"Timed out waiting for another PipeWire audio.route operation to release {path}.",
                )
            wait = min(wait, remaining)
        if cancel is not None:
            cancel.wait(wait)
        else:
            time.sleep(wait)


@contextlib.contextmanager
def _route_lock(
    cancel: threading.Event | None = None,
    deadline: float | None = None,
) -> Iterator[None]:
    """Serialize PipeWire route state reads, link mutations, readback verification, and state updates across processes."""
    _check_cancelled(cancel)
    path = lock_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        handle = path.open("a+b")
    except OSError as exc:
        raise bridge_error("job_failed", f"Cannot open PipeWire route lock {path}: {exc}") from exc
    with handle:
        _acquire_route_lock(handle, path, cancel, deadline)
        try:
            _check_cancelled(cancel)
            yield
        finally:
            with contextlib.suppress(OSError):
                _unlock_stream(handle)


def _saved_target(target: object) -> bool:
    if not isinstance(target, str) or target.startswith("-") or target != target.strip():
        return False
    node, _, port = target.partition(":")
    return bool(node and port and node != SINK and not any(c in target for c in "\0\r\n"))


def _read_state() -> dict[str, Any] | None:
    path = state_path()
    try:
        state = load_json(path.read_text(encoding="utf-8"))
        if not isinstance(state, dict) or "previous" not in state:
            raise KeyError("previous")
    except FileNotFoundError:
        return None
    except (OSError, ValueError, KeyError, TypeError, RecursionError) as exc:
        raise bridge_error("unsafe_state", f"Cannot read the saved PipeWire route. Inspect {path}.") from exc
    return state


def _parse_previous(state: dict[str, Any] | None) -> dict[str, list[str]]:
    if state is None:
        return {}
    previous = state["previous"]
    if not isinstance(previous, dict) or any(
        out not in OUT_PORTS or not isinstance(targets, list) or not targets or not all(map(_saved_target, targets))
        for out, targets in previous.items()
    ):
        raise bridge_error(
            "unsafe_state", f"Invalid saved PipeWire route. Inspect {state_path()} before changing links."
        )
    cleaned: dict[str, list[str]] = {}
    for out, targets in previous.items():
        kept = [target for target in targets if not _is_capture_target(target)]
        if kept:
            cleaned[out] = kept
    return cleaned


def _parse_sink_module(state: dict[str, Any] | None) -> int | None:
    module = None if state is None else state.get("sinkModule")
    if module is not None and (not isinstance(module, int) or isinstance(module, bool) or module < 0):
        raise bridge_error("unsafe_state", f"Invalid saved sink module. Inspect {state_path()} before changing links.")
    return module


def load_state() -> dict[str, list[str]]:
    return _parse_previous(_read_state())


def load_sink_module() -> int | None:
    """The pactl module index of the null sink that mode=silent created, or None (no state, or the sink was there)."""
    return _parse_sink_module(_read_state())


def _load_saved() -> tuple[dict[str, list[str]], int | None]:
    state = _read_state()
    return _parse_previous(state), _parse_sink_module(state)


def save_state(previous: dict[str, list[str]], sink_module: int | None = None) -> None:
    """Write the saved route; with no route and no pending sink module the file is removed."""
    path = state_path()
    if not previous and sink_module is None:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    state: dict[str, Any] = {"previous": previous}
    if sink_module is not None:
        state["sinkModule"] = sink_module
    atomic_write_text(path, json.dumps(state))


def all_links(text: str) -> list[tuple[str, str]]:
    """Every (output port, input port) pair in `pw-link -l` output."""
    links, port = [], ""
    for line in text.splitlines():
        if not line.strip():
            continue
        if not line[0].isspace():
            port = line.strip()
        elif line.strip().startswith("|->"):
            links.append((port, line.strip()[3:].strip()))
    return links


def parse_links(text: str) -> list[tuple[str, str]]:
    """(output port, input port) pairs from `pw-link -l`, for Bitwig output ports only."""
    return [(out, target) for out, target in all_links(text) if out in OUT_PORTS]


def current_links() -> list[tuple[str, str]]:
    code, out, err = run(["pw-link", "-l"])
    if code != 0:
        raise bridge_error("job_failed", f"pw-link -l failed: {err.strip() or code}")
    return parse_links(out)


def _lists_sink(text: str) -> bool:
    """Whether `pactl list short sinks` output names the bwtest sink."""
    return any(len(cols := line.split("\t")) > 1 and cols[1] == SINK for line in text.splitlines())


def sink_exists() -> bool:
    code, out, _ = run(["pactl", "list", "short", "sinks"])
    return code == 0 and _lists_sink(out)


def ensure_sink() -> tuple[bool, int | None]:
    """Create the null sink if absent: (created by this call, its pactl module index if pactl printed one)."""
    if sink_exists():
        return False, None
    code, out, err = run(
        ["pactl", "load-module", "module-null-sink", f"sink_name={SINK}", f"sink_properties=device.description={SINK}"]
    )
    if code != 0:
        raise bridge_error("job_failed", f"Cannot create the {SINK} null sink: {err.strip() or code}")
    index = out.strip()
    return True, int(index) if index.isdigit() else None


def _names_own_sink(modules: str, index: int) -> bool:
    """Whether `pactl list short modules` output still has `index` as the bwtest null sink.

    An index can be reused after a PipeWire restart, so the module name and sink_name must match too.
    """
    for line in modules.splitlines():
        number, _, rest = line.partition("\t")
        name, _, arguments = rest.partition("\t")
        if number == str(index) and name == "module-null-sink":
            return f"sink_name={SINK}" in arguments.split()
    return False


REMOVED, ABSENT, KEPT = "removed", "absent", "kept"


def remove_own_sink(index: int | None) -> str:
    """Unload the null sink mode=silent created, once nothing links to it.

    Returns REMOVED (unloaded, and a successful listing no longer shows it), ABSENT (no saved index, or the index
    no longer names the bwtest null sink: nothing left to clean up) or KEPT (still linked, or a pactl/pw-link call
    failed or timed out: the caller keeps the index so a later restore can retry). A sink that existed before
    mode=silent has no saved index. The links are already restored when this runs, so no failure here turns a
    restore into an unknown outcome.
    """
    if index is None:
        return ABSENT
    try:
        code, out, _ = run(["pactl", "list", "short", "modules"])
        if code != 0:
            return KEPT
        if not _names_own_sink(out, index):
            return ABSENT
        return REMOVED if _unload_when_unused(index) else KEPT
    except BridgeError:
        return KEPT


def _unload_when_unused(index: int) -> bool:
    """Unload module `index` when no link touches a bwtest port; True once a successful listing no longer shows it."""
    code, out, _ = run(["pw-link", "-l"])
    if code != 0 or any(p.startswith(f"{SINK}:") for link in all_links(out) for p in link):
        return False
    code, _, _ = run(["pactl", "unload-module", str(index)])
    if code != 0:
        return False
    code, out, _ = run(["pactl", "list", "short", "sinks"])
    return code == 0 and not _lists_sink(out)


_INSPECT_ROUTE = "Inspect the links with audio.route mode=status before another change."


def _verify_links(moved: bool) -> list[tuple[str, str]]:
    """A failed read is a refusal only if the graph is still untouched."""
    try:
        return current_links()
    except BridgeError as exc:
        if not moved:
            raise
        raise HostChanged(unknown_result(exc.error["reason"], exc.error["message"], _INSPECT_ROUTE)) from exc


def link(args: list[str], what: str) -> None:
    """A pw-link that fails or times out may follow links that already changed: the result is unknown, not an error."""
    try:
        code, _, err = run(["pw-link", *args])
    except BridgeError as exc:
        raise HostChanged(unknown_result(exc.error["reason"], exc.error["message"], _INSPECT_ROUTE)) from exc
    if code != 0 and "exists" not in err.lower():
        raise HostChanged(
            unknown_result(
                "job_failed",
                f"pw-link {what} failed: {err.strip() or code}",
                _INSPECT_ROUTE,
            )
        )


def describe(links: list[tuple[str, str]]) -> dict[str, Any]:
    routed = [b for _, b in links if not _is_capture_target(b)]
    return {
        "links": [{"from": a, "to": b} for a, b in links],
        "silent": bool(routed) and all(b.startswith(f"{SINK}:") for b in routed),
    }


def _read_back(confirmed: bool, moved: bool, mode: str) -> dict[str, Any]:
    """The outcome of a relink from the links read back afterwards."""
    if not confirmed:
        return unknown_result(
            "readback_mismatch",
            f"The PipeWire links read back after {mode} are not the requested ones.",
            _INSPECT_ROUTE,
        )
    return {
        "outcome": Outcome.APPLIED if moved else Outcome.ALREADY_MATCHED,
        "verification": Verification.SYSTEM_READBACK,
    }


def _route_silent(
    links: list[tuple[str, str]], saved: dict[str, list[str]], saved_module: int | None
) -> dict[str, Any]:
    managed = [(out, target) for out, target in links if not _is_capture_target(target)]
    if not managed and not saved:
        raise bridge_error("not_ready", f"No '{NODE}' output links in PipeWire; is Bitwig running and playing out?")
    if any(not _saved_target(target) for _, target in managed if not target.startswith(f"{SINK}:")):
        raise bridge_error("unsafe_state", "Cannot safely restore a current PipeWire target. Inspect pw-link -l.")
    created, module = ensure_sink()
    previous = {k: list(v) for k, v in saved.items()}
    for out, target in managed:
        if not target.startswith(f"{SINK}:") and target not in previous.setdefault(out, []):
            previous[out].append(target)
    # persist before touching any link so restore can always undo; keep the index of a sink silent created
    save_state(previous, module if created else saved_module)
    moved = created
    for out, target in managed:
        if not target.startswith(f"{SINK}:"):
            link(["-d", out, target], "disconnect")
            moved = True
    for out, sink_port in OUT_PORTS.items():
        if out in previous and (out, sink_port) not in managed:
            link([out, sink_port], "connect")
            moved = True
    now = _verify_links(moved)
    confirmed = describe(now)["silent"] and all((out, OUT_PORTS[out]) in now for out in previous if out in OUT_PORTS)
    return {
        **_read_back(confirmed, moved, "silent"),
        "mode": "silent",
        "sinkCreated": created,
        **describe(now),
        "savedPrevious": previous,
    }


def _route_restore(
    links: list[tuple[str, str]], saved: dict[str, list[str]], saved_module: int | None
) -> dict[str, Any]:
    if not saved:
        # links unchanged; a sink an earlier restore could not unload is retried here
        cleanup = remove_own_sink(saved_module) if saved_module is not None else ABSENT
        if saved_module is not None:
            save_state({}, saved_module if cleanup == KEPT else None)
        return {
            "outcome": Outcome.APPLIED if cleanup == REMOVED else Outcome.ALREADY_MATCHED,
            **({"verification": Verification.SYSTEM_READBACK} if cleanup == REMOVED else {}),
            "mode": "restore",
            "restored": [],
            "sinkRemoved": cleanup == REMOVED,
            "note": "nothing saved; links unchanged",
            **describe(links),
        }
    restored = []
    for out, targets in saved.items():
        for target in targets:
            link([out, target], "reconnect")
            restored.append({"from": out, "to": target})
    moved = bool(restored)
    for out, target in _verify_links(moved):
        if target.startswith(f"{SINK}:"):
            link(["-d", out, target], "disconnect")
            moved = True
    now = _verify_links(moved)
    confirmed = all((r["from"], r["to"]) in now for r in restored) and not any(t.startswith(f"{SINK}:") for _, t in now)
    cleanup = ABSENT
    if confirmed:  # an unconfirmed restore keeps what it saved, so it can run again after inspection
        cleanup = remove_own_sink(saved_module)
        save_state({}, saved_module if cleanup == KEPT else None)  # a sink still in use is retried later
    return {
        **_read_back(confirmed, True, "restore"),
        "mode": "restore",
        "restored": restored,
        "sinkRemoved": cleanup == REMOVED,
        **describe(now),
    }


async def route(bridge: Any, args: dict[str, Any], timeout_ms: int) -> dict[str, Any]:
    cancel = threading.Event()
    deadline = time.monotonic() + timeout_ms / 1000.0 if timeout_ms > 0 else None
    return await checks.run_cancellable(
        _route,
        args,
        cancel,
        deadline,
        on_cancel=cancel.set,
        settle_timeout=RUN_TIMEOUT + 1.0,
    )


def _route(
    args: dict[str, Any],
    cancel: threading.Event | None = None,
    deadline: float | None = None,
) -> dict[str, Any]:
    mode = args["mode"]
    if mode == "status":
        links = current_links()
        saved, saved_module = _load_saved()
        return {
            "mode": "status",
            **describe(links),
            "sinkExists": sink_exists(),
            "savedPrevious": saved,
            "savedSinkModule": saved_module,
        }
    with _route_lock(cancel=cancel, deadline=deadline):
        links = current_links()
        saved, saved_module = _load_saved()
        if mode == "silent" or saved:
            bitwig_outputs()
        _check_cancelled(cancel)
        if mode == "silent":
            return _route_silent(links, saved, saved_module)
        return _route_restore(links, saved, saved_module)


def bitwig_outputs() -> list[str]:
    """Bitwig's own output ports (out1, out2), from `pw-link -o`."""
    code, out, err = run(["pw-link", "-o"])
    if code != 0:
        raise bridge_error("job_failed", f"pw-link -o failed: {err.strip() or code}")
    ports = [line.strip() for line in out.splitlines()]
    if any(ports.count(port) > 1 for port in OUT_PORTS):
        raise bridge_error(
            "not_isolated",
            "Multiple PipeWire outputs have the same Bitwig port name. Keep only one Bitwig audio engine active.",
        )
    if not all(port in ports for port in OUT_PORTS):
        raise bridge_error(
            "not_ready",
            f"Expected '{NODE}:out1' and '{NODE}:out2' in pw-link -o; is Bitwig running with its audio engine on?",
        )
    return list(OUT_PORTS)


async def wait_for_inputs(node: str) -> list[str]:
    wanted = [f"{node}:input_FL", f"{node}:input_FR"]
    for _ in range(40):
        code, out, _ = await asyncio.to_thread(run, ["pw-link", "-i"])
        if code == 0 and set(wanted) <= {line.strip() for line in out.splitlines()}:
            return wanted
        await sleep(0.05)
    raise bridge_error("job_failed", f"The capture node {node} did not appear in PipeWire")


def require_silent(allow_audible: bool) -> None:
    if not allow_audible:
        state = describe(current_links())
        if not state["silent"]:
            raise bridge_error(
                "not_isolated",
                "Bitwig output is not routed to the silent sink; call audio.route mode=silent "
                "first, or pass allowAudible:true to record without the silent route (the signal stays audible)",
                **state,
            )


@contextlib.asynccontextmanager
async def prepare(
    bridge: Any, args: dict[str, Any], timeout_ms: int, before: dict[str, Any] | None
) -> AsyncIterator[Recorder]:
    audible = args.get("allowAudible", False)
    await asyncio.to_thread(require_silent, audible)
    await checks.require_ready(bridge, timeout_ms)
    sources = await asyncio.to_thread(bitwig_outputs)
    with contextlib.ExitStack() as stack:
        try:
            directory = stack.enter_context(tempfile.TemporaryDirectory(dir=Path(args["outPath"]).parent))
        except OSError as exc:
            raise bridge_error("job_failed", f"Cannot prepare the PipeWire capture: {exc}") from exc
        yield Recorder(str(Path(directory) / "take.wav"), sources, audible)


def _read_stderr(proc: Any) -> str:
    stream = getattr(proc, "stderr", None)
    if stream is None:
        return ""
    if stream.seekable():
        stream.seek(0)
    return (stream.read() or b"").decode(errors="replace").strip()


def stop_recorder(proc: Any) -> None:
    if proc is None:
        return
    try:
        if proc.poll() is None:
            proc.send_signal(signal.SIGINT)
            try:
                proc.wait(3)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
    finally:
        stream = getattr(proc, "stderr", None)
        if stream is not None:
            with contextlib.suppress(OSError):
                stream.close()
            proc.stderr = None


async def _complete(operation: Callable[..., None], *args: Any) -> None:
    """Settle a recorder mutation before cancellation can race its cleanup."""
    task = asyncio.create_task(asyncio.to_thread(operation, *args))
    try:
        await asyncio.shield(task)
    except asyncio.CancelledError:
        settled = asyncio.gather(task, return_exceptions=True)
        while not settled.done():
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.shield(settled)
        raise


@dataclass
class Recorder:
    path: str
    sources: list[str]
    audible: bool
    node: str = field(default_factory=capture_node)
    proc: Any = None
    created: list[tuple[str, str]] = field(default_factory=list)
    early_exit: str | None = None

    @property
    def source(self) -> dict[str, Any]:
        return {"ports": self.sources, "node": self.node}

    async def start(self) -> None:
        await _complete(self._spawn)
        inputs = await wait_for_inputs(self.node)
        await _complete(self._connect, inputs)

    def _spawn(self) -> None:
        self.proc = spawn(
            [
                "pw-record",
                "-P",
                f"{{ node.name={self.node} node.autoconnect=false }}",
                "--rate",
                str(RATE),
                "--channels",
                "2",
                "--format",
                "s32",
                self.path,
            ]
        )

    def _connect(self, inputs: list[str]) -> None:
        if self.proc.poll() is not None:
            err = _read_stderr(self.proc)
            raise bridge_error("job_failed", f"pw-record exited early: {err or self.proc.returncode}")
        for src, dst in zip(self.sources, inputs, strict=False):
            link([src, dst], "connect")
            self.created.append((src, dst))

    async def readback(self, args: dict[str, Any], analysis: ModuleType) -> dict[str, Any]:
        if self.early_exit is not None:
            raise bridge_error("job_failed", f"pw-record exited early: {self.early_exit}")
        stats = await checks.readback_levels(self.path, analysis, allow_streamed=True)
        stats.pop("allZero", None)
        await checks.publish_capture_async(self.path, args, stats, rate=RATE, label="PipeWire capture")
        return stats

    async def stop(self) -> None:
        await _complete(self._stop)

    def _stop(self) -> None:
        if self.proc is not None and self.proc.poll() is not None:
            self.early_exit = _read_stderr(self.proc) or str(self.proc.returncode)
        stop_recorder(self.proc)
        for src, dst in self.created:
            with contextlib.suppress(BridgeError):
                run(["pw-link", "-d", src, dst])

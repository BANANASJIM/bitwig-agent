"""Client-side audio tools: silent PipeWire routing, capture and analysis (Linux/PipeWire only).

Composed from the pw-link/pactl/pw-record CLIs with explicit argument lists and timeouts. Only the
links of the 'Bitwig Studio' output ports are ever touched; a capture only adds (and later removes) its own links.
"""

from __future__ import annotations

import asyncio
import contextlib
import importlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from typing import Any

from bitwig_agent.client import load_json
from bitwig_agent.core.jobs import is_running
from bitwig_agent.errors import BridgeError, HostChanged, bridge_error, unknown_result
from bitwig_agent.protocol.base import SUCCEEDED, Outcome, Verification

NODE = "Bitwig Studio"
SINK = "bwtest"
OUT_PORTS = {f"{NODE}:out1": f"{SINK}:playback_FL", f"{NODE}:out2": f"{SINK}:playback_FR"}
CAPTURE_PREFIX = "bwagent-capture-"
TOOLS_NEEDED = ("pw-link", "pactl", "pw-record")
RUN_TIMEOUT = 5.0
RATE = 48000
RENDER_HOLDS = ("render.job", "render.abandoned")


def capture_node() -> str:
    """A fresh name for the pw-record node of one capture: the prefix, this process id and 8 random hex digits."""
    return f"{CAPTURE_PREFIX}{os.getpid()}-{uuid.uuid4().hex[:8]}"


def is_capture_node(name: str) -> bool:
    """Whether a node name has the exact shape capture_node gives."""
    return re.fullmatch(rf"{CAPTURE_PREFIX}\d+-[0-9a-f]{{8}}", name) is not None


def require_success(method: str, result: dict[str, Any]) -> dict[str, Any]:
    """A host write that ended anything but a success stops the composed call with that result."""
    if is_running(result):
        raise HostChanged({**result, "message": f"{method} is still running"})
    outcome = result.get("outcome")
    if outcome not in SUCCEEDED:
        raise HostChanged(
            {**result, "outcome": outcome or "unknown", "message": result.get("message", f"{method} ended {outcome}")}
        )
    return result


def failure(exc: BridgeError | HostChanged) -> dict[str, Any]:
    """The unknown result for a cleanup step that failed after the main flow was done."""
    if isinstance(exc, HostChanged):
        return exc.result
    return unknown_result(exc.error["reason"], exc.error["message"])


async def require_ready(bridge: Any, timeout_ms: int, action: str = "capture") -> dict[str, Any]:
    """Fail fast when status observes a render running or the audio engine inactive: a capture would be corrupted or
    only record silence."""
    status: dict[str, Any] = await bridge.call("status", {}, min(timeout_ms, 5000))
    rendering = next((h for h in status.get("holds", ()) if h["id"] in RENDER_HOLDS), None)
    if rendering is not None:
        raise bridge_error(
            "busy",
            f"{rendering['description']} No {action} was started.",
            f"Follow the job with jobs.get, then {action} again.",
        )
    if status.get("engineActive") is False:
        raise bridge_error(
            "engine_inactive",
            "The audio engine is not active for this project (status.engineActive=false), so playback would be silent. "
            "Run project.activateEngine, confirm engineActive=true, then retry. Nothing changed.",
        )
    return status


# Seams for tests: no real subprocess or sleeping there.
def run(args: list[str], timeout: float = RUN_TIMEOUT) -> tuple[int, str, str]:
    try:
        done = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", timeout=timeout, check=False)
    except subprocess.TimeoutExpired as exc:
        raise bridge_error("deadline", f"{args[0]} did not finish within {timeout:g}s") from exc
    except OSError as exc:
        raise bridge_error("job_failed", f"Cannot run {args[0]}: {exc.strerror}") from exc
    return done.returncode, done.stdout, done.stderr


def spawn(args: list[str]) -> subprocess.Popen[bytes]:
    return subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)


sleep = asyncio.sleep


AUDIO_EXTRA = "pip install 'bitwig-agent[audio]'"
AUDIO_MODULES = ("numpy", "scipy", "soundfile")


def ensure_windows_dll_path() -> None:
    if sys.platform != "win32":
        return
    dll_dir = Path(sys.prefix) / "Library" / "bin"
    if not dll_dir.is_dir():
        return
    text = str(dll_dir)
    target = os.path.normcase(os.path.normpath(text))
    current = os.environ.get("PATH", "")
    entries = current.split(os.pathsep) if current else []
    if not any(os.path.normcase(os.path.normpath(entry)) == target for entry in entries if entry):
        os.environ["PATH"] = text + (os.pathsep + current if current else "")


def load_audio_module(name: str) -> ModuleType:
    """A module of bitwig_agent.audio whose numpy/scipy/soundfile imports are the optional [audio] extra."""
    ensure_windows_dll_path()
    try:
        return importlib.import_module(f"bitwig_agent.audio.{name}")
    except ImportError as exc:
        if (exc.name or "").partition(".")[0] not in AUDIO_MODULES:
            raise
        raise bridge_error(
            "unsupported_platform",
            f"Audio analysis needs the optional audio dependencies (numpy, scipy, soundfile); {exc.name} is missing. "
            f"Install them with {AUDIO_EXTRA} (Arch: python-numpy python-scipy python-soundfile).",
        ) from exc
    except OSError as exc:
        raise bridge_error(
            "unsupported_platform",
            f"Audio analysis could not load a native audio library ({exc}). "
            f"Ensure the optional audio dependencies ({AUDIO_EXTRA}) and libsndfile are installed and on PATH.",
        ) from exc


def load_analysis() -> ModuleType:
    return load_audio_module("analysis")


def check_platform() -> None:
    if not sys.platform.startswith("linux"):
        raise bridge_error(
            "unsupported_platform", "Live audio needs Linux with PipeWire or macOS 14.2+ with Core Audio."
        )
    missing = [t for t in TOOLS_NEEDED if shutil.which(t) is None]
    if missing:
        raise bridge_error("unsupported_platform", f"Missing PipeWire/PulseAudio tools: {', '.join(missing)}")


def state_path() -> Path:
    base = os.environ.get("XDG_CACHE_HOME") or os.path.join(os.path.expanduser("~"), ".cache")
    return Path(base) / "bitwig-agent" / "audio-route.json"


def _saved_target(target: object) -> bool:
    if not isinstance(target, str) or target.startswith("-") or target != target.strip():
        return False
    node, _, port = target.partition(":")
    return bool(node and port and node != SINK and not any(c in target for c in "\0\r\n"))


def load_state() -> dict[str, list[str]]:
    path = state_path()
    try:
        previous = load_json(path.read_text(encoding="utf-8"))["previous"]
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, KeyError, TypeError, RecursionError) as exc:
        raise bridge_error("unsafe_state", f"Cannot read the saved PipeWire route. Inspect {path}.") from exc
    if not isinstance(previous, dict) or any(
        out not in OUT_PORTS or not isinstance(targets, list) or not targets or not all(map(_saved_target, targets))
        for out, targets in previous.items()
    ):
        raise bridge_error("unsafe_state", f"Invalid saved PipeWire route. Inspect {path} before changing links.")
    return previous


def save_state(previous: dict[str, list[str]]) -> None:
    path = state_path()
    if not previous:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False, encoding="utf-8") as handle:
        json.dump({"previous": previous}, handle)
    os.replace(handle.name, path)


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


def sink_exists() -> bool:
    code, out, _ = run(["pactl", "list", "short", "sinks"])
    return code == 0 and any(len(cols := line.split("\t")) > 1 and cols[1] == SINK for line in out.splitlines())


def ensure_sink() -> bool:
    """Create the null sink if absent; True when this call created it."""
    if sink_exists():
        return False
    code, _, err = run(
        ["pactl", "load-module", "module-null-sink", f"sink_name={SINK}", f"sink_properties=device.description={SINK}"]
    )
    if code != 0:
        raise bridge_error("job_failed", f"Cannot create the {SINK} null sink: {err.strip() or code}")
    return True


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
    return {
        "links": [{"from": a, "to": b} for a, b in links],
        "silent": bool(links) and all(b.startswith(f"{SINK}:") for _, b in links),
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


def _route_silent(links: list[tuple[str, str]], saved: dict[str, list[str]]) -> dict[str, Any]:
    if not links and not saved:
        raise bridge_error("not_ready", f"No '{NODE}' output links in PipeWire; is Bitwig running and playing out?")
    if any(not _saved_target(target) for _, target in links if not target.startswith(f"{SINK}:")):
        raise bridge_error("unsafe_state", "Cannot safely restore a current PipeWire target. Inspect pw-link -l.")
    created = ensure_sink()
    previous = {k: list(v) for k, v in saved.items()}
    for out, target in links:
        if not target.startswith(f"{SINK}:") and target not in previous.setdefault(out, []):
            previous[out].append(target)
    save_state(previous)  # persist before touching any link so restore can always undo
    moved = created
    for out, target in links:
        if not target.startswith(f"{SINK}:"):
            link(["-d", out, target], "disconnect")
            moved = True
    for out, sink_port in OUT_PORTS.items():
        if out in previous and (out, sink_port) not in links:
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


def _route_restore(links: list[tuple[str, str]], saved: dict[str, list[str]]) -> dict[str, Any]:
    if not saved:
        return {
            "outcome": "already_matched",
            "mode": "restore",
            "restored": [],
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
    if confirmed:  # an unconfirmed restore keeps what it saved, so it can run again after inspection
        save_state({})
    return {**_read_back(confirmed, True, "restore"), "mode": "restore", "restored": restored, **describe(now)}


def route(args: dict[str, Any]) -> dict[str, Any]:
    check_platform()
    mode = args["mode"]
    links = current_links()
    saved = load_state()
    if mode == "silent" or (mode == "restore" and saved):
        bitwig_outputs()
    if mode == "status":
        return {"mode": "status", **describe(links), "sinkExists": sink_exists(), "savedPrevious": saved}
    if mode == "silent":
        return _route_silent(links, saved)
    return _route_restore(links, saved)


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
        code, out, _ = run(["pw-link", "-i"])
        if code == 0 and set(wanted) <= {line.strip() for line in out.splitlines()}:
            return wanted
        await sleep(0.05)
    raise bridge_error("job_failed", f"The capture node {node} did not appear in PipeWire")


def check_capture_target(path: str, overwrite: bool) -> None:
    if os.path.exists(path) and not overwrite:
        raise bridge_error("target_exists", f"{path} exists; pass overwrite:true to replace it")
    if not os.path.isdir(os.path.dirname(path)):
        raise bridge_error("invalid_params", f"Directory does not exist: {os.path.dirname(path)}")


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


async def stop_recorder(proc: Any) -> None:
    if proc is None or proc.poll() is not None:
        return
    proc.send_signal(signal.SIGINT)  # lets pw-record finalize the WAV header
    try:
        await asyncio.to_thread(proc.wait, 3)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()


@dataclass
class Recorder:
    path: str
    sources: list[str]
    audible: bool
    node: str = field(default_factory=capture_node)
    proc: Any = None
    created: list[tuple[str, str]] = field(default_factory=list)

    @property
    def source(self) -> dict[str, Any]:
        return {"ports": self.sources, "node": self.node}

    async def start(self) -> None:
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
        inputs = await wait_for_inputs(self.node)
        if self.proc.poll() is not None:
            err = (self.proc.stderr.read() or b"").decode(errors="replace").strip() if self.proc.stderr else ""
            raise bridge_error("job_failed", f"pw-record exited early: {err or self.proc.returncode}")
        for src, dst in zip(self.sources, inputs, strict=False):
            link([src, dst], "connect")
            self.created.append((src, dst))

    async def readback(self, args: dict[str, Any], analysis: ModuleType) -> dict[str, Any]:
        return await analyze({"path": self.path, "mode": "level", "windowSeconds": 60, "channel": "left"})

    async def stop(self) -> None:
        await stop_recorder(self.proc)
        for src, dst in self.created:
            with contextlib.suppress(BridgeError):
                run(["pw-link", "-d", src, dst])


def analyze_sync(args: dict[str, Any]) -> dict[str, Any]:
    analysis = load_analysis()
    try:
        result: dict[str, Any] = analysis.analyze(args)
        return result
    except analysis.WavError as exc:
        raise bridge_error("invalid_params", str(exc)) from exc


async def analyze(args: dict[str, Any]) -> dict[str, Any]:
    return await asyncio.to_thread(analyze_sync, args)

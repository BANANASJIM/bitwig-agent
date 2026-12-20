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
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from typing import Any

from bitwig_agent.client import load_json
from bitwig_agent.core.jobs import is_running
from bitwig_agent.errors import BridgeError, HostChanged, bridge_error, changed_before, unknown_result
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


def _failure(exc: BridgeError | HostChanged) -> dict[str, Any]:
    """The unknown result for a cleanup step that failed after the main flow was done."""
    if isinstance(exc, HostChanged):
        return exc.result
    return unknown_result(exc.error["reason"], exc.error["message"])


async def require_ready(bridge: Any, timeout_ms: int, action: str = "capture") -> None:
    """Fail fast when status observes a render running or the audio engine inactive: a capture would be corrupted or
    only record silence."""
    status = await bridge.call("status", {}, min(timeout_ms, 5000))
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
        raise bridge_error("unsupported_platform", "audio.route and audio.capture need Linux with PipeWire")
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


def link(args: list[str], what: str) -> None:
    """A pw-link that fails or times out may follow links that already changed: the result is unknown, not an error."""
    try:
        code, _, err = run(["pw-link", *args])
    except BridgeError as exc:
        raise HostChanged(_failure(exc)) from exc
    if code != 0 and "exists" not in err.lower():
        raise HostChanged(
            unknown_result(
                "job_failed",
                f"pw-link {what} failed: {err.strip() or code}",
                "Inspect the links with audio.route mode=status before another change.",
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
            "Inspect the links with audio.route mode=status before another change.",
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
    now = current_links()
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
    for out, target in current_links():
        if target.startswith(f"{SINK}:"):
            link(["-d", out, target], "disconnect")
    now = current_links()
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


async def playing_tracks(bridge: Any, timeout_ms: int) -> list[dict[str, Any]] | None:
    """Tracks with a playing launcher clip as [{ref, name}] (one context.get), or None when it cannot be read."""
    try:
        ctx = await bridge.call("context.get", {}, timeout_ms)
    except BridgeError:
        return None
    return [
        {"ref": t.get("ref", {}), "name": t.get("name", "")}
        for t in ctx.get("tracks") or []
        if any(s.get("playing") for s in t.get("launcherSlots") or [])
    ]


async def isolate(bridge: Any, args: dict[str, Any], timeout_ms: int, stopped: list[str]) -> dict[str, Any]:
    """Which other tracks would end up in the recording; optionally refuse, or stop them (appended to `stopped`)."""
    solo, stop_others = args.get("soloTrack"), args.get("stopOthers", False)
    playing = await playing_tracks(bridge, timeout_ms)
    if playing is None:
        return {
            "warnings": [
                "could not read which tracks are playing (context.get failed): the recording may mix several tracks"
            ]
        }
    others = [t for t in playing if t["ref"].get("id") != (solo or {}).get("id")]
    if stop_others and solo:
        for t in others:
            require_success("launcher.stop", await bridge.call("launcher.stop", {"target": t["ref"]}, timeout_ms))
            stopped.append(t["name"])
        others = []
    if (
        solo and others
    ):  # the solo track itself may sound without a launcher clip (a Poly Grid, a held note): the real solo covers that
        raise bridge_error(
            "not_isolated",
            f"soloTrack {solo['name']} is not the only playing track (other tracks are playing: {[t['name'] for t in others]}); "
            "stop the others or pass stopOthers:true",
            otherTracksPlaying=[t["name"] for t in others],
        )
    out: dict[str, Any] = {"otherTracksPlaying": [t["name"] for t in others]}
    if stopped:
        out["stoppedTracks"] = stopped
    if others:
        out["warnings"] = [
            f"launcher clips are playing on {out['otherTracksPlaying']}: they may be in the recording; "
            "pass soloTrack (and stopOthers) to record one track"
        ]
    return out


@dataclass(frozen=True)
class SoloStates:
    """The track refs of the bank by track id, and each track's solo state before a capture changes any."""

    refs: dict[str, dict[str, Any]]
    solo: dict[str, bool]


async def read_solo_states(bridge: Any, timeout_ms: int) -> SoloStates:
    """Every track's solo state (tracks.list + tracks.get); not_ready when any state cannot be read."""
    listed = await bridge.call("tracks.list", {}, timeout_ms)
    refs: dict[str, dict[str, Any]] = {}
    solo: dict[str, bool] = {}
    for row in listed.get("tracks") or []:
        ref = row["ref"]
        got = await bridge.call("tracks.get", {"target": ref}, timeout_ms)
        if not isinstance(got.get("solo"), bool):
            raise bridge_error(
                "not_ready",
                f"Cannot read the solo state of track {ref['name']}; refusing to change solos it could not restore.",
            )
        refs[ref["id"]] = ref
        solo[ref["id"]] = got["solo"]
    return SoloStates(refs, solo)


async def restore_solo(bridge: Any, previous: SoloStates, changed: list[str], timeout_ms: int) -> dict[str, Any]:
    """Put back the solo state of every track this capture changed, in reverse order; failures are reported, not raised."""
    restored, failed = [], []
    for tid in reversed(changed):
        ref, was = previous.refs[tid], previous.solo[tid]
        try:
            put_back = await bridge.call("tracks.set", {"target": ref, "solo": was}, timeout_ms)
            require_success("tracks.set", put_back)
            restored.append({"ref": ref, "solo": was})
        except (BridgeError, HostChanged) as exc:
            failed.append({"ref": ref, "solo": was, "error": str(exc)})
    return {"restored": restored, **({"restoreFailed": failed} if failed else {})}


async def solo_states(bridge: Any, solo: dict[str, Any], timeout_ms: int) -> SoloStates:
    """Every track's solo state, refusing a solo target outside the bank; reads only."""
    previous = await read_solo_states(bridge, timeout_ms)
    if solo["id"] not in previous.solo:
        raise bridge_error("target_not_found", f"soloTrack {solo['name']} is not in the track bank (tracks.list)")
    return previous


async def apply_solo(
    bridge: Any, solo: dict[str, Any], previous: SoloStates, timeout_ms: int, writes: _Writes
) -> tuple[list[str], dict[str, Any]]:
    """Solo `solo` exclusively (the host has no exclusive-solo write): set it on the target and clear every other soloed track.

    Returns (tracks changed so far, result block); a failure part-way restores what was changed.
    """
    target = solo["id"]
    block: dict[str, Any] = {
        "soloed": previous.refs[target],
        "previousSolo": [previous.refs[t] for t, v in previous.solo.items() if v],
        "unsoloed": [],
    }
    changed: list[str] = []
    try:
        for tid in [target, *[t for t in previous.solo if t != target]]:  # the target first, then every other soloed
            want = tid == target
            if previous.solo[tid] != want:
                changed.append(tid)
                require_success(
                    "tracks.set",
                    await bridge.call("tracks.set", {"target": previous.refs[tid], "solo": want}, timeout_ms),
                )
                if tid != target:
                    block["unsoloed"].append(previous.refs[tid])
    except BaseException:
        writes.restore_failed = (await restore_solo(bridge, previous, changed, timeout_ms)).get("restoreFailed", [])
        raise
    return changed, block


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


def check_capture_target(path: str, overwrite: bool, allow_audible: bool) -> None:
    if os.path.exists(path) and not overwrite:
        raise bridge_error("target_exists", f"{path} exists; pass overwrite:true to replace it")
    if not os.path.isdir(os.path.dirname(path)):
        raise bridge_error("invalid_params", f"Directory does not exist: {os.path.dirname(path)}")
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


async def capture(bridge: Any, args: dict[str, Any], timeout_ms: int) -> dict[str, Any]:
    check_platform()
    load_analysis()  # a capture reports its levels: refuse before recording when analysis cannot run
    check_capture_target(args["outPath"], args.get("overwrite", False), args.get("allowAudible", False))
    await require_ready(bridge, timeout_ms)
    solo = args.get("soloTrack")
    previous_solo = await solo_states(bridge, solo, timeout_ms) if solo else None
    writes = _Writes()
    try:
        return await _record(bridge, args, timeout_ms, previous_solo, writes)
    except BridgeError as exc:
        if not (writes.stopped or writes.transport or writes.restore_failed):
            raise
        changed = changed_before(exc, stoppedTracks=writes.stopped, transportStopped=writes.transport)
        if writes.restore_failed:
            changed.result.update(
                outcome="unknown",
                restoreFailed=writes.restore_failed,
                next="Inspect tracks.list and restore the listed solo states with tracks.set.",
            )
        raise changed from exc


@dataclass
class _Writes:
    """The host writes a capture made so far, for a refusal that comes after them."""

    stopped: list[str] = field(default_factory=list)
    transport: bool = False
    restore_failed: list[dict[str, Any]] = field(default_factory=list)


async def _record(
    bridge: Any, args: dict[str, Any], timeout_ms: int, previous_solo: SoloStates | None, writes: _Writes
) -> dict[str, Any]:
    """Isolate, solo, record and put everything back."""
    seconds, path = args["seconds"], args["outPath"]
    allow_audible = args.get("allowAudible", False)
    sources = bitwig_outputs()
    isolation = await isolate(bridge, args, timeout_ms, writes.stopped)
    solo = args.get("soloTrack")
    changed: list[str] = []
    solo_block: dict[str, Any] = {}
    if solo and previous_solo:
        changed, solo_block = await apply_solo(bridge, solo, previous_solo, timeout_ms, writes)
    from_start = args.get("fromStart", True)
    transport_started = False
    unsettled: dict[str, Any] = {}
    node = capture_node()
    created: list[tuple[str, str]] = []
    proc = None
    try:
        proc = spawn(
            [
                "pw-record",
                "-P",
                f"{{ node.name={node} node.autoconnect=false }}",
                "--rate",
                str(RATE),
                "--channels",
                "2",
                "--format",
                "s32",
                path,
            ]
        )
        inputs = await wait_for_inputs(node)
        if proc.poll() is not None:
            err = (proc.stderr.read() or b"").decode(errors="replace").strip() if proc.stderr else ""
            raise bridge_error("job_failed", f"pw-record exited early: {err or proc.returncode}")
        # only links this capture creates; the user's links are never changed
        for src, dst in zip(sources, inputs, strict=False):
            link([src, dst], "connect")
            created.append((src, dst))
        if from_start:
            transport_started = writes.transport = True
            for change in ({"playing": False}, {"position": 0}, {"playing": True}):
                require_success("transport.set", await bridge.call("transport.set", change, timeout_ms))
        started = time.monotonic()
        await sleep(seconds)
        elapsed = time.monotonic() - started
    finally:
        if transport_started:
            try:
                require_success("transport.set", await bridge.call("transport.set", {"playing": False}, timeout_ms))
            except (BridgeError, HostChanged) as exc:  # the main flow's error is more useful; reported below
                unsettled = _failure(exc)
        await stop_recorder(proc)
        for src, dst in created:
            with contextlib.suppress(BridgeError):
                run(["pw-link", "-d", src, dst])
        if previous_solo:
            solo_block.update(await restore_solo(bridge, previous_solo, changed, timeout_ms))
            writes.restore_failed = solo_block.get("restoreFailed", [])
    analysis = load_analysis()
    stats = await asyncio.to_thread(
        analysis.analyze, {"path": path, "mode": "level", "windowSeconds": 60, "channel": "left"}
    )
    if solo_block.get("restoreFailed") and not unsettled:
        unsettled = unknown_result(
            "job_failed",
            "A solo state this capture changed could not be put back (restoreFailed).",
            "Inspect tracks.list and restore the listed solo states with tracks.set.",
        )
    return {
        "outcome": "applied",
        "verification": Verification.FILE_READBACK,
        "path": path,
        "requestedSeconds": seconds,
        "elapsedSeconds": round(elapsed, 3),
        "durationSeconds": stats["durationSeconds"],
        "sampleRate": stats["sampleRate"],
        "channels": stats["channels"],
        "peak": stats["peak"],
        "peakDb": stats["peakDb"],
        "rms": stats["rms"],
        "rmsDb": stats["rmsDb"],
        "clipping": stats["clipping"],
        "silent": stats["peak"] < analysis.SILENT_PEAK,
        "fromStart": from_start,
        "audible": allow_audible,
        "transportStopped": transport_started,
        "source": {"ports": sources, "node": node},
        **isolation,
        **solo_block,
        **unsettled,
    }


def analyze_sync(args: dict[str, Any]) -> dict[str, Any]:
    analysis = load_analysis()
    try:
        result: dict[str, Any] = analysis.analyze(args)
        return result
    except analysis.WavError as exc:
        raise bridge_error("invalid_params", str(exc)) from exc


async def analyze(args: dict[str, Any]) -> dict[str, Any]:
    return await asyncio.to_thread(analyze_sync, args)

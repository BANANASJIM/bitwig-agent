"""Live capture shared by the CLI, MCP and Grid probes."""

from __future__ import annotations

import asyncio
import contextlib
import importlib
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from functools import partial
from sys import platform
from types import ModuleType
from typing import Any, Protocol

from bitwig_agent.audio import checks, offline
from bitwig_agent.audio.checks import require_success
from bitwig_agent.errors import BridgeError, HostChanged, bridge_error, changed_before, unknown_result
from bitwig_agent.protocol.base import Verification

sleep = asyncio.sleep

ProbeCapture = Callable[[], Awaitable[dict[str, Any]]]


class Recorder(Protocol):
    @property
    def audible(self) -> bool: ...

    @property
    def source(self) -> dict[str, Any]: ...

    async def start(self) -> None: ...
    async def stop(self) -> None: ...
    async def readback(self, args: dict[str, Any], analysis: ModuleType) -> dict[str, Any]: ...


@dataclass(frozen=True)
class Backend:
    route: Callable[[Any, dict[str, Any], int], Awaitable[dict[str, Any]]]
    prepare: Callable[
        [Any, dict[str, Any], int, dict[str, Any] | None], contextlib.AbstractAsyncContextManager[Recorder]
    ]
    _check_output: Callable[[bool], None] | None = None
    _check_source: Callable[[], object] | None = None

    async def check_probe_output(self, allow_audible: bool) -> None:
        if self._check_output:
            await asyncio.to_thread(self._check_output, allow_audible)

    async def capture(self, bridge: Any, args: dict[str, Any], timeout_ms: int) -> dict[str, Any]:
        checks.check_capture_target(args["outPath"], args.get("overwrite", False))
        async with self.prepare(bridge, args, timeout_ms, None) as recorder:
            return await record(bridge, args, timeout_ms, recorder)

    @contextlib.asynccontextmanager
    async def probe_capture(
        self, bridge: Any, args: dict[str, Any], timeout_ms: int, status: dict[str, Any]
    ) -> AsyncIterator[ProbeCapture]:
        """Check the source before edits. Recheck at capture or hold a prepared recorder across the edits."""
        if self._check_source:
            await asyncio.to_thread(self._check_source)
            yield partial(self.capture, bridge, args, timeout_ms)
        else:
            checks.check_capture_target(args["outPath"], args.get("overwrite", False))
            async with self.prepare(bridge, args, timeout_ms, status) as recorder:
                yield partial(record, bridge, args, timeout_ms, recorder)


def _backend() -> Backend:
    if platform == "darwin":
        mac = importlib.import_module("bitwig_agent.audio.coreaudio")
        return Backend(mac.route, mac.prepare)
    if platform.startswith("linux"):
        linux = importlib.import_module("bitwig_agent.audio.pipewire")
        linux.check_tools()
        return Backend(linux.route, linux.prepare, linux.require_silent, linux.bitwig_outputs)
    raise bridge_error("unsupported_platform", "Live audio needs Linux with PipeWire or macOS 14.2+ with Core Audio.")


async def route(bridge: Any, args: dict[str, Any], timeout_ms: int) -> dict[str, Any]:
    backend = await asyncio.to_thread(_backend)
    return await backend.route(bridge, args, timeout_ms)


async def preflight() -> Backend:
    backend = await asyncio.to_thread(_backend)
    await asyncio.to_thread(offline.load_analysis)
    return backend


async def capture(bridge: Any, args: dict[str, Any], timeout_ms: int) -> dict[str, Any]:
    backend = await preflight()
    return await backend.capture(bridge, args, timeout_ms)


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
    if solo and others:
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
        for tid in [target, *[t for t in previous.solo if t != target]]:
            want = tid == target
            if previous.solo[tid] != want:
                changed.append(tid)
                try:
                    require_success(
                        "tracks.set",
                        await bridge.call("tracks.set", {"target": previous.refs[tid], "solo": want}, timeout_ms),
                    )
                except HostChanged as exc:
                    if exc.result.get("outcome") == "not_applied":
                        changed.pop()
                    raise
                if tid != target:
                    block["unsoloed"].append(previous.refs[tid])
    except BaseException:
        writes.restore_failed = (await restore_solo(bridge, previous, changed, timeout_ms)).get("restoreFailed", [])
        raise
    return changed, block


_INSPECT_TRANSPORT = "Inspect playback with transport.get before another change."
_RESTORE_SOLO = "Inspect tracks.list and restore the listed solo states with tracks.set."
_INSPECT_BOTH = "Inspect playback with transport.get and tracks.list; restore the listed solo states with tracks.set."


def _merge_writes(result: dict[str, Any], writes: _Writes, original_error: dict[str, Any]) -> None:
    if writes.unsettled:
        result.update(writes.unsettled, captureError=original_error)
    if writes.restore_failed:
        needs_transport = bool(writes.unsettled) or "transport.get" in str(result.get("next", ""))
        result.update(
            outcome="unknown",
            restoreFailed=writes.restore_failed,
            next=_INSPECT_BOTH if needs_transport else _RESTORE_SOLO,
        )


async def record(bridge: Any, args: dict[str, Any], timeout_ms: int, recorder: Recorder) -> dict[str, Any]:
    writes = _Writes()
    try:
        return await _record(bridge, args, timeout_ms, writes, recorder)
    except BridgeError as exc:
        if not writes.recorded:
            raise
        changed = changed_before(exc, stoppedTracks=writes.stopped, transportStopped=writes.transport)
        _merge_writes(changed.result, writes, exc.error)
        raise changed from exc
    except HostChanged as exc:
        if not writes.recorded:
            raise
        original = dict(exc.result)
        result = {**original, "stoppedTracks": writes.stopped, "transportStopped": writes.transport}
        _merge_writes(result, writes, original)
        raise HostChanged(result) from exc


@dataclass
class _Writes:
    """The host writes a capture made so far, for a refusal that comes after them."""

    stopped: list[str] = field(default_factory=list)
    transport: bool = False
    stop_needed: bool = False
    unsettled: dict[str, Any] = field(default_factory=dict)
    restore_failed: list[dict[str, Any]] = field(default_factory=list)

    @property
    def recorded(self) -> bool:
        return bool(self.stopped or self.transport or self.unsettled or self.restore_failed)


async def _play_from_start(bridge: Any, timeout_ms: int, writes: _Writes) -> None:
    """Only a dispatched play can require a compensating stop, including when its reply was lost."""
    try:
        require_success("transport.set", await bridge.call("transport.set", {"playing": False}, timeout_ms))
        writes.transport = True
        require_success("transport.set", await bridge.call("transport.set", {"position": 0}, timeout_ms))
        writes.stop_needed = True
        require_success("transport.set", await bridge.call("transport.set", {"playing": True}, timeout_ms))
    except BridgeError:
        writes.stop_needed = False
        raise
    except HostChanged as exc:
        if exc.result.get("outcome") == "not_applied":
            writes.stop_needed = False
        elif exc.result.get("outcome") == "unknown":
            exc.result.setdefault("next", _INSPECT_TRANSPORT)
        raise


async def _record(
    bridge: Any, args: dict[str, Any], timeout_ms: int, writes: _Writes, recorder: Recorder
) -> dict[str, Any]:
    """Isolate, solo, record and put everything back."""
    seconds, path = args["seconds"], args["outPath"]
    solo = args.get("soloTrack")
    previous_solo = await solo_states(bridge, solo, timeout_ms) if solo else None
    isolation = await isolate(bridge, args, timeout_ms, writes.stopped)
    changed: list[str] = []
    solo_block: dict[str, Any] = {}
    if solo and previous_solo:
        changed, solo_block = await apply_solo(bridge, solo, previous_solo, timeout_ms, writes)
    from_start = args.get("fromStart", True)
    completed = False
    try:
        await recorder.start()
        if from_start:
            await _play_from_start(bridge, timeout_ms, writes)
        started = time.monotonic()
        await sleep(seconds)
        elapsed = time.monotonic() - started
        completed = True
    finally:
        try:
            if writes.stop_needed:
                try:
                    require_success("transport.set", await bridge.call("transport.set", {"playing": False}, timeout_ms))
                except (BridgeError, HostChanged) as exc:
                    writes.unsettled = checks.failure(exc)
                    writes.unsettled["outcome"] = "unknown"
                    writes.unsettled.setdefault("next", _INSPECT_TRANSPORT)
        finally:
            try:
                await recorder.stop()
            except BridgeError:
                if completed:
                    raise
            finally:
                if previous_solo:
                    solo_block.update(await restore_solo(bridge, previous_solo, changed, timeout_ms))
                    writes.restore_failed = solo_block.get("restoreFailed", [])
    stats = await _readback(recorder, args, isolation)
    unsettled = writes.unsettled
    if solo_block.get("restoreFailed") and not unsettled:
        unsettled = unknown_result(
            "job_failed",
            "A solo state this capture changed could not be put back (restoreFailed).",
            _RESTORE_SOLO,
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
        "silent": stats["silent"],
        "fromStart": from_start,
        "audible": recorder.audible,
        "transportStopped": writes.transport,
        "source": recorder.source,
        **isolation,
        **solo_block,
        **unsettled,
    }


async def _readback(recorder: Recorder, args: dict[str, Any], isolation: dict[str, Any]) -> dict[str, Any]:
    analysis = offline.load_analysis()
    stats = await recorder.readback(args, analysis)
    if "allZero" in stats:
        isolation["allZero"] = stats["allZero"]
        if stats["allZero"]:
            isolation.setdefault("warnings", []).append(
                "Both channels contain only zero samples. If unexpected, check playback and system audio recording permission."
            )
    if "silent" not in stats:
        stats["silent"] = stats["peak"] < analysis.SILENT_PEAK
    return stats

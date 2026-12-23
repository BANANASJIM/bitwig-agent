"""Handlers for protocol.COMPOSED tools: Python composites over the host methods."""

from __future__ import annotations

import asyncio
import importlib
from collections.abc import Callable, Coroutine, Mapping, Sequence
from typing import Any

from bitwig_agent.client import HostClient
from bitwig_agent.errors import bridge_error

Handler = Callable[[HostClient | None, dict[str, Any], int], Coroutine[Any, Any, dict[str, Any]]]


def _lazy(module_path: str, attr: str) -> Handler:
    async def call(client: HostClient | None, args: dict[str, Any], timeout_ms: int) -> dict[str, Any]:
        target: Handler = getattr(importlib.import_module(module_path), attr)
        return await target(client, args, timeout_ms)

    return call


async def batch_calls(client: HostClient | None, args: dict[str, Any], timeout_ms: int) -> dict[str, Any]:
    batch = importlib.import_module("bitwig_agent.core.batch")
    result: dict[str, Any] = await batch.handle(client, args, timeout_ms)
    return result


async def audio_analyze(client: HostClient | None, args: dict[str, Any], timeout_ms: int) -> dict[str, Any]:
    offline = importlib.import_module("bitwig_agent.audio.offline")
    result: dict[str, Any] = await offline.analyze(args)
    return result


async def audio_listen(method: str, args: dict[str, Any]) -> dict[str, Any]:
    offline = importlib.import_module("bitwig_agent.audio.offline")
    listen = await asyncio.to_thread(offline.load_audio_module, "listen")
    try:
        result: dict[str, Any] = await asyncio.to_thread(getattr(listen, method), args)
        return result
    except listen.WavError as exc:
        raise bridge_error("invalid_params", str(exc)) from exc


async def audio_excerpt(client: HostClient | None, args: dict[str, Any], timeout_ms: int) -> dict[str, Any]:
    return await audio_listen("excerpt", args)


async def audio_ab(client: HostClient | None, args: dict[str, Any], timeout_ms: int) -> dict[str, Any]:
    return await audio_listen("ab", args)


async def grid_describe(client: HostClient | None, args: dict[str, Any], timeout_ms: int) -> dict[str, Any]:
    grid_docs = importlib.import_module("bitwig_agent.grid.docs")
    result: dict[str, Any] = grid_docs.describe(args)
    return result


async def modulators_describe(client: HostClient | None, args: dict[str, Any], timeout_ms: int) -> dict[str, Any]:
    modulator_docs = importlib.import_module("bitwig_agent.modulator_docs")
    result: dict[str, Any] = modulator_docs.describe(args)
    return result


async def presets_search(client: HostClient | None, args: dict[str, Any], timeout_ms: int) -> dict[str, Any]:
    presets = importlib.import_module("bitwig_agent.presets")
    result: dict[str, Any] = await asyncio.to_thread(presets.search, args)
    return result


_LAZY_HANDLERS: dict[str, tuple[str, str]] = {
    "devices.catalog": ("bitwig_agent.device_catalog", "catalog"),
    "devices.insert": ("bitwig_agent.configured_insert", "devices_insert"),
    "chains.insert": ("bitwig_agent.configured_insert", "chains_insert"),
    "clips.import": ("bitwig_agent.file_import", "clips_import"),
    "notes.get": ("bitwig_agent.notes_voice", "notes_get"),
    "modulators.insert": ("bitwig_agent.configured_insert", "modulators_insert"),
    "grid.apply": ("bitwig_agent.grid.apply", "apply"),
    "grid.export": ("bitwig_agent.grid.export", "export"),
    "grid.probe": ("bitwig_agent.grid.probe", "probe"),
    "grid.render": ("bitwig_agent.grid.render", "render"),
    "jobs.get": ("bitwig_agent.core.jobs", "get"),
    "audio.route": ("bitwig_agent.audio.live", "route"),
    "audio.capture": ("bitwig_agent.audio.live", "capture"),
    "audio.compare": ("bitwig_agent.analysis_tree.audio_compare", "compare_runs"),
    "audio.exportReference": ("bitwig_agent.analysis_tree.audio_compare", "export_reference"),
    "project.analyze": ("bitwig_agent.project_analysis.analyze", "handle"),
    "project.analyzeTree": ("bitwig_agent.analysis_tree.execute", "analyze_tree"),
    "song.view": ("bitwig_agent.song.view", "handle"),
    "song.diff": ("bitwig_agent.song.diff_handler", "handle"),
    "song.beatRelay": ("bitwig_agent.song.relay_handler", "handle"),
    "diagnostics.get": ("bitwig_agent.diagnostics", "diagnostics"),
    "playback.check": ("bitwig_agent.playback_check", "check"),
    "presets.audition": ("bitwig_agent.presets_audition.execute", "audition"),
}

HANDLERS: dict[str, Handler] = {
    "batch": batch_calls,
    "modulators.describe": modulators_describe,
    "grid.describe": grid_describe,
    "audio.analyze": audio_analyze,
    "audio.excerpt": audio_excerpt,
    "audio.ab": audio_ab,
    "presets.search": presets_search,
    **{name: _lazy(module_path, attr) for name, (module_path, attr) in _LAZY_HANDLERS.items()},
}


def is_finished_analyze_tree_run(args: Mapping[str, Any]) -> bool:
    execute = importlib.import_module("bitwig_agent.analysis_tree.execute")
    return bool(execute.is_finished_run(args))


def validate_batch(calls: Sequence[Mapping[str, Any]]) -> Any:
    batch = importlib.import_module("bitwig_agent.core.batch")
    return batch.validate_batch(calls)


async def run(method: str, client: HostClient | None, args: dict[str, Any], timeout_ms: int) -> dict[str, Any]:
    return await HANDLERS[method](client, args, timeout_ms)

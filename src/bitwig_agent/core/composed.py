"""Handlers for protocol.COMPOSED tools: Python composites over the host methods."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from typing import Any

from bitwig_agent import (
    configured_insert,
    device_catalog,
    file_import,
    modulator_docs,
    notes_voice,
    playback_check,
    presets,
)
from bitwig_agent.analysis_tree import audio_compare, execute
from bitwig_agent.audio import live, offline
from bitwig_agent.core import batch, jobs
from bitwig_agent.diagnostics import diagnostics
from bitwig_agent.errors import bridge_error
from bitwig_agent.grid import docs as grid_docs
from bitwig_agent.grid.apply import apply as grid_apply
from bitwig_agent.grid.export import export as grid_export
from bitwig_agent.grid.probe import probe as grid_probe
from bitwig_agent.grid.render import render as grid_render
from bitwig_agent.presets_audition import execute as audition
from bitwig_agent.project_analysis import analyze as project_analysis
from bitwig_agent.song import diff_handler as song_diff
from bitwig_agent.song import relay_handler as song_relay
from bitwig_agent.song import view as song_view


async def batch_calls(client: Any, args: dict[str, Any], timeout_ms: int) -> dict[str, Any]:
    # looked up per call: batch runs each call through invoke, which imports this module
    return await batch.handle(client, args, timeout_ms)


async def audio_analyze(client: Any, args: dict[str, Any], timeout_ms: int) -> dict[str, Any]:
    return await offline.analyze(args)


async def audio_listen(method: str, args: dict[str, Any]) -> dict[str, Any]:
    listen = await asyncio.to_thread(offline.load_audio_module, "listen")
    try:
        result: dict[str, Any] = await asyncio.to_thread(getattr(listen, method), args)
        return result
    except listen.WavError as exc:
        raise bridge_error("invalid_params", str(exc)) from exc


async def audio_excerpt(client: Any, args: dict[str, Any], timeout_ms: int) -> dict[str, Any]:
    return await audio_listen("excerpt", args)


async def audio_ab(client: Any, args: dict[str, Any], timeout_ms: int) -> dict[str, Any]:
    return await audio_listen("ab", args)


async def grid_describe(client: Any, args: dict[str, Any], timeout_ms: int) -> dict[str, Any]:
    return grid_docs.describe(args)  # offline: reads the local Bitwig install, never the host


async def modulators_describe(client: Any, args: dict[str, Any], timeout_ms: int) -> dict[str, Any]:
    return modulator_docs.describe(args)  # offline: the local Bitwig install, never the host


async def presets_search(client: Any, args: dict[str, Any], timeout_ms: int) -> dict[str, Any]:
    return await asyncio.to_thread(presets.search, args)  # offline: reads the local library, never the host


HANDLERS = {
    "batch": batch_calls,
    "devices.catalog": device_catalog.catalog,
    "devices.insert": configured_insert.devices_insert,
    "chains.insert": configured_insert.chains_insert,
    "clips.import": file_import.clips_import,
    "notes.get": notes_voice.notes_get,
    "modulators.insert": configured_insert.modulators_insert,
    "modulators.describe": modulators_describe,
    "grid.apply": grid_apply,
    "grid.export": grid_export,
    "grid.probe": grid_probe,
    "grid.describe": grid_describe,
    "grid.render": grid_render,
    "jobs.get": jobs.get,
    "audio.route": live.route,
    "audio.capture": live.capture,
    "audio.analyze": audio_analyze,
    "audio.excerpt": audio_excerpt,
    "audio.ab": audio_ab,
    "audio.compare": audio_compare.compare_runs,
    "audio.exportReference": audio_compare.export_reference,
    "project.analyze": project_analysis.handle,
    "project.analyzeTree": execute.analyze_tree,
    "song.view": song_view.handle,
    "song.diff": song_diff.handle,
    "song.beatRelay": song_relay.handle,
    "diagnostics.get": diagnostics,
    "playback.check": playback_check.check,
    "presets.search": presets_search,
    "presets.audition": audition.audition,
}


def is_finished_analyze_tree_run(args: Mapping[str, Any]) -> bool:
    return execute.is_finished_run(args)


def validate_batch(calls: Sequence[Mapping[str, Any]]) -> Any:
    return batch.validate_batch(calls)


async def run(method: str, client: Any, args: dict[str, Any], timeout_ms: int) -> dict[str, Any]:
    return await HANDLERS[method](client, args, timeout_ms)

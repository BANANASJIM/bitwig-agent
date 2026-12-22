from __future__ import annotations

from typing import Self

from pydantic import Field, field_validator, model_validator

from bitwig_agent.protocol.annotations import READ
from bitwig_agent.protocol.audio import audio_path
from bitwig_agent.protocol.base import Nonempty, StatusArgs, ToolSpec, omitted
from bitwig_agent.protocol.limits import LONG_TIMEOUT_MS, MIN_TIMEOUT_MS
from bitwig_agent.protocol.tracks import METERS_DEFAULT_WINDOW_MS, METERS_MAX_WINDOW_MS


class DiagnosticsGetArgs(StatusArgs):
    sinceSeconds: int = omitted(
        ge=1, le=86400, description="Look back this many seconds (default 300); exclusive with sinceMarker."
    )
    sinceMarker: str = omitted(
        min_length=1,
        max_length=512,
        description="Opaque marker from a previous diagnostics.get call: only events written after it.",
    )
    maxEvents: int = omitted(ge=1, le=500, description="Keep the newest N deduplicated events (default 50).")

    @model_validator(mode="after")
    def validate_window(self) -> Self:
        if {"sinceSeconds", "sinceMarker"} <= self.model_fields_set:
            raise ValueError("supply at most one of sinceSeconds or sinceMarker")
        return self


DIAGNOSTICS_GET_DESCRIPTION = "Client-side: host problems invisible through the API, read from Bitwig's shared log (Linux ~/.BitwigStudio/log, macOS ~/Library/Logs/Bitwig, Windows %LOCALAPPDATA%/Bitwig Studio or its log subdirectory). One status call picks this instance's log section by process start time; attribution.certain=false says when other instances may be mixed in. Events {time, level, category: grid_rejected|engine|extension|exception|dialog|other, message, count}; grid_rejected = a Grid device silently dropped from the audio network (check after Grid topology writes), engine = the audio engine becoming ready or not. Modal dialogs (Dashboard, Save?, Recover) are NOT in the log. Returns marker: pass it as sinceMarker next time to see only what happened since. grid_rejected bursts WHILE a build is in progress are expected (the graph is incomplete between inserts and cables): only events after the build count, so use the diagnosticsMarker that grid.apply returns as sinceMarker. Default last 300 s, maxEvents 50 (droppedOlderEvents counts the events cut). The log (BITWIG_LOG_PATH overrides) is read from the end in 1 MiB chunks, capped at 64 MiB; not found returns {supported: false, platform, searched, note, dialogs}. The log is shared by all instances and each start writes a 'Starting application version' header: the section is chosen by the process start time of status.instance.pid (Linux /proc, macOS ps after matching the Bitwig launcher and child) within 120 s of a header (attribution.method pid_start_time, else latest_section); attribution.certain is false, with uncertainty[], when status or the start time is unavailable, a later start exists in the log, several instances run, multiple macOS starts match, or the read cap was hit. sinceMarker is valid only for the same section and an unchanged log, otherwise it is ignored with a warnings entry and sinceSeconds applies. Log times are local time. Result: {platform, logPath, window, events[{time, lastTime?, level, component, category, message (at most 300 chars), count, detailLines?, gridComponent?, engineReady?}], summary{counts, totalEvents, engineReady?, gridRejectedComponents?}, marker, attribution, dialogs}; identical consecutive events merge into count, stack-trace lines are only counted in detailLines, known benign noise (realtime priority, Analyzing audio...) is dropped, and so are info lines other than grid rejections, engine lines and notifications (those are kept at any level). Categories: grid_rejected ('component X should be rejected from the network because ...': dropped from the audio network, silent), engine (the audio engine becoming ready or not), extension (warn/error from extension, controller or script components), exception (Java Exception/Error, Caused by), dialog, other (other warn/error). Categories are assigned by log-line patterns, so extension and exception are heuristic. dialog is only the notifications logger (e.g. an update toast), not proof of a blocking modal: the log cannot establish modal state; read dialogOpen and dialog from status."


class PlaybackCheckArgs(StatusArgs):
    windowMs: int = Field(
        default=METERS_DEFAULT_WINDOW_MS,
        ge=50,
        le=METERS_MAX_WINDOW_MS,
        description=f"VU meter sampling window in milliseconds (default {METERS_DEFAULT_WINDOW_MS}, 50..{METERS_MAX_WINDOW_MS}).",
    )
    sinceSeconds: int = omitted(
        ge=1,
        le=86400,
        description="Look back this many seconds in Bitwig's log via diagnostics.get (default 300).",
    )
    compareTo: Nonempty = omitted(
        description="Optional absolute offline audio file path (.wav, .flac, .ogg, .opus, .aiff, .aif, .mp3) to compare against live master metering."
    )
    timeoutMs: int = Field(default=LONG_TIMEOUT_MS, ge=MIN_TIMEOUT_MS, le=LONG_TIMEOUT_MS)

    @field_validator("compareTo")
    @classmethod
    def validate_compare_to(cls, value: str) -> str:
        return audio_path(value)


PLAYBACK_CHECK_DESCRIPTION = (
    "Client-side read-only live playback and silence diagnosis: reads status, context.get, transport.get, tracks.list, "
    "meters.get (over windowMs, default 500), diagnostics.get (sinceSeconds, default 300), optional system audio route "
    "status (audio.route mode=status where supported, else null), and an optional offline render via compareTo "
    "without mutating Bitwig or audio routing. Returns engineActive, playing, automationOverrideActive, dialogOpen, holds, "
    "master {ref, peakMax, rmsMax, silent}, activeTracks, silentTracks, mutedTracks, soloedTracks, armedTracks, "
    "launcherOverriddenTracks, audioRoute, recentDiagnostics, optional offlineComparison, metersError, readErrors, and "
    "diagnosis: an ordered list of {cause, severity, message, next} findings pinpointing the first blocking layer "
    "(engine_inactive, modal_dialog, not_playing, automation_override_active, muted_or_solo_isolation, "
    "master_silent_while_tracks_active, launcher_overrides_arranger, all_tracks_silent, audio_route_silent, "
    "host_diagnostics_errors, offline_live_mismatch, meters_unavailable, tracks_unavailable, or healthy)."
)


SPECS: dict[str, ToolSpec] = {
    "diagnostics.get": ToolSpec(
        DiagnosticsGetArgs,
        DIAGNOSTICS_GET_DESCRIPTION,
        True,
        examples=({"sinceSeconds": 300},),
        host=False,
        records="events",
    ),
    "playback.check": ToolSpec(
        PlaybackCheckArgs,
        PLAYBACK_CHECK_DESCRIPTION,
        True,
        examples=({}, {"windowMs": 1000}),
        host=False,
        annotations=READ,
    ),
}

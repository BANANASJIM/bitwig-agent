from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any

from bitwig_agent.audio import live, offline
from bitwig_agent.diagnostics import PROBLEM_LEVELS, diagnostics
from bitwig_agent.errors import BridgeError
from bitwig_agent.protocol.registry import TOOLS
from bitwig_agent.protocol.tracks import METERS_DEFAULT_WINDOW_MS

SILENT_PEAK = 0.01
STEREO_CHANNELS = 2


@dataclass(frozen=True)
class _Snapshot:
    engine_active: bool | None
    dialog_open: bool | None
    dialog: dict[str, Any] | None
    playing: bool | None
    playback_changed: bool
    meters_complete: bool
    automation_override_active: bool | None
    master_muted: bool
    master: dict[str, Any] | None
    active_tracks: list[dict[str, Any]]
    muted_tracks: list[dict[str, Any]]
    effective_muted_ids: frozenset[str]
    soloed_tracks: list[dict[str, Any]]
    launcher_overridden: list[dict[str, Any]]
    audio_route: dict[str, Any] | None
    recent_diagnostics: list[dict[str, Any]]
    offline_comparison: dict[str, Any] | None
    meters_error: str | None
    read_errors: dict[str, str]


def _finding(cause: str, severity: str, message: str, next_step: str) -> dict[str, str]:
    return {"cause": cause, "severity": severity, "message": message, "next": next_step}


def _master_track(tracks: list[dict[str, Any]]) -> dict[str, Any] | None:
    return next((row for row in tracks if row.get("type") == "Master"), None)


@dataclass(frozen=True)
class _Meters:
    master: dict[str, Any] | None
    active: list[dict[str, Any]]
    silent: list[dict[str, Any]]
    unavailable: list[dict[str, Any]]
    complete: bool


def _classify_meters(
    meters: dict[str, Any] | None,
    master_id: str | None,
    tracks: list[dict[str, Any]],
    *,
    tracks_list_failed: bool,
    window_complete: bool,
) -> _Meters:
    master: dict[str, Any] | None = None
    active: list[dict[str, Any]] = []
    silent: list[dict[str, Any]] = []
    missing = {row["ref"]["id"]: row["ref"] for row in tracks if isinstance(row.get("ref"), dict)}
    for row in (meters or {}).get("tracks") or []:
        ref = row.get("ref")
        if not isinstance(ref, dict) or not isinstance(ref.get("id"), str):
            window_complete = False
            continue
        if not row.get("targetUnchanged", True) or not isinstance(row.get("silent"), bool):
            missing[ref["id"]] = ref
            continue
        missing.pop(ref["id"], None)
        if master_id is not None and ref["id"] == master_id:
            master = {
                "ref": ref,
                "peakMax": row.get("peakMax"),
                "rmsMax": row.get("rmsMax"),
                "silent": row["silent"],
            }
        elif master_id is None and tracks_list_failed and ref.get("name") == "Master":
            continue
        elif row["silent"]:
            silent.append(ref)
        else:
            active.append({"ref": ref, "peakMax": row.get("peakMax"), "rmsMax": row.get("rmsMax")})
    complete = window_complete and master is not None and not missing
    return _Meters(master, active, silent, list(missing.values()), complete)


def _launcher_overridden(context: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        track["ref"]
        for track in context.get("tracks") or []
        if isinstance(track.get("ref"), dict)
        and any(slot.get("playing") is True for slot in track.get("launcherSlots") or [])
    ]


def _problem_events(diag: dict[str, Any] | None) -> list[dict[str, Any]]:
    if not isinstance(diag, dict):
        return []
    return [
        event
        for event in diag.get("events") or []
        if event.get("category") == "grid_rejected"
        or (event.get("category") == "engine" and event.get("engineReady") is False)
        or event.get("level") in PROBLEM_LEVELS
    ]


async def _audio_route_status(client: Any, timeout_ms: int) -> dict[str, Any] | None:
    try:
        status = await live.route(client, {"mode": "status"}, TOOLS["audio.route"].bound(timeout_ms))
    except BridgeError:
        return None
    summary: dict[str, Any] = {
        "silent": bool(status.get("silent")),
        "links": status.get("links", []),
    }
    if "savedSinkModule" in status:
        summary["savedSinkModule"] = status["savedSinkModule"]
    return summary


async def _diagnostics_events(
    client: Any,
    since_seconds: int,
    timeout_ms: int,
    *,
    status: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    try:
        diag = await diagnostics(
            client,
            {"sinceSeconds": since_seconds},
            TOOLS["diagnostics.get"].bound(timeout_ms),
            status=status,
        )
    except BridgeError:
        return []
    return _problem_events(diag)


def _offline_levels_sync(compare_to: str) -> dict[str, Any]:
    source = offline.load_source_sync(compare_to)
    if len(source.channels) >= STEREO_CHANNELS:
        left = offline.analyze_source_sync(source, {"path": compare_to, "mode": "level", "channel": "left"})
        right = offline.analyze_source_sync(source, {"path": compare_to, "mode": "level", "channel": "right"})
        peak = max(float(left["peak"]), float(right["peak"]))
        rms = max(float(left["rms"]), float(right["rms"]))
        peak_db = left.get("peakDb") if float(left["peak"]) >= float(right["peak"]) else right.get("peakDb")
        rms_db = left.get("rmsDb") if float(left["rms"]) >= float(right["rms"]) else right.get("rmsDb")
    else:
        level = offline.analyze_source_sync(source, {"path": compare_to, "mode": "level"})
        peak = float(level["peak"])
        rms = float(level["rms"])
        peak_db = level.get("peakDb")
        rms_db = level.get("rmsDb")
    # Level envelopes round to four decimals, which can move a quiet peak onto the threshold.
    silent = all(
        channel.max(initial=0.0) < SILENT_PEAK and channel.min(initial=0.0) > -SILENT_PEAK
        for channel in source.channels[:STEREO_CHANNELS]
    )
    return {
        "path": compare_to,
        "peak": peak,
        "peakDb": peak_db,
        "rms": rms,
        "rmsDb": rms_db,
        "silent": silent,
    }


async def _read_offline_levels(compare_to: str | None) -> dict[str, Any] | None:
    if compare_to is None:
        return None
    return await asyncio.to_thread(_offline_levels_sync, compare_to)


def _attach_live_match(levels: dict[str, Any], master: dict[str, Any] | None) -> dict[str, Any]:
    master_silent = master["silent"] if isinstance(master, dict) else None
    return {
        **levels,
        "matchesLiveMaster": None if master_silent is None else levels["silent"] == master_silent,
    }


async def _read_meters(client: Any, window_ms: int, timeout_ms: int) -> tuple[dict[str, Any] | None, str | None]:
    try:
        return await client.call("meters.get", {"targets": "all", "windowMs": window_ms}, timeout_ms), None
    except BridgeError as exc:
        return None, str(exc.error.get("message", exc))


def _host_findings(snap: _Snapshot) -> list[dict[str, str]]:
    findings: list[dict[str, str]] = []
    if snap.engine_active is False:
        findings.append(
            _finding(
                "engine_inactive",
                "error",
                "Audio engine is inactive; nothing will sound until the engine is activated.",
                "Run project.activateEngine and re-check with playback.check.",
            )
        )
    if snap.dialog_open is True:
        title = snap.dialog.get("title") if isinstance(snap.dialog, dict) else None
        suffix = f" ({title})" if isinstance(title, str) and title else ""
        findings.append(
            _finding(
                "modal_dialog",
                "error",
                f"A modal dialog{suffix} is open and can block transport or project operations.",
                "Inspect status.dialog and resolve it with dialog.answer or in Bitwig.",
            )
        )
    if snap.playback_changed:
        findings.append(
            _finding(
                "not_playing",
                "warning",
                "Transport changed state during the check. The meter window may include stopped playback.",
                "Re-run playback.check during steady playback.",
            )
        )
    elif snap.playing is False:
        findings.append(
            _finding(
                "not_playing",
                "warning",
                "Transport is stopped; live meters only move while playback is running.",
                "Start playback with transport.set playing=true (consider audio.route mode=silent first), then re-run playback.check.",
            )
        )
    if snap.automation_override_active is True:
        findings.append(
            _finding(
                "automation_override_active",
                "warning",
                "Automation override is active; manually edited parameters are ignoring their automation lanes.",
                "Run transport.set resetAutomationOverrides=true to restore automation playback.",
            )
        )
    return findings


def _effective_muted_ids(tracks: list[dict[str, Any]]) -> frozenset[str]:
    parent_by_id: dict[str, str] = {}
    directly_muted: set[str] = set()
    for row in tracks:
        ref = row.get("ref")
        if not isinstance(ref, dict) or not isinstance(ref.get("id"), str):
            continue
        track_id = ref["id"]
        if row.get("mute") is True:
            directly_muted.add(track_id)
        parent = row.get("parent")
        if isinstance(parent, dict) and isinstance(parent.get("id"), str):
            parent_by_id[track_id] = parent["id"]
    effective = set(directly_muted)
    for track_id in list(parent_by_id):
        seen: set[str] = set()
        current: str | None = track_id
        while current is not None and current not in seen:
            if current in directly_muted:
                effective.add(track_id)
                break
            seen.add(current)
            current = parent_by_id.get(current)
    return frozenset(effective)


def _active_unblocked(snap: _Snapshot) -> bool:
    if not snap.active_tracks:
        return False
    soloed_ids = {ref.get("id") for ref in snap.soloed_tracks if isinstance(ref, dict)}
    if soloed_ids:
        return any(
            row["ref"].get("id") in soloed_ids and row["ref"].get("id") not in snap.effective_muted_ids
            for row in snap.active_tracks
        )
    return any(row["ref"].get("id") not in snap.effective_muted_ids for row in snap.active_tracks)


def _mix_findings(snap: _Snapshot) -> list[dict[str, str]]:
    findings: list[dict[str, str]] = []
    master_silent = snap.master["silent"] if isinstance(snap.master, dict) else None
    if snap.master_muted:
        findings.append(
            _finding(
                "muted_or_solo_isolation",
                "error",
                "Master track is muted.",
                "Unmute the Master track with tracks.set mute=false.",
            )
        )
        return findings
    if snap.playing is not True or snap.playback_changed or master_silent is not True:
        return findings
    if snap.soloed_tracks:
        findings.append(
            _finding(
                "muted_or_solo_isolation",
                "warning",
                "One or more tracks are soloed while the Master bus is silent; other tracks are isolated.",
                "Inspect soloedTracks and clear unwanted solos with tracks.set solo=false.",
            )
        )
    elif snap.muted_tracks:
        findings.append(
            _finding(
                "muted_or_solo_isolation",
                "warning",
                "Tracks are muted while the Master bus is silent.",
                "Inspect mutedTracks and unmute intended tracks with tracks.set mute=false.",
            )
        )
    if _active_unblocked(snap):
        findings.append(
            _finding(
                "master_silent_while_tracks_active",
                "error",
                "Track meters show signal on activeTracks, but the Master bus is silent.",
                "Inspect Master fader/devices (tracks.get, devices.list) and track output routing (tracks.routing.get).",
            )
        )
    if snap.launcher_overridden:
        findings.append(
            _finding(
                "launcher_overrides_arranger",
                "warning",
                "Playing Clip Launcher slots are overriding Arranger playback on launcherOverriddenTracks.",
                "Call launcher.returnToArrangement or launcher.stop to return tracks to the Arranger.",
            )
        )
    if not snap.active_tracks and snap.meters_complete:
        findings.append(
            _finding(
                "all_tracks_silent",
                "error",
                "Transport is playing, but all tracks and the Master bus measured silent over the meter window.",
                "Check clips and notes at the playhead (arranger.list, notes.get), instrument device state (devices.list), and tracks.routing.get.",
            )
        )
    return findings


def _external_findings(snap: _Snapshot) -> list[dict[str, str]]:
    findings: list[dict[str, str]] = []
    if isinstance(snap.audio_route, dict) and snap.audio_route.get("silent") is True:
        findings.append(
            _finding(
                "audio_route_silent",
                "warning",
                "System audio route is directed to a silent tap or null sink; meters may move while speakers stay silent.",
                "Run audio.route mode=restore to reconnect Bitwig output.",
            )
        )
    if snap.recent_diagnostics:
        categories = sorted({str(event.get("category", "other")) for event in snap.recent_diagnostics})
        findings.append(
            _finding(
                "host_diagnostics_errors",
                "warning",
                f"Recent host log shows {len(snap.recent_diagnostics)} problem event(s) ({', '.join(categories)}).",
                "Inspect recentDiagnostics or run diagnostics.get for full host log context.",
            )
        )
    if isinstance(snap.offline_comparison, dict) and snap.offline_comparison.get("matchesLiveMaster") is False:
        message = (
            "Offline render has signal while live Master metering is silent; silence is specific to live playback state."
            if not snap.offline_comparison["silent"]
            else "Offline render is silent while live Master metering is active."
        )
        findings.append(
            _finding(
                "offline_live_mismatch",
                "warning",
                message,
                "Compare live transport position, mute/solo state, and launcher overrides against the exported range.",
            )
        )
    if snap.meters_error is not None:
        findings.append(
            _finding(
                "meters_unavailable",
                "warning",
                f"Live VU metering was unavailable: {snap.meters_error}",
                "Run meters.get directly once the track bank and host metering are ready.",
            )
        )
    elif snap.master is None:
        if "tracks.list" in snap.read_errors:
            findings.append(
                _finding(
                    "tracks_unavailable",
                    "warning",
                    f"Track list was unavailable (tracks.list failed: {snap.read_errors['tracks.list']}); Master track could not be identified.",
                    "Re-run playback.check or inspect tracks.list once the project is stable.",
                )
            )
        else:
            findings.append(
                _finding(
                    "meters_unavailable",
                    "warning",
                    "Master VU meter reading was missing from meters.get.",
                    "Re-run playback.check or inspect tracks.list and meters.get once the project is stable.",
                )
            )
    elif not snap.meters_complete and (not snap.active_tracks or not snap.master["silent"]):
        findings.append(
            _finding(
                "meters_unavailable",
                "warning",
                "Meter coverage was incomplete. Some tracks could not be checked.",
                "Inspect unavailableTracks and re-run playback.check once the track list is stable.",
            )
        )
    return findings


def _diagnose(snap: _Snapshot) -> list[dict[str, str]]:
    findings = [*_host_findings(snap), *_mix_findings(snap), *_external_findings(snap)]
    master_silent = snap.master["silent"] if isinstance(snap.master, dict) else None
    if not findings and snap.engine_active is True and snap.playing is True and master_silent is False:
        findings.append(
            _finding(
                "healthy",
                "ok",
                "Audio engine is active, transport is playing, and the Master bus is outputting signal.",
                "None.",
            )
        )
    return findings


async def _safe_call(client: Any, method: str, timeout_ms: int, read_errors: dict[str, str]) -> dict[str, Any]:
    try:
        result = await client.call(method, {}, TOOLS[method].bound(timeout_ms))
    except BridgeError as exc:
        read_errors[method] = str(exc.error.get("message", exc))
        return {}
    return result if isinstance(result, dict) else {}


async def check(client: Any, args: dict[str, Any], timeout_ms: int) -> dict[str, Any]:
    window_ms = int(args.get("windowMs", METERS_DEFAULT_WINDOW_MS))
    since_seconds = int(args.get("sinceSeconds", 300))
    status = await client.call("status", {}, TOOLS["status"].bound(timeout_ms))
    read_errors: dict[str, str] = {}
    context = await _safe_call(client, "context.get", timeout_ms, read_errors)
    transport = await _safe_call(client, "transport.get", timeout_ms, read_errors)
    listed = await _safe_call(client, "tracks.list", timeout_ms, read_errors)

    compare_to = args.get("compareTo") if isinstance(args.get("compareTo"), str) else None
    meters_task = asyncio.create_task(_read_meters(client, window_ms, timeout_ms))
    route_task = asyncio.create_task(_audio_route_status(client, timeout_ms))
    diag_task = asyncio.create_task(_diagnostics_events(client, since_seconds, timeout_ms, status=status))
    offline_task = asyncio.create_task(_read_offline_levels(compare_to))
    pending: tuple[asyncio.Task[Any], ...] = (meters_task, route_task, diag_task, offline_task)
    try:
        (meters, meters_error), audio_route, recent_diagnostics, offline_levels = await asyncio.gather(*pending)
    except BaseException:
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        raise

    tracks = list(listed.get("tracks") or [])
    master_row = _master_track(tracks)
    master_id = (
        master_row["ref"]["id"] if isinstance(master_row, dict) and isinstance(master_row.get("ref"), dict) else None
    )
    master_muted = bool(master_row.get("mute") is True) if isinstance(master_row, dict) else False
    coverage = _classify_meters(
        meters,
        master_id,
        tracks,
        tracks_list_failed="tracks.list" in read_errors,
        window_complete=listed.get("window", {}).get("complete", True),
    )

    muted_tracks = [row["ref"] for row in tracks if row.get("mute") is True and isinstance(row.get("ref"), dict)]
    soloed_tracks = [row["ref"] for row in tracks if row.get("solo") is True and isinstance(row.get("ref"), dict)]
    armed_from_transport = transport.get("armedTracks")
    armed_tracks = (
        list(armed_from_transport)
        if isinstance(armed_from_transport, list)
        else [row["ref"] for row in tracks if row.get("arm") is True and isinstance(row.get("ref"), dict)]
    )
    launcher_overridden = _launcher_overridden(context)

    engine_active = status.get("engineActive") if "engineActive" in status else context.get("engineActive")
    initial = transport.get("playing") if "playing" in transport else status.get("playing")
    states = [initial, (meters or {}).get("playingAtStart"), (meters or {}).get("playingAtEnd")]
    observed = [state for state in states if isinstance(state, bool)]
    playing = observed[-1] if observed else None
    playback_changed = len(set(observed)) > 1
    automation_override = (
        transport.get("automationOverrideActive")
        if "automationOverrideActive" in transport
        else context.get("automationOverrideActive")
    )
    dialog_open = status.get("dialogOpen")
    holds = list(status.get("holds") or [])

    offline_comparison = (
        _attach_live_match(offline_levels, None if playback_changed else coverage.master)
        if offline_levels is not None
        else None
    )

    snap = _Snapshot(
        engine_active=engine_active,
        dialog_open=dialog_open,
        dialog=status.get("dialog") if isinstance(status.get("dialog"), dict) else None,
        playing=playing,
        playback_changed=playback_changed,
        meters_complete=coverage.complete,
        automation_override_active=automation_override,
        master_muted=master_muted,
        master=coverage.master,
        active_tracks=coverage.active,
        muted_tracks=muted_tracks,
        effective_muted_ids=_effective_muted_ids(tracks),
        soloed_tracks=soloed_tracks,
        launcher_overridden=launcher_overridden,
        audio_route=audio_route,
        recent_diagnostics=recent_diagnostics,
        offline_comparison=offline_comparison,
        meters_error=meters_error,
        read_errors=read_errors,
    )

    result: dict[str, Any] = {
        "engineActive": engine_active,
        "playing": playing,
        "automationOverrideActive": automation_override,
        "dialogOpen": dialog_open,
        "holds": holds,
        "master": coverage.master,
        "activeTracks": coverage.active,
        "silentTracks": coverage.silent,
        "unavailableTracks": coverage.unavailable,
        "metersComplete": coverage.complete,
        "mutedTracks": muted_tracks,
        "soloedTracks": soloed_tracks,
        "armedTracks": armed_tracks,
        "launcherOverriddenTracks": launcher_overridden,
        "audioRoute": audio_route,
        "recentDiagnostics": recent_diagnostics,
        "diagnosis": _diagnose(snap),
    }
    if offline_comparison is not None:
        result["offlineComparison"] = offline_comparison
    if meters_error is not None:
        result["metersError"] = meters_error
    if read_errors:
        result["readErrors"] = read_errors
    return result

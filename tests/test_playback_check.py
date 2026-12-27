from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from typing import Any, cast

import pytest
from audio_golden import write as write_audio
from fakes import write_wav
from pydantic import ValidationError

from bitwig_agent import diagnostics as diag_mod
from bitwig_agent import playback_check
from bitwig_agent.audio import analysis as audio_analysis
from bitwig_agent.core import views
from bitwig_agent.core.invoke import Error, invoke
from bitwig_agent.errors import BridgeError, bridge_error
from bitwig_agent.protocol import TOOLS, validate_call

pytestmark = pytest.mark.anyio

MASTER_ID = "00000000-0000-0000-0000-000000000000"
BASS_ID = "00000000-0000-0000-0000-000000000001"
LEAD_ID = "00000000-0000-0000-0000-000000000002"
MASTER_REF = {"kind": "track", "id": MASTER_ID, "name": "Master"}
BASS_REF = {"kind": "track", "id": BASS_ID, "name": "Bass"}
LEAD_REF = {"kind": "track", "id": LEAD_ID, "name": "Lead"}


def _track_row(
    ref: dict[str, Any],
    kind: str,
    *,
    mute: bool = False,
    solo: bool = False,
    arm: bool = False,
) -> dict[str, Any]:
    return {"ref": ref, "type": kind, "mute": mute, "solo": solo, "arm": arm}


def _meter_row(ref: dict[str, Any], peak: int, *, unchanged: bool = True) -> dict[str, Any]:
    return {
        "ref": ref,
        "targetUnchanged": unchanged,
        "peakMax": {"left": peak, "right": peak},
        "rmsMax": {"left": peak // 2, "right": peak // 2},
        "silent": peak == 0,
    }


def _silent_meters() -> dict[str, Any]:
    return {"tracks": [_meter_row(BASS_REF, 0), _meter_row(MASTER_REF, 0)]}


class FakePlaybackClient:
    def __init__(self, **overrides: Any) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.responses: dict[str, Any] = {
            "status": {
                "engineActive": True,
                "playing": True,
                "dialogOpen": False,
                "holds": [],
            },
            "context.get": {
                "engineActive": True,
                "playing": True,
                "automationOverrideActive": False,
                "tracks": [
                    {"ref": BASS_REF, "launcherSlots": []},
                    {"ref": LEAD_REF, "launcherSlots": []},
                ],
            },
            "transport.get": {
                "playing": True,
                "automationOverrideActive": False,
                "armedTracks": [],
            },
            "tracks.list": {
                "tracks": [
                    _track_row(BASS_REF, "Instrument"),
                    _track_row(LEAD_REF, "Audio"),
                    _track_row(MASTER_REF, "Master"),
                ]
            },
            "meters.get": {
                "tracks": [
                    _meter_row(BASS_REF, 80),
                    _meter_row(LEAD_REF, 0),
                    _meter_row(MASTER_REF, 92),
                ]
            },
        }
        self.responses.update(overrides)

    async def call(self, method: str, params: dict[str, Any], timeout_ms: int = 5000) -> dict[str, Any]:
        self.calls.append((method, params))
        reply = self.responses[method]
        if isinstance(reply, Exception):
            raise reply
        return cast(dict[str, Any], reply)


def _patch_sidecars(
    monkeypatch: pytest.MonkeyPatch,
    *,
    route: Any = None,
    diag: Any = None,
) -> None:
    async def fake_route(client: Any, args: dict[str, Any], timeout_ms: int) -> dict[str, Any]:
        assert args == {"mode": "status"}
        if isinstance(route, Exception):
            raise route
        if route is None:
            raise bridge_error("unsupported_platform", "no live audio backend")
        return cast(dict[str, Any], route)

    async def fake_diag(
        client: Any,
        args: dict[str, Any],
        timeout_ms: int,
        *,
        status: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if isinstance(diag, Exception):
            raise diag
        return cast(dict[str, Any], diag if diag is not None else {"events": []})

    monkeypatch.setattr(playback_check.live, "route", fake_route)
    monkeypatch.setattr(playback_check, "diagnostics", fake_diag)


def test_playback_check_protocol_validation_and_read_only():
    assert TOOLS["playback.check"].read_only is True
    assert views.read_only_allowed("playback.check", allow_local_files=False) is True
    assert validate_call("playback.check", {})[0] == {}
    assert validate_call("playback.check", {"windowMs": 750, "sinceSeconds": 60, "compareTo": "/tmp/mix.wav"})[0] == {
        "windowMs": 750,
        "sinceSeconds": 60,
        "compareTo": "/tmp/mix.wav",
    }
    for bad in (
        {"windowMs": 10},
        {"sinceSeconds": 0},
        {"compareTo": "relative.wav"},
        {"compareTo": "/tmp/mix.txt"},
        {"extra": True},
    ):
        with pytest.raises(ValidationError):
            validate_call("playback.check", bad)


async def test_healthy_playback_check_is_read_only_and_ok(monkeypatch):
    _patch_sidecars(monkeypatch, route={"mode": "status", "silent": False, "links": [{"from": "a", "to": "b"}]})
    client = FakePlaybackClient()
    envelope = await invoke("playback.check", {"windowMs": 600}, client=client, read_only=True)
    assert not isinstance(envelope, Error)
    result = envelope.result
    assert result["engineActive"] is True
    assert result["playing"] is True
    assert result["automationOverrideActive"] is False
    assert result["dialogOpen"] is False
    assert result["holds"] == []
    assert result["master"]["silent"] is False
    assert result["master"]["peakMax"] == {"left": 92, "right": 92}
    assert len(result["activeTracks"]) == 1
    assert result["activeTracks"][0]["ref"] == BASS_REF
    assert result["silentTracks"] == [LEAD_REF]
    assert result["audioRoute"] == {"silent": False, "links": [{"from": "a", "to": "b"}]}
    assert [f["cause"] for f in result["diagnosis"]] == ["healthy"]
    assert result["diagnosis"][0]["severity"] == "ok"
    assert all(TOOLS[m].read_only for m, _ in client.calls)
    assert ("meters.get", {"targets": "all", "windowMs": 600}) in client.calls


async def test_engine_inactive_dialog_stopped_and_automation_override_ordering(monkeypatch):
    _patch_sidecars(monkeypatch)
    client = FakePlaybackClient(
        status={
            "engineActive": False,
            "playing": False,
            "dialogOpen": True,
            "dialog": {"title": "Recover Projects"},
            "holds": [{"id": "grid:1", "ackable": True, "description": "hold"}],
        },
        **{
            "transport.get": {"playing": False, "automationOverrideActive": True},
            "tracks.list": {"tracks": [_track_row(BASS_REF, "Instrument", arm=True), _track_row(MASTER_REF, "Master")]},
            "meters.get": _silent_meters(),
        },
    )
    result = await playback_check.check(client, {}, 5000)
    assert [f["cause"] for f in result["diagnosis"]] == [
        "engine_inactive",
        "modal_dialog",
        "not_playing",
        "automation_override_active",
    ]
    assert "Recover Projects" in result["diagnosis"][1]["message"]
    assert "resetAutomationOverrides=true" in result["diagnosis"][3]["next"]
    assert result["armedTracks"] == [BASS_REF]
    assert result["audioRoute"] is None
    assert len(result["holds"]) == 1


async def test_master_muted_and_master_silent_while_tracks_active(monkeypatch):
    _patch_sidecars(monkeypatch)
    muted_master = FakePlaybackClient(
        **{
            "tracks.list": {
                "tracks": [_track_row(BASS_REF, "Instrument"), _track_row(MASTER_REF, "Master", mute=True)]
            },
            "meters.get": {"tracks": [_meter_row(BASS_REF, 70), _meter_row(MASTER_REF, 0)]},
        }
    )
    res_muted = await playback_check.check(muted_master, {}, 5000)
    assert [f["cause"] for f in res_muted["diagnosis"]] == ["muted_or_solo_isolation"]
    assert MASTER_REF in res_muted["mutedTracks"]

    routed_away = FakePlaybackClient(
        **{
            "meters.get": {
                "tracks": [
                    _meter_row(BASS_REF, 75),
                    _meter_row(LEAD_REF, 10, unchanged=False),
                    _meter_row(MASTER_REF, 0),
                ]
            }
        }
    )
    res_routed = await playback_check.check(routed_away, {}, 5000)
    assert [f["cause"] for f in res_routed["diagnosis"]] == ["master_silent_while_tracks_active"]
    assert len(res_routed["activeTracks"]) == 1


async def test_solo_mute_launcher_override_and_all_tracks_silent(monkeypatch):
    _patch_sidecars(monkeypatch)
    soloed = FakePlaybackClient(
        **{
            "context.get": {
                "engineActive": True,
                "playing": True,
                "tracks": [{"ref": BASS_REF, "launcherSlots": [{"playing": True}]}],
            },
            "tracks.list": {
                "tracks": [_track_row(BASS_REF, "Instrument", solo=True), _track_row(MASTER_REF, "Master")]
            },
            "meters.get": _silent_meters(),
        }
    )
    res_solo = await playback_check.check(soloed, {}, 5000)
    assert [f["cause"] for f in res_solo["diagnosis"]] == [
        "muted_or_solo_isolation",
        "launcher_overrides_arranger",
        "all_tracks_silent",
    ]
    assert res_solo["soloedTracks"] == [BASS_REF]
    assert res_solo["launcherOverriddenTracks"] == [BASS_REF]

    muted = FakePlaybackClient(
        **{
            "tracks.list": {
                "tracks": [_track_row(BASS_REF, "Instrument", mute=True), _track_row(MASTER_REF, "Master")]
            },
            "meters.get": _silent_meters(),
        }
    )
    res_muted = await playback_check.check(muted, {}, 5000)
    assert [f["cause"] for f in res_muted["diagnosis"]] == ["muted_or_solo_isolation", "all_tracks_silent"]

    pre_solo_active = FakePlaybackClient(
        **{
            "tracks.list": {
                "tracks": [
                    _track_row(BASS_REF, "Instrument"),
                    _track_row(LEAD_REF, "Instrument", solo=True),
                    _track_row(MASTER_REF, "Master"),
                ]
            },
            "meters.get": {"tracks": [_meter_row(BASS_REF, 80), _meter_row(LEAD_REF, 0), _meter_row(MASTER_REF, 0)]},
        }
    )
    res_pre_solo = await playback_check.check(pre_solo_active, {}, 5000)
    assert [f["cause"] for f in res_pre_solo["diagnosis"]] == ["muted_or_solo_isolation"]

    pre_mute_active = FakePlaybackClient(
        **{
            "tracks.list": {
                "tracks": [
                    _track_row(BASS_REF, "Instrument", mute=True),
                    _track_row(MASTER_REF, "Master"),
                ]
            },
            "meters.get": {"tracks": [_meter_row(BASS_REF, 80), _meter_row(MASTER_REF, 0)]},
        }
    )
    res_pre_mute = await playback_check.check(pre_mute_active, {}, 5000)
    assert [f["cause"] for f in res_pre_mute["diagnosis"]] == ["muted_or_solo_isolation"]

    soloed_still_active = FakePlaybackClient(
        **{
            "tracks.list": {
                "tracks": [
                    _track_row(BASS_REF, "Instrument", solo=True),
                    _track_row(MASTER_REF, "Master"),
                ]
            },
            "meters.get": {"tracks": [_meter_row(BASS_REF, 80), _meter_row(MASTER_REF, 0)]},
        }
    )
    res_solo_active = await playback_check.check(soloed_still_active, {}, 5000)
    assert [f["cause"] for f in res_solo_active["diagnosis"]] == [
        "muted_or_solo_isolation",
        "master_silent_while_tracks_active",
    ]


async def test_audio_route_silent_diagnostics_and_meters_error(monkeypatch):
    _patch_sidecars(
        monkeypatch,
        route={"mode": "status", "silent": True, "links": [{"from": "o", "to": "bwtest:fl"}], "savedSinkModule": 9},
        diag={
            "events": [
                {"category": "engine", "engineReady": True, "level": "info", "message": "ok"},
                {"category": "grid_rejected", "level": "info", "message": "rejected"},
                {"category": "engine", "engineReady": False, "level": "info", "message": "down"},
                {"category": "extension", "level": "error", "message": "boom"},
            ]
        },
    )
    client = FakePlaybackClient(**{"meters.get": bridge_error("unsupported_scope", "no vu")})
    result = await playback_check.check(client, {"sinceSeconds": 120}, 5000)
    assert result["master"] is None
    assert result["metersError"] == "no vu"
    assert result["audioRoute"]["savedSinkModule"] == 9
    assert len(result["recentDiagnostics"]) == 3
    assert [f["cause"] for f in result["diagnosis"]] == [
        "audio_route_silent",
        "host_diagnostics_errors",
        "meters_unavailable",
    ]

    _patch_sidecars(monkeypatch, diag=bridge_error("not_ready", "log unreadable"))
    res_no_diag = await playback_check.check(FakePlaybackClient(), {}, 5000)
    assert res_no_diag["recentDiagnostics"] == []


async def test_offline_compare_to_parity_and_mismatch(monkeypatch, tmp_path):
    _patch_sidecars(monkeypatch)
    loud_wav = tmp_path / "loud.wav"
    silent_wav = tmp_path / "silent.wav"
    write_wav(loud_wav, [0.5 if i % 2 == 0 else -0.5 for i in range(4800)])
    write_wav(silent_wav, [0.0] * 4800)

    silent_live = FakePlaybackClient(**{"meters.get": _silent_meters()})
    res_mismatch_live = await playback_check.check(silent_live, {"compareTo": str(loud_wav)}, 5000)
    assert res_mismatch_live["offlineComparison"]["silent"] is False
    assert res_mismatch_live["offlineComparison"]["matchesLiveMaster"] is False
    assert "offline_live_mismatch" in [f["cause"] for f in res_mismatch_live["diagnosis"]]

    loud_live = FakePlaybackClient()
    res_mismatch_off = await playback_check.check(loud_live, {"compareTo": str(silent_wav)}, 5000)
    assert res_mismatch_off["offlineComparison"]["silent"] is True
    assert res_mismatch_off["offlineComparison"]["matchesLiveMaster"] is False
    assert [f["cause"] for f in res_mismatch_off["diagnosis"]] == ["offline_live_mismatch"]

    res_match = await playback_check.check(loud_live, {"compareTo": str(loud_wav)}, 5000)
    assert res_match["offlineComparison"]["matchesLiveMaster"] is True
    assert [f["cause"] for f in res_match["diagnosis"]] == ["healthy"]

    antiphase_wav = tmp_path / "antiphase.wav"
    left = [0.5 if i % 2 == 0 else -0.5 for i in range(4800)]
    right = [-x for x in left]
    write_audio(antiphase_wav, [left, right], 48000, 16)
    res_anti = await playback_check.check(loud_live, {"compareTo": str(antiphase_wav)}, 5000)
    assert res_anti["offlineComparison"]["silent"] is False
    assert res_anti["offlineComparison"]["matchesLiveMaster"] is True
    assert [f["cause"] for f in res_anti["diagnosis"]] == ["healthy"]


async def test_muted_parent_group_missing_master_and_modal_read_degradation(monkeypatch):
    _patch_sidecars(monkeypatch)
    group_ref = {"kind": "track", "id": "33333333-3333-3333-3333-333333333333", "name": "Drums"}
    child_row = {**_track_row(BASS_REF, "Instrument"), "parent": group_ref}
    group_muted = FakePlaybackClient(
        **{
            "tracks.list": {
                "tracks": [
                    _track_row(group_ref, "Group", mute=True),
                    child_row,
                    _track_row(MASTER_REF, "Master"),
                ]
            },
            "meters.get": {"tracks": [_meter_row(BASS_REF, 80), _meter_row(MASTER_REF, 0)]},
        }
    )
    res_group = await playback_check.check(group_muted, {}, 5000)
    assert [f["cause"] for f in res_group["diagnosis"]] == ["muted_or_solo_isolation"]

    missing_master = FakePlaybackClient(**{"meters.get": {"tracks": [_meter_row(BASS_REF, 80)]}})
    res_missing = await playback_check.check(missing_master, {}, 5000)
    assert res_missing["master"] is None
    assert [f["cause"] for f in res_missing["diagnosis"]] == ["meters_unavailable"]

    unobserved_host = FakePlaybackClient(
        **{
            "status": {"dialogOpen": False, "holds": []},
            "context.get": {"tracks": []},
            "transport.get": {},
        }
    )
    res_unobs = await playback_check.check(unobserved_host, {}, 5000)
    assert res_unobs["diagnosis"] == []

    modal_blocked = FakePlaybackClient(
        **{
            "status": {"engineActive": False, "dialogOpen": True, "dialog": {"title": "Dashboard"}, "holds": []},
            "context.get": bridge_error("busy", "modal open"),
            "transport.get": bridge_error("not_ready", "no project"),
            "tracks.list": bridge_error("not_ready", "no project"),
            "meters.get": bridge_error("not_ready", "no project"),
        }
    )
    res_modal = await playback_check.check(modal_blocked, {}, 5000)
    assert [f["cause"] for f in res_modal["diagnosis"]] == [
        "engine_inactive",
        "modal_dialog",
        "meters_unavailable",
    ]
    assert res_modal["readErrors"] == {
        "context.get": "modal open",
        "transport.get": "no project",
        "tracks.list": "no project",
    }


async def test_soloed_but_muted_track_and_tracks_list_failure_reporting(monkeypatch):
    _patch_sidecars(monkeypatch)
    solo_and_muted = FakePlaybackClient(
        **{
            "tracks.list": {
                "tracks": [
                    _track_row(BASS_REF, "Instrument", mute=True, solo=True),
                    _track_row(MASTER_REF, "Master"),
                ]
            },
            "meters.get": {"tracks": [_meter_row(BASS_REF, 80), _meter_row(MASTER_REF, 0)]},
        }
    )
    res_solo_muted = await playback_check.check(solo_and_muted, {}, 5000)
    assert [f["cause"] for f in res_solo_muted["diagnosis"]] == ["muted_or_solo_isolation"]
    assert "readErrors" not in res_solo_muted

    group_ref = {"kind": "track", "id": "33333333-3333-3333-3333-333333333333", "name": "Bus"}
    solo_in_muted_group = FakePlaybackClient(
        **{
            "tracks.list": {
                "tracks": [
                    _track_row(group_ref, "Group", mute=True),
                    {**_track_row(BASS_REF, "Instrument", solo=True), "parent": group_ref},
                    _track_row(MASTER_REF, "Master"),
                ]
            },
            "meters.get": {"tracks": [_meter_row(BASS_REF, 80), _meter_row(MASTER_REF, 0)]},
        }
    )
    res_group_solo = await playback_check.check(solo_in_muted_group, {}, 5000)
    assert [f["cause"] for f in res_group_solo["diagnosis"]] == ["muted_or_solo_isolation"]

    tracks_failed = FakePlaybackClient(
        **{
            "tracks.list": bridge_error("not_ready", "track bank busy"),
            "meters.get": {"tracks": [_meter_row(BASS_REF, 80), _meter_row(MASTER_REF, 92)]},
        }
    )
    res_tracks_failed = await playback_check.check(tracks_failed, {}, 5000)
    assert res_tracks_failed["master"] is None
    assert res_tracks_failed["readErrors"] == {"tracks.list": "track bank busy"}
    assert [row["ref"] for row in res_tracks_failed["activeTracks"]] == [BASS_REF]
    assert res_tracks_failed["silentTracks"] == []
    assert [f["cause"] for f in res_tracks_failed["diagnosis"]] == ["tracks_unavailable"]
    assert "tracks.list" in res_tracks_failed["diagnosis"][0]["message"]
    assert "meters.get" not in res_tracks_failed["diagnosis"][0]["message"]


async def test_playback_check_reuses_status_for_diagnostics_and_decodes_stereo_compare_once(monkeypatch, tmp_path):
    log_path = tmp_path / "BitwigStudio.log"
    now = datetime.now().replace(microsecond=0)
    stamp = now.strftime("%Y-%m-%d %H:%M:") + f"{now.second}.000"
    start = now - timedelta(seconds=5)
    start_stamp = start.strftime("%Y-%m-%d %H:%M:") + f"{start.second}.000"
    log_path.write_text(
        f"[{start_stamp} float-main-app info] Starting application version 6.1.10 revision abc\n"
        f"[{stamp} float-extension-host error] Extension 'Bitwig Agent' failed to flush\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("BITWIG_LOG_PATH", str(log_path))
    monkeypatch.setattr(diag_mod, "process_start", lambda pid: None)
    monkeypatch.setattr(diag_mod, "bitwig_processes", lambda: 1)

    async def fake_route(client: Any, args: dict[str, Any], timeout_ms: int) -> dict[str, Any]:
        return {"mode": "status", "silent": False, "links": []}

    monkeypatch.setattr(playback_check.live, "route", fake_route)

    stereo_wav = tmp_path / "stereo.wav"
    left = [0.5 if i % 2 == 0 else -0.5 for i in range(4800)]
    right = [-x for x in left]
    write_audio(stereo_wav, [left, right], 48000, 16)

    load_calls: list[str] = []
    real_load = audio_analysis.load

    def counting_load(path: str) -> Any:
        load_calls.append(path)
        return real_load(path)

    monkeypatch.setattr(audio_analysis, "load", counting_load)

    client = FakePlaybackClient(
        status={
            "engineActive": True,
            "playing": True,
            "dialogOpen": False,
            "holds": [],
            "instance": {"pid": 1234},
        }
    )
    result = await playback_check.check(client, {"compareTo": str(stereo_wav)}, 5000)
    assert sum(1 for method, _ in client.calls if method == "status") == 1
    assert load_calls == [str(stereo_wav)]
    assert result["offlineComparison"]["silent"] is False
    assert result["offlineComparison"]["matchesLiveMaster"] is True
    assert len(result["recentDiagnostics"]) == 1
    assert "host_diagnostics_errors" in [f["cause"] for f in result["diagnosis"]]


async def test_playback_check_cancels_sibling_tasks_when_compare_to_fails(monkeypatch, tmp_path):
    cancelled = False

    async def slow_route(client: Any, args: dict[str, Any], timeout_ms: int) -> dict[str, Any]:
        nonlocal cancelled
        try:
            await asyncio.sleep(10)
        except asyncio.CancelledError:
            cancelled = True
            raise
        return {"mode": "status", "silent": False, "links": []}

    monkeypatch.setattr(playback_check.live, "route", slow_route)
    monkeypatch.setattr(playback_check, "diagnostics", lambda *a, **kw: asyncio.sleep(0, result={"events": []}))

    with pytest.raises(BridgeError):
        await playback_check.check(FakePlaybackClient(), {"compareTo": str(tmp_path / "missing.wav")}, 5000)
    assert cancelled is True


@pytest.mark.parametrize("gap", ["changed", "missing", "unknown", "unidentified", "window"])
async def test_silent_master_requires_complete_meter_coverage(monkeypatch, gap):
    _patch_sidecars(monkeypatch)
    client = FakePlaybackClient()
    rows = [_meter_row(BASS_REF, 0), _meter_row(MASTER_REF, 0)]
    if gap == "window":
        client.responses["tracks.list"]["window"] = {"complete": False}
    if gap != "missing":
        rows.append(_meter_row(LEAD_REF, 0, unchanged=gap != "changed"))
    if gap == "unknown":
        rows[-1].pop("silent")
    if gap == "unidentified":
        rows[-1].pop("ref")
    client.responses["meters.get"] = {"tracks": rows}
    result = await playback_check.check(client, {}, 5000)
    assert result["metersComplete"] is False
    assert result["unavailableTracks"] == ([] if gap == "window" else [LEAD_REF])
    assert result["silentTracks"] == ([BASS_REF, LEAD_REF] if gap == "window" else [BASS_REF])
    assert [f["cause"] for f in result["diagnosis"]] == ["meters_unavailable"]


async def test_changed_master_is_unavailable_even_with_active_track(monkeypatch):
    _patch_sidecars(monkeypatch)
    client = FakePlaybackClient()
    client.responses["meters.get"]["tracks"][-1] = {"ref": MASTER_REF, "targetUnchanged": False}
    result = await playback_check.check(client, {}, 5000)
    assert result["unavailableTracks"] == [MASTER_REF]
    assert result["master"] is None
    assert [f["cause"] for f in result["diagnosis"]] == ["meters_unavailable"]


@pytest.mark.parametrize(("start", "end"), [(True, False), (False, True), (None, False)])
@pytest.mark.parametrize("silent", [False, True])
async def test_transport_transition_suppresses_healthy_and_silence_diagnoses(monkeypatch, start, end, silent):
    _patch_sidecars(monkeypatch)
    client = FakePlaybackClient()
    meters = client.responses["meters.get"]
    meters.update(playingAtStart=start, playingAtEnd=end)
    if silent:
        meters["tracks"] = [_meter_row(ref, 0) for ref in (MASTER_REF, BASS_REF, LEAD_REF)]
    result = await playback_check.check(client, {}, 5000)
    assert result["playing"] is end
    assert result["metersComplete"] is True
    assert [f["cause"] for f in result["diagnosis"]] == ["not_playing"]
    assert "changed" in result["diagnosis"][0]["message"]


@pytest.mark.parametrize(("peak", "silent"), [(0.00999, True), (-0.00999, True), (0.01, False), (-0.01, False)])
@pytest.mark.parametrize("stereo", [False, True])
async def test_offline_silence_uses_unrounded_samples(monkeypatch, tmp_path, peak, silent, stereo):
    _patch_sidecars(monkeypatch)
    path = tmp_path / "boundary.wav"
    channels = [[peak] * 4800]
    if stereo:
        channels.insert(0, [0.0] * 4800)
    write_audio(path, channels, 48000, 64, is_float=True)
    result = await playback_check.check(FakePlaybackClient(), {"compareTo": str(path)}, 5000)
    comparison = result["offlineComparison"]
    assert comparison["peak"] == 0.01
    assert comparison["silent"] is silent
    assert comparison["matchesLiveMaster"] is not silent

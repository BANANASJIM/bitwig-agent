"""song.diff energy comparisons with audioPath and finished project.analyzeTree runs."""

import asyncio
import json
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf
from audio_support import RATE, tone
from fakes import RunningRender
from pydantic import ValidationError
from song_support import Host, bpm_point, only, seen
from song_support import diff_run as run

from bitwig_agent.analysis_tree import execute as tree_execute
from bitwig_agent.errors import BridgeError
from bitwig_agent.protocol import validate_call
from bitwig_agent.song import diff_energy, diff_handler

pytestmark = pytest.mark.usefixtures("in_process_pool")


def write_sections_wav(path: Path, segments: list[tuple[float, float | None]]) -> str:
    chunks = [
        np.zeros(round(seconds * RATE), dtype=np.float64) if db is None else tone(seconds, db)
        for seconds, db in segments
    ]
    sf.write(str(path), np.concatenate(chunks, axis=0), RATE)
    return str(path)


def energy_doc(low: float, high: float, section: str = "pre", vs: str = "verse", **extra: object) -> dict:
    return {"intent": 1, "energy": [{"section": section, "vsSection": vs, "deltaLu": [low, high], **extra}]}


def test_energy_passes_and_fails_with_wav_and_removes_energy_from_not_compared(tmp_path):
    wav = write_sections_wav(tmp_path / "song.wav", [(6.4, -20.0), (6.4, -14.0)])
    res = run(energy_doc(5.0, 7.0, source="ref"), audioPath=wav, offsetBeats=4)
    assert res["findings"] == []
    assert "notCompared" not in res["summary"]

    bad = run(energy_doc(8.0, 10.0, source="ref"), audioPath=wav, offsetBeats=4)
    assert "notCompared" not in bad["summary"]
    assert bad["summary"]["byLevel"] == {"energy": {"different": 1}}
    found = only(bad, "energy.pre-vs-verse")
    assert (found["level"], found["kind"], found["verdict"], found["bar"], found["source"]) == (
        4,
        "different",
        "low",
        5,
        "ref",
    )
    assert 5.5 < found["actual"]["deltaLu"] < 6.5
    assert found["deviationLu"] > 1.5
    assert found["suggestion"] is None


def test_energy_respects_bars_tracks_and_fallback_without_audio(tmp_path):
    wav = write_sections_wav(tmp_path / "song.wav", [(6.4, -20.0), (6.4, -14.0)])
    intent = energy_doc(9.0, 11.0)

    no_audio = run(intent)
    assert no_audio["findings"] == []
    assert no_audio["summary"]["notCompared"] == ["energy"]

    with_tracks = run(intent, audioPath=wav, offsetBeats=4, tracks=["Pad"])
    assert with_tracks["findings"] == []
    assert with_tracks["summary"]["notCompared"] == ["energy"]

    filtered_bars = run(intent, audioPath=wav, offsetBeats=4, bars="1-4")
    assert filtered_bars["findings"] == []
    assert "notCompared" not in filtered_bars["summary"]

    empty_energy = run({"intent": 1, "energy": []}, audioPath=wav, offsetBeats=4)
    assert empty_energy["findings"] == []
    assert "notCompared" not in empty_energy["summary"]


def test_energy_handles_missing_ambiguous_silent_unrendered_and_unreadable(tmp_path):
    wav = write_sections_wav(tmp_path / "silent.wav", [(6.4, -20.0), (6.4, None)])
    spec = energy_doc(1.0, 3.0)
    assert only(run(spec, audioPath=wav, offsetBeats=4), "energy.pre-vs-verse")["reason"] == "silent"

    short_wav = write_sections_wav(tmp_path / "short.wav", [(6.4, -20.0)])
    assert only(run(spec, audioPath=short_wav, offsetBeats=4), "energy.pre-vs-verse")["reason"] == "not_rendered"

    missing = only(run(energy_doc(1.0, 3.0, section="chorus"), audioPath=wav, offsetBeats=4), "energy.chorus-vs-verse")
    assert (missing["kind"], missing["missing"]) == ("missing", ["chorus"])

    unreadable = run(spec, audioPath=str(tmp_path / "does-not-exist.wav"), offsetBeats=4)
    assert only(unreadable, "energy.pre-vs-verse")["kind"] == "unknown"

    _, view_doc = seen(level=0)
    verse_row = next(s for s in view_doc["sections"] if s["name"] == "verse")
    view_doc["sections"].append({**verse_row, "startBeat": 12.0})
    view_path = tmp_path / "view.json"
    view_path.write_text(json.dumps(view_doc), encoding="utf-8")
    ambig = run(spec, viewFile=str(view_path), audioPath=wav, offsetBeats=4)
    assert only(ambig, "energy.pre-vs-verse")["kind"] == "ambiguous"

    view_doc["sections"] = view_doc["sections"][:-1]
    view_doc["song"]["bpm"] = None
    view_path.write_text(json.dumps(view_doc), encoding="utf-8")
    no_tempo = run(spec, viewFile=str(view_path), audioPath=wav, offsetBeats=4)
    assert only(no_tempo, "energy.pre-vs-verse")["reason"] == "tempo_not_observed"


def test_energy_supports_piecewise_tempo_changes(tmp_path):
    host = Host()
    host.lanes["tempo"] = [bpm_point(0, 120), bpm_point(20, 150)]
    wav = write_sections_wav(tmp_path / "tempo.wav", [(2.0, -24.0), (8.0, -20.0), (6.4, -14.0)])
    assert run(energy_doc(5.0, 7.0), host, audioPath=wav)["findings"] == []


class EnergyTreeHost(Host, RunningRender):
    async def read(self, method, params, timeout_ms=5000):
        if method == "status":
            return {"projectName": "Energy Song"}
        if method == "devices.list":
            return {"devices": []}
        if method == "tracks.routing.get":
            return {"output": {"entry": {"kind": "master"}, "name": "Master"}}
        if method == "modulators.list":
            return {"modulators": []}
        if method == "export.audio":
            verse = tone(6.4, -20.0)
            pre = tone(6.4, -14.0)
            tail = tone(max(0.1, (params["end"] - params["start"]) * 0.4 - 12.8), -30.0)
            sig = np.concatenate([verse, pre, tail], axis=0)
            return self.rendered(params, [sig for _ in params["sources"]])
        return await super().read(method, params, timeout_ms)


def test_energy_reads_finished_analyze_tree_run_and_rejects_missing_or_conflicting_args(tmp_path):
    cache_dir = str(tmp_path / "cache")
    tree_params, _ = validate_call(
        "project.analyzeTree",
        {"cacheDir": cache_dir, "start": 4, "end": 36, "modes": ["loudness"]},
    )
    tree_res = asyncio.run(tree_execute.analyze_tree(EnergyTreeHost(), tree_params, 5000))
    run_id = tree_res["runId"]

    ok = run(energy_doc(5.0, 7.0), analyzeTreeRun=run_id, cacheDir=cache_dir)
    assert ok["findings"] == []
    assert "notCompared" not in ok["summary"]

    drift = run(energy_doc(0.0, 2.0), analyzeTreeRun=run_id, cacheDir=cache_dir)
    assert only(drift, "energy.pre-vs-verse")["verdict"] == "high"

    missing_params, _ = validate_call(
        "song.diff",
        {
            "intent": {"intent": 1, "energy": []},
            "analyzeTreeRun": "20261222T000000000000Z-deadbeef",
            "cacheDir": cache_dir,
        },
    )
    with pytest.raises(BridgeError) as missing_run:
        asyncio.run(diff_handler.handle(Host(), missing_params, 5000))
    assert missing_run.value.error["reason"] == "invalid_params"

    for bad in (
        {"audioPath": "/tmp/a.wav", "analyzeTreeRun": run_id},
        {"cacheDir": cache_dir},
        {"analyzeTreeRun": run_id, "offsetBeats": 4},
        {"offsetBeats": 4},
    ):
        with pytest.raises(ValidationError):
            validate_call("song.diff", {"intent": {"intent": 1}, **bad})


def test_energy_boundary_rounding_and_partial_overlap_isolation(tmp_path):
    _, view_doc = seen(level=0)
    view_doc["song"]["bpm"] = 127.0
    view_doc["sections"] = [
        {"name": "verse", "startBeat": 0.0, "endBeat": 16.0, "startBar": 1.0, "endBar": 5.0},
        {"name": "pre", "startBeat": 16.0, "endBeat": 32.0, "startBar": 5.0, "endBar": 9.0},
        {"name": "outro", "startBeat": 32.0, "endBeat": 48.0, "startBar": 9.0, "endBar": 13.0},
    ]
    view_path = tmp_path / "rounding-view.json"
    view_path.write_text(json.dumps(view_doc), encoding="utf-8")

    beats_len = 32.0
    sec_per_beat = 60.0 / 127.0
    frames_short = int(beats_len * sec_per_beat * RATE)
    half = int(16.0 * sec_per_beat * RATE)
    wav_path = tmp_path / "rounding.wav"
    quiet = tone(half / RATE, -20.0)
    loud = tone((frames_short - half) / RATE, -14.0)
    sf.write(str(wav_path), np.concatenate([quiet, loud], axis=0), RATE)

    doc = {
        "intent": 1,
        "energy": [
            {"section": "pre", "vsSection": "verse", "deltaLu": [5.0, 7.0]},
            {"section": "outro", "vsSection": "verse", "deltaLu": [-1.0, 1.0]},
        ],
    }
    res = run(doc, viewFile=str(view_path), audioPath=str(wav_path))
    assert [f["id"] for f in res["findings"]] == ["energy.outro-vs-verse"]
    assert res["findings"][0]["kind"] == "unknown"
    assert res["findings"][0]["reason"] == "not_rendered"
    assert diff_energy.BOUNDARY_EPSILON_SECONDS > 0


def test_resolve_analyze_tree_run_handles_corrupt_tree_json_and_bool_floor(tmp_path):
    cache_dir = tmp_path / "cache"
    run_id = "20261223T000000000000Z-deadbeef"
    run_dir = cache_dir / "proj" / run_id
    run_dir.mkdir(parents=True)
    (run_dir / "result.json").write_text("{}", encoding="utf-8")

    for bad in (
        b"{broken",
        b"\xff\xfe",
        b"[]",
        b'{"nodes": []}',
        b'{"nodes": [{"id": "mix", "file": "/x.wav"}]}',
        b'{"nodes": [{"id": "mix", "file": "/x.wav"}], "span": 1}',
    ):
        (run_dir / "tree.json").write_bytes(bad)
        with pytest.raises(BridgeError) as exc:
            diff_energy.resolve_analyze_tree_run(run_id, str(cache_dir))
        assert exc.value.error["reason"] == "invalid_file"

    for floor_value, expected_floor in ((True, None), (0.25, 0.25)):
        valid_tree = {
            "nodes": [{"id": "mix", "file": "/x.wav", "thresholds": {"loudness.integratedLufs": floor_value}}],
            "span": {"start": 8.0, "prerollBeats": 4.0},
        }
        (run_dir / "tree.json").write_text(json.dumps(valid_tree), encoding="utf-8")
        assert diff_energy.resolve_analyze_tree_run(run_id, str(cache_dir)) == ("/x.wav", 4.0, expected_floor)


def test_energy_unknown_findings_respect_bars_scope(tmp_path):
    short_wav = write_sections_wav(tmp_path / "short.wav", [(6.4, -20.0)])
    silent_wav = write_sections_wav(tmp_path / "silent.wav", [(6.4, -20.0), (6.4, None)])
    spec = energy_doc(1.0, 3.0)

    for wav, reason in (
        (short_wav, "not_rendered"),
        (silent_wav, "silent"),
        (str(tmp_path / "missing.wav"), "invalid_params"),
    ):
        scoped_out = run(spec, audioPath=wav, offsetBeats=4, bars="1-4")
        assert scoped_out["findings"] == []
        scoped_in = run(spec, audioPath=wav, offsetBeats=4, bars="5-8")
        found = only(scoped_in, "energy.pre-vs-verse")
        assert (found["kind"], found["bar"], found["reason"]) == ("unknown", 5, reason)

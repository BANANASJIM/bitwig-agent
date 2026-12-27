"""project.analyzeTree: the plan, the findings and the run, over a fake host that renders synthetic tones.

The fake encodes only what the host does: export.audio writes one file per source in `sources` order
(`<baseName>-NN.<type>`) and reports each with its source ref; a group renders its own channel; a render of a source
with a random element differs from the next. Reads are the ones project.analyze makes."""

import asyncio
import json
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import soundfile as sf
from audio_support import RATE, tone
from fakes import ARRANGER_FRAME, ProjectReads, RunningRender, project_read, track_ref
from pydantic import ValidationError

from bitwig_agent.analysis.sections import ConstantMeter
from bitwig_agent.analysis_tree import cache, classify, execute, findings, noise, plan, reference
from bitwig_agent.analysis_tree.reference import Reference, Source, Stat
from bitwig_agent.analysis_tree.taxonomy import Classified
from bitwig_agent.audio import analysis as audio_analysis
from bitwig_agent.core.invoke import Result, Running, invoke
from bitwig_agent.errors import BridgeError, HostChanged, bridge_error
from bitwig_agent.frontends.cli import exit_code
from bitwig_agent.project_analysis import acquire
from bitwig_agent.project_analysis.model import Note, Region, Song, Track, TrackChain
from bitwig_agent.protocol import TOOLS, validate_call
from bitwig_agent.protocol.analysis import DRUM_CATEGORIES, TREE_ROLES
from bitwig_agent.protocol.base import leaf_rule_holds
from bitwig_agent.song import view as song_view

pytestmark = pytest.mark.usefixtures("in_process_pool")


def uuid(n):
    return f"00000000-0000-4000-8000-{n:012d}"


BUS, KICK, HAT, BASS, IDLE, MUTED = (
    track_ref(uuid(1), "Drums"),
    track_ref(uuid(2), "Kick"),
    track_ref(uuid(3), "Hat"),
    track_ref(uuid(4), "Bass"),
    track_ref(uuid(5), "Idle"),
    track_ref(uuid(6), "Muted Pad"),
)
LEVELS = {BUS["id"]: -14.0, KICK["id"]: -20.0, HAT["id"]: -26.0, BASS["id"]: -18.0, "master": -10.0}


def clip(track, start, length=8):
    ref = {"kind": "clip", "track": track, "start": start, "name": track["id"]}
    return {"ref": ref, "name": track["id"], "start": start, "length": length, "kind": "instrument", "playStart": 0}


ARRANGER = {
    "clips": [clip(KICK, 0), clip(HAT, 0), clip(BASS, 0), clip(IDLE, 64, 4), clip(MUTED, 0)],
    **ARRANGER_FRAME,
}


class TreeHost(ProjectReads, RunningRender):
    """tracks.list, arranger.list, notes, devices and routing of a small grouped project, and export.audio."""

    def __init__(self, folder: Path, answer=None):
        self.folder = folder
        self.answer = answer
        self.levels = dict(LEVELS)
        self.calls: list[str] = []
        self.exports: list[dict] = []
        self.waits: dict[str, int] = {}
        self.hat_noise: dict[int, float] = {}  # export number -> noise of the Hat in it (default 0.003)

    async def call(self, method, params, timeout_ms=5000):
        self.calls.append(method)
        self.waits[method] = timeout_ms
        if method == "project.read":
            return await project_read(self.read, params)
        return await self.read(method, params)

    def status(self, params):
        return {"projectName": "Tree Test"}

    def tracks_list(self, params):
        row = {"mute": False, "parent": None}
        return {
            "window": {"complete": True},
            "tracks": [
                {**row, "ref": BUS, "name": "Drums", "type": "Group"},
                {**row, "ref": KICK, "name": "Kick", "type": "Instrument", "parent": BUS},
                {**row, "ref": HAT, "name": "Hat", "type": "Instrument", "parent": BUS},
                {**row, "ref": BASS, "name": "Bass", "type": "Instrument"},
                {**row, "ref": IDLE, "name": "Idle", "type": "Instrument"},
                {**row, "ref": MUTED, "name": "Muted Pad", "type": "Instrument", "mute": True},
            ],
        }

    def arranger_list(self, params):
        return ARRANGER

    def notes_get(self, params):
        pitch = {KICK["id"]: 36, HAT["id"]: 42, BASS["id"]: 36}.get(params["target"]["track"]["id"], 60)
        return {"notes": [{"beat": 0, "pitch": pitch, "velocity": 90, "duration": 1}], "complete": True}

    def devices_list(self, params):
        return {"devices": []}

    def tracks_routing_get(self, params):
        return {"output": {"entry": {"kind": "master"}, "name": "Master"}}

    def export_audio(self, params):
        if self.answer is not None:
            return self.answer
        self.exports.append(params)
        seconds = (params["end"] - params["start"]) * 0.5
        count = len(self.exports)
        signals = []
        for source in params["sources"]:
            key = "master" if source == "master" else source["id"]
            signal = tone(seconds, self.levels[key])
            if key == HAT["id"]:  # a random element: every render differs
                signal = signal + np.random.default_rng(count).normal(0, self.hat_noise.get(count, 0.003), signal.shape)
            signals.append(signal)
        return self.rendered(params, signals)


def reference_file(folder: Path) -> str:
    stat = lambda low, high: Stat(min=low, max=high, median=(low + high) / 2, n=1)  # noqa: E731
    built = Reference(
        source=Source(kind="external", label="fixture"),
        levels={
            "mix": {"loudness.integratedLufs": stat(-30, -20)},
            "group:drums": {"loudness.integratedLufs": stat(-20, -10)},
            "cat:kick": {"loudness.integratedLufs": stat(-40, -30)},
            "cat:hats": {"loudness.integratedLufs": stat(-40, -10)},
            "track:bass": {"loudness.integratedLufs": stat(-25, -15)},
        },
    )
    path = folder / "ref.json"
    path.write_text(reference.dump(built), encoding="utf-8")
    return str(path)


def run(tmp_path, host=None, **args):
    host = host or TreeHost(tmp_path)
    params, _ = validate_call("project.analyzeTree", {"cacheDir": str(tmp_path / "cache"), "end": 8, **args})
    return host, asyncio.run(execute.analyze_tree(host, params, 5000))


def by_id(result):
    return {n["id"]: n for n in result["tree"]["nodes"]}


# The run


def test_one_job_renders_the_mix_the_group_and_every_playing_track_and_each_is_compared_with_its_level(tmp_path):
    host, result = run(tmp_path, reference=reference_file(tmp_path))
    (export,) = host.exports
    assert [s if s == "master" else s["name"] for s in export["sources"]] == ["master", "Drums", "Kick", "Hat", "Bass"]
    assert (export["start"], export["end"], export["fileType"], export["bitDepth"]) == (0, 12.0, "flac", 24)  # +1 bar
    nodes = by_id(result)
    assert {k: (n["kind"], n["parent"], n["level"]) for k, n in nodes.items()} == {
        "mix": ("mix", None, "mix"),
        "group:Drums": ("group", "mix", "group:drums"),
        "track:Kick": ("track", "group:Drums", "cat:kick"),
        "track:Hat": ("track", "group:Drums", "cat:hats"),
        "track:Bass": ("track", "mix", "track:bass"),
    }
    assert nodes["group:Drums"]["children"] == ["track:Kick", "track:Hat"]
    assert nodes["track:Kick"]["role"] == {"role": "drums", "confidence": "high", "source": "group", "group": BUS["id"]}
    assert nodes["track:Bass"]["role"]["source"] == "name"
    assert result["skipped"] == [
        {"node": "track:Idle", "reason": "plays nothing in the span"},
        {"node": "track:Muted Pad", "reason": "muted"},
    ]
    hit = {f["node"]: f for f in result["findings"]}
    assert set(hit) == {"mix", "track:Kick"}  # the others are inside their ranges
    kick = hit["track:Kick"]
    assert (kick["verdict"], kick["method"], kick["level"], kick["confidence"]) == ("high", "stem", "cat:kick", "high")
    assert kick["attribution"] == {"parent": "group:Drums"}
    assert kick["refs"] == {"track": KICK}
    assert hit["mix"]["refs"] == {"source": "master"}
    assert hit["mix"]["attribution"] is None
    assert result["summary"]["compared"] == 5
    assert result["summary"]["skipped"] == 2
    assert leaf_rule_holds(result)
    assert result["outcome"] == "applied"
    assert result["cost"]["jobs"] == 1
    assert result["cost"]["writes"] == 0
    assert result["cost"]["cacheHits"] == 0
    assert result["cost"]["reads"] == len(host.calls) - 1  # every call but the export
    cost = result["cost"]
    assert cost["renderedSeconds"] == 6.0  # 12 beats at 120 bpm, once
    assert 0 <= cost["renderWallSeconds"] <= cost["wallSeconds"]


def test_a_render_waits_for_what_is_left_of_the_budget_and_a_read_keeps_its_own_ceiling(tmp_path):
    host = TreeHost(tmp_path)
    params, _ = validate_call(
        "project.analyzeTree", {"cacheDir": str(tmp_path / "cache"), "end": 8, "timeoutMs": 600000}
    )
    asyncio.run(execute.analyze_tree(host, params, 600000))
    assert 590000 < host.waits["export.audio"] <= TOOLS["export.audio"].max_timeout_ms == 600000
    reads = {m: w for m, w in host.waits.items() if m != "export.audio"}
    assert reads == {m: TOOLS[m].max_timeout_ms for m in reads}


def test_a_render_that_outlives_its_wait_is_followed_with_jobs_get_until_it_ends(tmp_path, monkeypatch):
    async def instant(seconds):
        return None

    monkeypatch.setattr(execute.jobs, "sleep", instant)
    host = TreeHost(tmp_path)
    host.follows, host.running = True, 2
    _, result = run(tmp_path, host)
    assert result["outcome"] == "applied"
    assert host.calls.count("export.audio") == 1
    assert host.calls.count("jobs.get") == 3
    assert result["cost"]["jobs"] == 1
    assert result["summary"]["nodes"] == 5


def spent_clock(monkeypatch):
    now = [0.0]

    async def sleep(seconds):
        now[0] += seconds

    monkeypatch.setattr(execute.jobs, "sleep", sleep)
    monkeypatch.setattr(execute.jobs, "clock", lambda: now[0])
    return now


def running(tmp_path, monkeypatch, **args):
    """A call whose render is still running when its budget is spent: the host and the running handle."""
    now = spent_clock(monkeypatch)
    host = TreeHost(tmp_path)
    host.follows, host.running = True, 10**9
    with pytest.raises(HostChanged) as stopped:
        run(tmp_path, host, **args)
    assert now[0] == 5.0
    return host, stopped.value.result


def ended(tmp_path, monkeypatch, **args):
    """The same, once Bitwig has finished the render."""
    host, handle = running(tmp_path, monkeypatch, **args)
    host.running = 0
    return host, handle


def stays_pending(tmp_path, handle):
    (folder,) = (tmp_path / "cache").glob(f"*/{handle['runId']}")
    assert (folder / "pending.json").is_file()
    assert not (folder / execute.RESULT).exists()


def follow(tmp_path, host, run_id, **args):
    params, _ = validate_call("project.analyzeTree", {"run": run_id, "cacheDir": str(tmp_path / "cache"), **args})
    return asyncio.run(execute.analyze_tree(host, params, 5000))


def test_a_render_still_running_when_the_whole_budget_is_spent_is_a_running_handle_with_its_run(tmp_path, monkeypatch):
    host, handle = running(tmp_path, monkeypatch)
    assert "outcome" not in handle
    assert handle["job"]["id"] == host.JOB
    assert handle["job"]["state"] == "running"
    assert handle["next"] == f"project.analyzeTree run={handle['runId']} cacheDir={tmp_path / 'cache'}"
    assert host.calls.count("export.audio") == 1
    stays_pending(tmp_path, handle)
    envelope = asyncio.run(invoke("project.analyzeTree", {"cacheDir": str(tmp_path / "cache"), "end": 8}, host))
    assert isinstance(envelope, Running)
    assert exit_code(envelope) == 4


def test_run_follows_the_stored_render_and_measures_it_without_rendering_again(tmp_path, monkeypatch):
    host, handle = running(tmp_path, monkeypatch)
    host.running = 1
    result = follow(tmp_path, host, handle["runId"])
    assert result["runId"] == handle["runId"]
    assert result["outcome"] == "applied"
    assert result["summary"]["nodes"] == 5
    assert host.calls.count("export.audio") == 1
    assert result["cost"]["jobs"] == 1
    (folder,) = (tmp_path / "cache").glob(f"*/{handle['runId']}")
    assert not (folder / "pending.json").exists()
    stored = follow(tmp_path, TreeHost(tmp_path), handle["runId"], limit=1)
    assert stored["stored"] is True
    assert len(stored["findings"]) <= 1


def test_run_pages_the_result_it_measures_with_the_paging_it_is_given(tmp_path, monkeypatch):
    host, handle = ended(tmp_path, monkeypatch, reference=reference_file(tmp_path))
    result = follow(tmp_path, host, handle["runId"], nodeLimit=2)
    assert len(result["tree"]["nodes"]) == 2
    assert result["tree"]["total"] == 5
    assert "stored" not in result


def test_run_on_a_render_that_still_runs_returns_the_same_handle_and_never_renders_again(tmp_path, monkeypatch):
    host, handle = running(tmp_path, monkeypatch)
    with pytest.raises(HostChanged) as stopped:
        follow(tmp_path, host, handle["runId"])
    second = stopped.value.result
    assert (second["runId"], second["job"]["id"]) == (handle["runId"], handle["job"]["id"])
    assert second["next"] == handle["next"]
    assert host.calls.count("export.audio") == 1


def test_run_after_the_project_changed_refuses_and_measures_nothing(tmp_path, monkeypatch):
    host, handle = ended(tmp_path, monkeypatch)
    monkeypatch.setattr(TreeHost, "arranger_list", lambda self, params: {**ARRANGER, "tempo": 90})
    with pytest.raises(BridgeError) as refused:
        follow(tmp_path, host, handle["runId"])
    assert refused.value.error["reason"] == "target_changed"
    assert host.calls.count("export.audio") == 1
    stays_pending(tmp_path, handle)


def test_a_calibrate_run_is_followed_through_its_remaining_renders(tmp_path, monkeypatch):
    host, handle = ended(tmp_path, monkeypatch, calibrate=True)
    held = json.loads(next((tmp_path / "cache").glob(f"*/{handle['runId']}/pending.json")).read_text(encoding="utf-8"))
    assert held["phase"] == "warmup"
    result = follow(tmp_path, host, handle["runId"])
    assert result["outcome"] == "applied"
    assert host.calls.count("export.audio") == 4
    assert result["cost"]["jobs"] == 4
    assert set(result["noise"]) == {n["id"] for n in result["tree"]["nodes"]}


def test_a_render_dispatched_without_its_job_seen_is_unknown_on_resume_and_never_sent_again(tmp_path):
    answer = {"outcome": "unknown", "reason": "deadline", "message": "still running"}
    host = TreeHost(tmp_path, answer)
    with pytest.raises(HostChanged):
        run(tmp_path, host)
    (folder,) = (tmp_path / "cache").glob("*/*Z-*")
    assert json.loads((folder / "pending.json").read_text(encoding="utf-8"))["job"] is None
    with pytest.raises(HostChanged) as stopped:
        follow(tmp_path, host, folder.name)
    result = stopped.value.result
    assert (result["outcome"], result["reason"]) == ("unknown", "not_observed")
    assert "never resend" in result["next"]
    assert host.calls.count("export.audio") == 1


def test_a_refused_render_is_not_taken_for_one_dispatched_and_a_resume_can_send_it(tmp_path):
    answer = {"outcome": "not_applied", "reason": "busy", "message": "A render runs."}
    host = TreeHost(tmp_path, answer)
    with pytest.raises(HostChanged):
        run(tmp_path, host)
    (folder,) = (tmp_path / "cache").glob("*/*Z-*")
    held = json.loads((folder / "pending.json").read_text(encoding="utf-8"))
    assert (held["phase"], held["job"]) == (None, None)


def test_a_second_resume_of_the_same_run_is_busy_and_sends_nothing(tmp_path, monkeypatch):
    host, handle = ended(tmp_path, monkeypatch)
    (folder,) = (tmp_path / "cache").glob(f"*/{handle['runId']}")
    with cache.exclusive(folder, "again"), pytest.raises(BridgeError) as busy:
        follow(tmp_path, host, handle["runId"])
    assert busy.value.error["reason"] == "busy"
    assert "run=" in busy.value.error["next"]
    assert host.calls.count("export.audio") == 1
    assert follow(tmp_path, host, handle["runId"])["outcome"] == "applied"


def test_a_resume_in_the_middle_of_a_calibrate_run_continues_from_that_render_without_sending_it_again(
    tmp_path, monkeypatch
):
    now = spent_clock(monkeypatch)
    host = TreeHost(tmp_path)
    host.follows = True
    sent = host.export_audio

    def slow_after_the_first(params):
        answer = sent(params)
        host.running = 10**9 if len(host.exports) == 2 else 0
        return answer

    monkeypatch.setattr(host, "export_audio", slow_after_the_first)
    with pytest.raises(HostChanged) as stopped:
        run(tmp_path, host, calibrate=True)
    handle = stopped.value.result
    assert now[0] == 5.0
    held = json.loads(next((tmp_path / "cache").glob(f"*/{handle['runId']}/pending.json")).read_text(encoding="utf-8"))
    assert (held["phase"], sorted(held["files"])) == ("render", ["warmup"])
    assert held["cost"]["renders"] == 2
    host.running = 0
    result = follow(tmp_path, host, handle["runId"])
    assert host.calls.count("export.audio") == 4
    assert result["cost"]["jobs"] == 4


def test_a_crash_after_the_result_is_written_keeps_the_calibration_files_and_the_result_stands(tmp_path, monkeypatch):
    def crash(self):
        raise RuntimeError("killed")

    monkeypatch.setattr(execute.Pending, "close", crash)
    with pytest.raises(RuntimeError, match="killed"):
        run(tmp_path, TreeHost(tmp_path), calibrate=True)
    (folder,) = (tmp_path / "cache").glob("*/*Z-*")
    assert (folder / execute.RESULT).is_file()
    assert (folder / "repeat1").is_dir()
    assert follow(tmp_path, TreeHost(tmp_path), folder.name)["stored"] is True


def test_run_with_no_result_and_no_render_to_follow_is_refused(tmp_path):
    host = TreeHost(tmp_path)
    bare = tmp_path / "cache" / "Tree_Test" / "20261212T000000000000Z-0123abcd"
    bare.mkdir(parents=True)
    with pytest.raises(BridgeError, match="no result"):
        follow(tmp_path, host, bare.name)
    assert host.calls == []


def test_an_acknowledged_render_is_a_running_handle_and_is_not_followed(tmp_path, monkeypatch):
    host = TreeHost(tmp_path)
    host.follows, host.running = True, 10**9
    handle = host.handle()
    handle["job"]["acknowledged"] = True
    monkeypatch.setattr(host, "handle", lambda: handle)
    with pytest.raises(HostChanged) as stopped:
        run(tmp_path, host)
    result = stopped.value.result
    assert "outcome" not in result
    assert result["job"]["state"] == "running"
    assert result["next"].startswith("project.analyzeTree run=")
    assert "acknowledged" in result["message"]
    assert "jobs.get" not in host.calls


def test_a_followed_render_whose_job_cannot_be_read_ends_unknown_not_as_an_error(tmp_path, monkeypatch):
    host = TreeHost(tmp_path)
    host.follows = True

    def gone(self, params):
        raise bridge_error("target_not_found", f"No current job has id {self.JOB}.")

    monkeypatch.setattr(TreeHost, "jobs_get", gone)
    with pytest.raises(HostChanged) as stopped:
        run(tmp_path, host)
    result = stopped.value.result
    assert (result["outcome"], result["reason"]) == ("unknown", "target_not_found")
    assert "never resend" in result["next"]


def test_a_followed_render_that_ends_unknown_is_never_retried(tmp_path, monkeypatch):
    host = TreeHost(tmp_path)
    host.follows = True
    unknown = {"outcome": "unknown", "reason": "readback_mismatch", "message": "m", "next": "Inspect the files."}

    def ended(self, params):
        return {**unknown, "job": {"id": self.JOB, "method": "export.audio", "state": "completed"}}

    monkeypatch.setattr(TreeHost, "jobs_get", ended)
    with pytest.raises(HostChanged) as stopped:
        run(tmp_path, host)
    assert stopped.value.result["outcome"] == "unknown"
    assert host.calls.count("export.audio") == 1


def test_a_cached_measurement_is_bound_to_the_file_of_this_run(tmp_path):
    host = TreeHost(tmp_path)
    first = run(tmp_path, host)[1]
    second = run(tmp_path, host)[1]
    assert second["cost"]["cacheHits"] > 0
    paths: dict[str, set[str]] = {}
    for result in (first, second):
        for row in json.loads(Path(result["tree"]["path"]).read_text(encoding="utf-8"))["nodes"]:
            assert {e["path"] for e in row["metrics"].values()} == {row["file"]}
            paths.setdefault(row["id"], set()).add(row["file"])
    assert all(len(files) == 2 for files in paths.values())  # each run names its own render


def test_the_tree_file_holds_every_node_with_its_values_and_the_file_it_was_measured_from(tmp_path):
    _, result = run(tmp_path, reference=reference_file(tmp_path))
    saved = json.loads(Path(result["tree"]["path"]).read_text(encoding="utf-8"))
    assert saved["runId"] == result["runId"]
    assert saved["reference"] == "fixture"
    assert saved["span"] == {"start": 0.0, "end": 8.0, "tailBeats": 4.0}
    kick = next(n for n in saved["nodes"] if n["id"] == "track:Kick")
    assert Path(kick["file"]).exists()
    assert "values" in kick
    assert kick["values"]["loudness.integratedLufs"] == pytest.approx(-20.0, abs=0.1)
    assert by_id(result)["track:Kick"]["values"] == kick["values"]  # the paged row carries the measured values
    assert not {"metrics", "thresholds"} & by_id(result)["track:Kick"].keys()  # but not the envelopes
    assert kick["metrics"]["loudness"]["units"]["integratedLufs"] == "LUFS"  # the envelope as audio.analyze gave it
    assert set(kick["metrics"]) == {"loudness", "spectrum"}
    assert "provenance" in kick["metrics"]["loudness"]
    assert len(saved["viewHash"]) == 64
    assert saved["viewHash"] == result["viewHash"]


def test_a_second_run_takes_the_measurements_from_the_cache_but_renders_again(tmp_path):
    host = TreeHost(tmp_path)
    first = run(tmp_path, host)[1]
    second = run(tmp_path, host)[1]
    assert (first["cost"]["cacheHits"], second["cost"]["cacheHits"]) == (0, 4)  # the Hat render is random
    assert len(host.exports) == 2
    assert first["runId"] != second["runId"]
    assert first["fingerprint"] == second["fingerprint"]
    assert "truncated" not in second  # nothing was cut


def test_findings_page_with_truncated_naming_the_next_offset(tmp_path):
    host = TreeHost(tmp_path)
    ref = reference_file(tmp_path)
    everything = run(tmp_path, host, reference=ref, limit=10)[1]["findings"]
    first = run(tmp_path, host, reference=ref, limit=1)[1]
    assert len(first["findings"]) == 1
    assert first["findings"][0]["id"] == everything[0]["id"]
    assert first["truncated"] == {"shown": 1, "total": len(everything), "nextOffset": 1}
    last = run(tmp_path, host, reference=ref, offset=len(everything) - 1)[1]
    assert last["truncated"] == {"shown": 1, "total": len(everything)}  # earlier ones skipped, none follow
    assert last["findings"][0]["id"] == everything[-1]["id"]
    nodes = run(tmp_path, host, nodeLimit=2, nodeOffset=1)[1]["tree"]
    assert [n["id"] for n in nodes["nodes"]] == ["group:Drums", "track:Kick"]
    assert nodes["total"] == 5
    assert nodes["truncated"] == {"shown": 2, "total": 5, "nextOffset": 3}


def test_the_next_page_is_read_from_the_stored_run_and_nothing_is_rendered_or_re_ranked(tmp_path):
    host = TreeHost(tmp_path)
    ref = reference_file(tmp_path)
    page1 = run(tmp_path, host, reference=ref, limit=1)[1]
    exports, calls = len(host.exports), len(host.calls)
    again = TreeHost(tmp_path)
    params, _ = validate_call(
        "project.analyzeTree", {"run": page1["runId"], "offset": 1, "limit": 1, "cacheDir": str(tmp_path / "cache")}
    )
    page2 = asyncio.run(execute.analyze_tree(again, params, 5000))
    assert again.calls == []
    assert (len(host.exports), len(host.calls)) == (exports, calls)
    assert page2["stored"] is True
    assert page2["runId"] == page1["runId"]
    saved = {n["id"]: n for n in json.loads(Path(page1["tree"]["path"]).read_text(encoding="utf-8"))["nodes"]}
    assert all(n["values"] == saved[n["id"]]["values"] for n in page2["tree"]["nodes"])
    full = run(tmp_path, host, reference=ref, limit=10)[1]["findings"]  # a new run: random Hat, but ranking stays
    assert page1["truncated"]["nextOffset"] == 1
    assert page2["truncated"]["total"] == page1["truncated"]["total"]
    stored = json.loads((Path(page1["tree"]["path"]).parent / "result.json").read_text(encoding="utf-8"))["ranked"]
    assert [f["id"] for f in page1["findings"] + page2["findings"]] == [f["id"] for f in stored[:2]]
    assert len(full) == len(stored)
    nodes = asyncio.run(
        execute.analyze_tree(
            again,
            validate_call(
                "project.analyzeTree", {"run": page1["runId"], "nodeLimit": 2, "cacheDir": str(tmp_path / "cache")}
            )[0],
            5000,
        )
    )["tree"]
    assert [n["id"] for n in nodes["nodes"]] == ["mix", "group:Drums"]


def test_a_stored_run_that_is_gone_is_refused_and_a_run_takes_only_paging_arguments(tmp_path):
    params, _ = validate_call(
        "project.analyzeTree", {"run": "20261204T000000000000Z-deadbeef", "cacheDir": str(tmp_path / "none")}
    )
    with pytest.raises(BridgeError, match="No stored run"):
        asyncio.run(execute.analyze_tree(TreeHost(tmp_path), params, 5000))
    for extra in ({"calibrate": True}, {"start": 0}, {"modes": ["loudness"]}):
        with pytest.raises(ValueError, match="start a new analysis"):
            validate_call("project.analyzeTree", {"run": "20261204T000000000000Z-deadbeef", **extra})
    with pytest.raises(ValueError, match="validation error"):
        validate_call("project.analyzeTree", {"run": "../../etc"})


def test_inline_targets_judge_the_mix_and_without_ranges_nodes_are_only_measured(tmp_path):
    _, result = run(tmp_path, targets={"loudness.integratedLufs": {"min": -9, "max": -8}})
    assert [f["node"] for f in result["findings"]] == ["mix"]
    assert result["findings"][0]["range"]["source"] == "request"
    _, plain = run(tmp_path)
    assert plain["findings"] == []
    assert plain["summary"]["compared"] == 0
    assert plain["summary"]["fields"] == {"in": 0, "low": 0, "high": 0, "unknown": 0}


def test_overrides_and_a_track_list_decide_roles_categories_and_which_stems_render(tmp_path):
    host, result = run(
        tmp_path,
        tracks=[HAT, BASS],
        overrides=[{"track": HAT, "category": "toms"}, {"track": BASS, "role": "lead"}],
    )
    assert [s if s == "master" else s["name"] for s in host.exports[0]["sources"]] == ["master", "Drums", "Hat", "Bass"]
    nodes = by_id(result)
    assert nodes["track:Hat"]["level"] == "cat:toms"
    assert nodes["track:Hat"]["category"]["confidence"] == "medium"  # the name says hats
    assert nodes["track:Bass"]["level"] == "track:lead"
    assert nodes["track:Bass"]["role"]["source"] == "override"


def test_calibrate_discards_a_warm_up_and_reports_each_nodes_noise_from_three_renders(tmp_path):
    host, result = run(tmp_path, calibrate=True)
    assert len(host.exports) == 4
    assert result["cost"]["jobs"] == 4
    run_folder = Path(result["tree"]["path"]).parent
    assert sorted(p.name for p in run_folder.iterdir() if p.is_dir()) == ["render"]
    noisy, steady = result["noise"]["track:Hat"], result["noise"]["track:Kick"]
    assert steady == {"exact": True, "nullDb": None, "residualDb": None}
    assert noisy["exact"] is False
    assert -60 < noisy["nullDb"] < 0
    assert by_id(result)["track:Hat"]["noise"] == noisy
    assert Path(host.exports[0]["directory"]).name == "warmup"
    assert not Path(host.exports[0]["directory"]).exists()


def test_the_third_render_counts_in_the_threshold_and_the_nodes_noise(tmp_path):
    def hat(noise_of_third):
        host = TreeHost(tmp_path / str(noise_of_third))
        host.folder.mkdir()
        host.hat_noise = {2: 0.001, 3: 0.001, 4: noise_of_third}  # exports: warm-up, render, repeat1, repeat2
        result = run(host.folder, host, calibrate=True)[1]
        rows = {n["id"]: n for n in json.loads(Path(result["tree"]["path"]).read_text(encoding="utf-8"))["nodes"]}
        return result["noise"]["track:Hat"], rows["track:Hat"]["thresholds"]["loudness.integratedLufs"]

    (calm_noise, calm), (loud_noise, loud) = hat(0.001), hat(0.05)
    assert loud > 5 * calm  # a render taken but not measured would leave the threshold at the first pair's
    assert loud_noise["nullDb"] > calm_noise["nullDb"] + 10


def test_calibrate_gives_each_measured_field_its_noise_threshold_in_the_tree_file(tmp_path):
    _, result = run(tmp_path, calibrate=True)
    rows = {n["id"]: n for n in json.loads(Path(result["tree"]["path"]).read_text(encoding="utf-8"))["nodes"]}
    field = "loudness.integratedLufs"
    steady, noisy = rows["track:Kick"]["thresholds"], rows["track:Hat"]["thresholds"]
    assert set(steady) == set(rows["track:Kick"]["values"]) & set(noisy)
    assert steady[field] == 0.01  # an exact repeat leaves the metric's resolution
    assert noisy[field] > steady[field]  # a random render repeats less
    assert "thresholds" not in by_id(result)["track:Hat"]  # the paged rows leave the per-field data out


def since(tmp_path, host, before, **args):
    """A run compared with `before`, the host's levels changed as given in args["levels"]."""
    host.levels.update(args.pop("levels", {}))
    return run(tmp_path, host, since=before["runId"], **args)[1]


def test_a_since_run_judges_each_nodes_fields_by_the_noise_of_the_calibrated_run_it_compares_with(tmp_path):
    host = TreeHost(tmp_path)
    first = run(tmp_path, host, calibrate=True)[1]
    second = since(tmp_path, host, first, levels={KICK["id"]: -23.0})
    assert second["cost"]["jobs"] == 1  # the earlier side is not rendered again
    compared = second["compare"]
    assert compared["since"] == first["runId"]
    assert compared["noise"] == "since"
    assert compared["viewHash"]["equal"] is True
    assert compared["nodes"] == {"compared": 5, "onlyBefore": [], "onlyAfter": []}
    assert second["summary"]["compared"] == 5  # no ranges here: every node was compared with the earlier run
    assert second["summary"]["fields"] == {"in": 0, "low": 0, "high": 0, "unknown": 0}
    kick = [c for c in compared["changes"] if c["node"] == "track:Kick" and c["field"] == "loudness.integratedLufs"]
    assert [(c["verdict"], c["units"], round(c["change"])) for c in kick] == [("moved", "LUFS", -3)]
    assert kick[0]["overNoise"] > 100  # an exact repeat: only the resolution is noise
    assert all(c["node"] != "track:Bass" for c in compared["changes"])  # untouched and exact: unchanged
    rows = by_id(second)
    assert rows["track:Bass"]["compare"]["changed"] == 0
    assert rows["track:Kick"]["compare"]["changed"] >= 1
    summary = compared["summary"]
    assert set(summary) == {"closed", "improved", "worsened", "moved", "unchanged", "within_noise", "unknown_noise"}
    assert summary["moved"] >= 1
    assert summary["unchanged"] > 0
    assert summary["unknown_noise"] == 0


def test_a_random_node_is_judged_against_its_own_noise_and_a_fresh_calibration_replaces_the_earlier_noise(tmp_path):
    host = TreeHost(tmp_path)
    first = run(tmp_path, host, calibrate=True)[1]
    again = since(tmp_path, host, first, calibrate=True)
    assert again["compare"]["noise"] == "calibrate"
    assert again["cost"]["jobs"] == 4
    hat = [c for c in again["compare"]["changes"] if c["node"] == "track:Hat"]
    assert all(abs(c["change"]) > c["noise"] for c in hat)  # whatever is listed moved past the Hat's own threshold
    quiet = by_id(again)["track:Hat"]["compare"]["quiet"]
    assert quiet["within_noise"] > 0  # the random render moved fields that its A/A floor covers


def test_without_any_noise_a_moved_field_is_unknown_noise_and_nothing_is_called_a_change(tmp_path):
    host = TreeHost(tmp_path)
    first = run(tmp_path, host)[1]
    second = since(tmp_path, host, first, levels={KICK["id"]: -23.0})
    compared = second["compare"]
    assert compared["noise"] == "none"
    assert compared["changes"] == []
    assert compared["summary"]["unknown_noise"] > 0


def test_a_change_toward_the_range_is_improved_or_closed_and_away_from_it_worsened(tmp_path):
    host = TreeHost(tmp_path)
    ref = reference_file(tmp_path)  # cat:kick -40..-30 LUFS; the Kick is at -20
    first = run(tmp_path, host, calibrate=True, reference=ref)[1]
    near = since(tmp_path, host, first, reference=ref, levels={KICK["id"]: -26.0})
    kick = next(f for f in near["findings"] if f["node"] == "track:Kick")
    assert kick["delta"]["verdict"] == "improved"
    closed = since(tmp_path, host, first, reference=ref, levels={KICK["id"]: -34.0})
    assert closed["findings"] == [] or all(f["node"] != "track:Kick" for f in closed["findings"])
    verdicts = {c["field"]: c["verdict"] for c in closed["compare"]["changes"] if c["node"] == "track:Kick"}
    assert verdicts["loudness.integratedLufs"] == "closed"
    worse = since(tmp_path, host, first, reference=ref, levels={KICK["id"]: -12.0})
    assert next(f for f in worse["findings"] if f["node"] == "track:Kick")["delta"]["verdict"] == "worsened"
    assert worse["compare"]["summary"]["worsened"] >= 1


def test_a_since_run_takes_the_span_modes_and_tap_of_the_run_it_compares_with_and_refuses_another(tmp_path):
    host = TreeHost(tmp_path)
    first = run(tmp_path, host, calibrate=True, modes=["loudness"], tap="pre_fader")[1]
    params, _ = validate_call("project.analyzeTree", {"since": first["runId"], "cacheDir": str(tmp_path / "cache")})
    second = asyncio.run(execute.analyze_tree(host, params, 5000))
    assert second["span"] == first["span"]
    assert host.exports[-1]["tap"] == "pre_fader"
    assert host.exports[-1]["end"] == 12.0
    saved = json.loads(Path(second["tree"]["path"]).read_text(encoding="utf-8"))
    assert (saved["modes"], saved["tap"], saved["since"]) == (["loudness"], "pre_fader", first["runId"])
    for other in ({"modes": ["loudness", "spectrum"]}, {"end": 16}, {"start": 4}, {"tap": "post_fader"}):
        with pytest.raises(BridgeError, match="not comparable"):
            run(tmp_path, host, since=first["runId"], **other)
    with pytest.raises(BridgeError, match="No stored run"):
        run(tmp_path, host, since="20261204T000000000000Z-deadbeef")
    assert len(host.exports) == 5  # the refusals rendered nothing


def test_nodes_only_one_run_has_are_listed_and_the_changes_page_from_the_stored_run(tmp_path):
    host = TreeHost(tmp_path)
    first = run(tmp_path, host, calibrate=True)[1]
    second = since(tmp_path, host, first, tracks=[HAT], limit=1)
    assert second["compare"]["nodes"] == {"compared": 3, "onlyBefore": ["track:Kick", "track:Bass"], "onlyAfter": []}
    full = since(tmp_path, host, first, levels={KICK["id"]: -23.0, BASS["id"]: -21.0}, limit=1)
    assert len(full["compare"]["changes"]) == 1
    assert full["compare"]["truncated"]["nextOffset"] == 1
    total = full["compare"]["truncated"]["total"]
    stored = TreeHost(tmp_path)
    params, _ = validate_call(
        "project.analyzeTree",
        {"run": full["runId"], "offset": total - 1, "limit": 5, "cacheDir": str(tmp_path / "cache")},
    )
    page = asyncio.run(execute.analyze_tree(stored, params, 5000))
    assert stored.calls == []
    assert len(page["compare"]["changes"]) == 1
    assert page["compare"]["truncated"] == {"shown": 1, "total": total}
    with pytest.raises(ValueError, match="start a new analysis"):
        validate_call("project.analyzeTree", {"run": full["runId"], "since": first["runId"]})


def test_a_render_that_ends_unknown_is_an_unknown_result_and_is_never_retried(tmp_path):
    answer = {
        "outcome": "unknown",
        "reason": "deadline",
        "job": TreeHost.JOB,
        "message": "still running",
        "next": f"Follow job {TreeHost.JOB} with jobs.get.",
    }
    host = TreeHost(tmp_path, answer)
    with pytest.raises(HostChanged) as stopped:
        run(tmp_path, host)
    assert stopped.value.result["job"] == TreeHost.JOB
    assert stopped.value.result["outcome"] == "unknown"
    assert host.calls.count("export.audio") == 1


def test_the_audio_extra_missing_is_refused_before_anything_is_read(tmp_path, monkeypatch):
    def missing():
        raise bridge_error("unsupported_platform", "needs numpy")

    monkeypatch.setattr(execute.offline, "load_analysis", missing)
    host = TreeHost(tmp_path)
    with pytest.raises(BridgeError):
        run(tmp_path, host)
    assert host.calls == []


def test_a_bad_reference_is_invalid_params_and_a_project_without_tempo_is_refused(tmp_path, monkeypatch):
    host = TreeHost(tmp_path)
    missing = tmp_path / "none.json"
    with pytest.raises(BridgeError, match="reference"):
        run(tmp_path, host, reference=str(missing))
    monkeypatch.setattr(TreeHost, "arranger_list", lambda self, params: {**ARRANGER, "tempo": None})
    with pytest.raises(BridgeError, match="tempo"):
        run(tmp_path, host)
    assert host.exports == []


def test_the_handler_is_reachable_through_invoke_with_its_arguments_checked(tmp_path):
    host = TreeHost(tmp_path)
    envelope = asyncio.run(invoke("project.analyzeTree", {"cacheDir": str(tmp_path / "c"), "end": 8, "limit": 3}, host))
    assert isinstance(envelope, Result)
    assert envelope.result["outcome"] == "applied"
    refused = asyncio.run(invoke("project.analyzeTree", {"calibrate": "yes"}, host))
    assert refused.failed


# Arguments


def test_the_role_and_category_words_of_the_protocol_are_the_data_files_words():
    assert set(TREE_ROLES) == set(classify.taxonomy.data("role_tokens.json"))
    assert set(DRUM_CATEGORIES) == set(classify.taxonomy.data("drum_taxonomy.json")["tokens"])


@pytest.mark.parametrize(
    "args",
    [
        {"start": 8, "end": 4},
        {"overrides": [{"track": KICK}]},
        {"targets": {"dynamics.crestDb": {"min": 1, "max": 2}}},
        {"targets": {"loudness.integratedLufs": {"min": 2, "max": 1}}},
        {"reference": "ref.csv"},
        {"modes": ["hits"]},
        {"prerollBeats": -1},
        {"prerollBeats": 257},
        {"run": "20261204T000000000000Z-deadbeef", "prerollBeats": 4},
    ],
)
def test_bad_tree_arguments_are_refused(args):
    with pytest.raises(ValueError, match="validation error"):
        validate_call("project.analyzeTree", args)


class PrerollHost(TreeHost):
    def __init__(self, folder: Path):
        super().__init__(folder)
        self.clips = [clip(KICK, 0, 16), clip(BASS, 0, 16), clip(MUTED, 0, 16)]

    def arranger_list(self, params):
        return {**ARRANGER_FRAME, "clips": self.clips}

    def notes_get(self, params):
        track_id = params["target"]["track"]["id"]
        if track_id == BASS["id"]:
            return {"notes": [{"beat": 4, "pitch": 36, "velocity": 90, "duration": 8}], "complete": True}
        if track_id == MUTED["id"]:
            return {"notes": [{"beat": 0, "pitch": 60, "velocity": 90, "duration": 16}], "complete": True}
        return {"notes": [{"beat": 8, "pitch": 36, "velocity": 90, "duration": 2}], "complete": True}

    def export_audio(self, params):
        self.exports.append(params)
        render_start, render_end = params["start"], params["end"]
        preroll_seconds = max(0.0, (8.0 - render_start) * 0.5)
        body_seconds = max(0.0, (render_end - max(render_start, 8.0)) * 0.5)
        signals = []
        for source in params["sources"]:
            key = "master" if source == "master" else source["id"]
            parts = []
            if preroll_seconds > 0:
                parts.append(tone(preroll_seconds, -6.0))
            parts.append(tone(body_seconds, self.levels[key]))
            signals.append(np.concatenate(parts) if len(parts) > 1 else parts[0])
        return self.rendered(params, signals)


def test_preroll_renders_earlier_measures_only_the_span_and_suppresses_crossing_warning(tmp_path):
    host = PrerollHost(tmp_path)
    _, result = run(tmp_path, host, start=8, end=16, tailBeats=4, prerollBeats=4)
    (export,) = host.exports
    assert (export["start"], export["end"]) == (4.0, 20.0)
    assert result["span"] == {"start": 8.0, "end": 16.0, "tailBeats": 4.0, "prerollBeats": 4.0}
    assert "warnings" not in result
    assert by_id(result)["track:Bass"]["values"]["loudness.integratedLufs"] == pytest.approx(-18.0, abs=0.2)
    assert by_id(result)["track:Kick"]["values"]["loudness.integratedLufs"] == pytest.approx(-20.0, abs=0.2)

    _, clamped = run(tmp_path, host, start=2, end=16, tailBeats=4, prerollBeats=8)
    assert host.exports[-1]["start"] == 0.0
    assert clamped["span"]["prerollBeats"] == 8.0

    params, _ = validate_call("project.analyzeTree", {"since": result["runId"], "cacheDir": str(tmp_path / "cache")})
    inherited = asyncio.run(execute.analyze_tree(host, params, 5000))
    assert inherited["span"] == result["span"]
    assert host.exports[-1]["start"] == 4.0
    with pytest.raises(BridgeError, match="not comparable"):
        run(tmp_path, host, since=result["runId"], prerollBeats=2)


def test_zero_preroll_warns_about_planned_tracks_crossing_span_start(tmp_path):
    host = PrerollHost(tmp_path)
    _, result = run(tmp_path, host, start=8, end=16, tailBeats=4)
    assert host.exports[0]["start"] == 8.0
    assert "prerollBeats" not in result["span"]
    assert len(result["warnings"]) == 1
    warning = result["warnings"][0]
    assert "track:Bass" in warning
    assert "track:Kick" not in warning
    assert "track:Muted Pad" not in warning
    assert "prerollBeats" in warning

    _, clean = run(tmp_path, host, start=8, end=16, tailBeats=4, tracks=[KICK])
    assert "warnings" not in clean


def test_crossing_tracks_detects_audio_regions_and_ignores_touching_boundaries():
    chains = (
        TrackChain(track_ref("a", "Pad"), "Instrument", None, None, ()),
        TrackChain(track_ref("b", "Riser"), "Audio", None, None, ()),
        TrackChain(track_ref("c", "Exact"), "Instrument", None, None, ()),
    )
    tracks = (
        Track("a", "Pad", "instrument", (Note(4, 6, 60, 90),)),
        Track("b", "Riser", "audio", (), (Region(0, 12),)),
        Track("c", "Exact", "instrument", (Note(0, 8, 60, 90), Note(8, 4, 64, 90))),
    )
    mix = tuple({"ref": c.ref, "mute": False} for c in chains)
    song = Song(tracks, (), ConstantMeter(4.0), None, 16.0, chains=chains, track_rows=mix)
    planned = plan.plan(song, classify.classify(classify.members(song)), {}, (8, 16))
    assert plan.crossing_tracks(song, planned, 8.0) == ("track:Pad", "track:Riser")


# Plan, findings, cache and noise


def inventory(*rows):
    """A Song of chains and tracks: rows (id, name, type, parent, mute)."""
    chains = tuple(TrackChain(track_ref(i, n), t, track_ref(p) if p else None, None, ()) for i, n, t, p, _ in rows)
    tracks = tuple(Track(i, n, "instrument", (Note(0, 1, 36, 90),)) for i, n, t, _, _ in rows if t != "Group")
    mix = tuple({"ref": track_ref(i, n), "mute": m} for i, n, _, _, m in rows)
    return Song(tracks, (), ConstantMeter(4.0), None, 8.0, chains=chains, track_rows=mix)


def test_a_repeated_name_is_numbered_a_muted_group_is_skipped_and_its_tracks_move_up():
    song = inventory(
        ("g", "Bus", "Group", None, True),
        ("a", "Lead", "Instrument", "g", False),
        ("b", "Lead", "Instrument", None, False),
        ("c", "Pad", "Instrument", "g", False),
    )
    members = classify.members(song)
    roles = classify.classify(members)
    planned = plan.plan(song, roles, {}, (0, 8), only=frozenset({"a", "b"}))
    assert [(n.id, n.parent) for n in planned.nodes] == [("mix", None), ("track:Lead", "mix"), ("track:Lead#2", "mix")]
    assert planned.skipped == ({"node": "group:Bus", "reason": "muted"},)
    assert plan.level_of("track", roles["a"], None) == "track:lead"
    assert plan.level_of("group", roles["g"], None) is None
    assert plan.level_of("track", roles["a"], Classified("unclassified", "low", None)) == "track:lead"


def test_node_ids_are_unique_even_when_a_track_is_named_like_a_suffixed_one():
    ids = plan.unique([("a", "track:Lead"), ("b", "track:Lead"), ("c", "track:Lead#2"), ("d", "track:Lead#2")])
    assert ids == {"a": "track:Lead", "b": "track:Lead#2", "c": "track:Lead#2#2", "d": "track:Lead#2#3"}
    assert len(set(ids.values())) == 4


def test_tracks_named_lead_lead_and_lead_2_are_three_nodes_with_their_own_refs():
    song = inventory(
        ("a", "Lead", "Instrument", None, False),
        ("b", "Lead", "Instrument", None, False),
        ("c", "Lead#2", "Instrument", None, False),
    )
    planned = plan.plan(song, classify.classify(classify.members(song)), {}, (0, 8))
    assert [n.id for n in planned.nodes] == ["mix", "track:Lead", "track:Lead#2", "track:Lead#2#2"]
    assert [n.ref["id"] for n in planned.nodes[1:] if n.ref] == ["a", "b", "c"]


def routed(in_folder, overrides=None):
    """Sub (inside the unclassified Folder, or ungrouped) routed into the empty Bass group."""
    bass, folder = track_ref("g", "Bass"), track_ref("f", "Folder")
    chains = (
        TrackChain(bass, "Group", None, None, ()),
        TrackChain(folder, "Group", None, None, ()),
        TrackChain(track_ref("s", "Sub"), "Instrument", folder if in_folder else None, {"entry": {"track": bass}}, ()),
    )
    song = Song(
        (Track("s", "Sub", "instrument", (Note(0, 1, 36, 90),)),),
        (),
        ConstantMeter(4.0),
        None,
        8.0,
        chains=chains,
        track_rows=tuple({"ref": c.ref, "mute": False} for c in chains),
    )
    roles = classify.classify(classify.members(song), overrides)
    return roles, plan.plan(song, roles, {}, (0, 8))


@pytest.mark.parametrize(
    ("in_folder", "overrides"),
    [(False, None), (False, {"s": "bass"}), (True, None), (True, {"s": "bass"})],
    ids=["ungrouped", "override", "folder", "folder and override"],
)
def test_a_track_routed_into_a_bus_belongs_to_it_whatever_its_role_evidence_or_folder(in_folder, overrides):
    roles, planned = routed(in_folder, overrides)
    assert roles["s"].source == ("override" if overrides else "routing")
    assert [(n.id, n.parent) for n in planned.nodes] == [
        ("mix", None),
        ("group:Bass", "mix"),
        ("track:Sub", "group:Bass"),
    ]
    assert planned.skipped == ({"node": "group:Folder", "reason": "plays nothing in the span"},)


def test_a_group_plays_when_a_track_inside_it_does_and_not_otherwise():
    song = inventory(("g", "Drums", "Group", None, False), ("a", "Kick", "Instrument", "g", False))
    roles = classify.classify(classify.members(song))
    assert [n.id for n in plan.plan(song, roles, {}, (0, 8)).nodes] == ["mix", "group:Drums", "track:Kick"]
    nothing = plan.plan(song, roles, {}, (100, 104))
    assert [n.id for n in nothing.nodes] == ["mix"]
    assert len(nothing.skipped) == 2


def test_cache_runs_metrics_and_the_cap(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg"))
    assert cache.root() == tmp_path / "xdg" / "bitwig-agent" / "analyze-tree"
    assert cache.root("/custom") == Path("/custom")
    project = cache.project_dir(tmp_path, "My Song: v2/draft")
    assert project.name == "My_Song_v2_draft"
    assert cache.project_dir(tmp_path, "...").name == "project"
    project.mkdir()
    old, _ = cache.new_run(project, "abcdef123456")
    (project / old / "x.bin").write_bytes(b"x" * 100)
    (project / old / execute.RESULT).write_text("{}", encoding="utf-8")
    foreign = project / "not-a-run"
    foreign.mkdir()
    (foreign / "mine.bin").write_bytes(b"z" * 500)
    newer = project / "z-newer"
    newer.mkdir()
    (newer / "y.bin").write_bytes(b"y" * 100)
    measured = {"loudness": {"integratedLufs": -9.0, "units": {"integratedLufs": "LUFS"}}}
    key = cache.metric_key(cache.sha256(newer / "y.bin"), ["loudness"], {"bpm": 120})
    assert cache.load_metric(project, key) is None
    cache.store_metric(project, key, measured)
    assert cache.load_metric(project, key) == measured
    assert cache.prune(project, newer, execute.finished_run, cap=10**9) == []
    assert cache.prune(project, newer, execute.finished_run, cap=150) == [old]
    assert not (project / old).exists()
    assert (foreign / "mine.bin").exists()
    assert newer.exists()
    assert (project / cache.METRICS).exists()


def test_a_measurement_is_cached_under_the_analyzer_that_made_it(tmp_path, monkeypatch):
    assert len(cache.analyzer_version()) == 64  # the package version, schema and analysis code, hashed
    key = cache.metric_key("sha", ["loudness"], {"bpm": 120})
    assert key == cache.metric_key("sha", ["loudness"], {"bpm": 120})
    monkeypatch.setattr(cache, "analyzer_version", lambda: "another analyzer")
    assert cache.metric_key("sha", ["loudness"], {"bpm": 120}) != key


def test_two_renders_of_a_source_differ_by_their_null_residual(tmp_path):
    a, b, silent = tmp_path / "a.wav", tmp_path / "b.wav", tmp_path / "s.wav"
    x = tone(1.0, -10)
    for path, signal in ((a, x), (b, x + 0.01 * np.sin(np.arange(len(x)))), (silent, 0 * x)):
        sf.write(path, np.stack([signal, signal], axis=1), RATE, subtype="FLOAT")
    assert noise.null_residual(str(a), str(a)) == {"exact": True, "nullDb": None, "residualDb": None}
    close = noise.null_residual(str(a), str(b))
    assert close["exact"] is False
    assert -35 < close["nullDb"] < -25
    assert close["residualDb"] < -40
    assert noise.null_residual(str(silent), str(b))["nullDb"] is None
    far = tmp_path / "far.wav"
    sf.write(far, np.stack([x + 0.05 * np.sin(np.arange(len(x)))] * 2, axis=1), RATE, subtype="FLOAT")
    worst = noise.worst_null_residual([str(a), str(a), str(far), str(b)])
    assert worst == noise.null_residual(str(a), str(far))  # the worst pair reports; a-a is not
    assert noise.worst_null_residual([str(a), str(a), str(a)])["exact"] is True


def test_null_residual_guards_shape_empty_tiny_diffs_and_single_path(tmp_path):
    x = tone(0.1, -10)
    stereo = tmp_path / "stereo.wav"
    mono = tmp_path / "mono.wav"
    quad = tmp_path / "quad.wav"
    short = tmp_path / "short.wav"
    empty = tmp_path / "empty.wav"
    dbl_a = tmp_path / "dbl_a.wav"
    dbl_b = tmp_path / "dbl_b.wav"
    sf.write(stereo, np.stack([x, x], axis=1), RATE, subtype="FLOAT")
    sf.write(mono, x[:, None], RATE, subtype="FLOAT")
    sf.write(quad, np.stack([x, x, x, x], axis=1), RATE, subtype="FLOAT")
    sf.write(short, np.stack([x[:100], x[:100]], axis=1), RATE, subtype="FLOAT")
    sf.write(empty, np.zeros((0, 2)), RATE, subtype="FLOAT")
    zeros = np.zeros((128, 2), dtype=np.float64)
    tiny = zeros.copy()
    tiny[0, 0] = 1e-200
    sf.write(dbl_a, zeros, RATE, subtype="DOUBLE")
    sf.write(dbl_b, tiny, RATE, subtype="DOUBLE")

    with pytest.raises(ValueError, match="channel count mismatch"):
        noise.null_residual(str(mono), str(stereo))
    with pytest.raises(ValueError, match="channel count mismatch"):
        noise.null_residual(str(stereo), str(quad))
    with pytest.raises(ValueError, match="empty audio"):
        noise.null_residual(str(empty), str(stereo))
    with pytest.raises(ValueError, match="empty audio"):
        noise.null_residual(str(empty), str(empty))
    with pytest.raises(ValueError, match="frame count mismatch"):
        noise.null_residual(str(stereo), str(short))
    with pytest.raises(ValueError, match="at least two"):
        noise.worst_null_residual([])
    with pytest.raises(ValueError, match="at least two"):
        noise.worst_null_residual([str(stereo)])

    subnormal = noise.null_residual(str(dbl_a), str(dbl_b))
    assert subnormal["exact"] is False
    assert subnormal["nullDb"] is None
    assert subnormal["residualDb"] < -4000.0
    subnormal_rev = noise.null_residual(str(dbl_b), str(dbl_a))
    assert subnormal_rev["exact"] is False
    assert subnormal_rev["nullDb"] == 0.0
    assert subnormal_rev["residualDb"] < -4000.0


def test_changed_fields_computes_over_noise_from_unrounded_delta():
    done = {
        "deltas": [{"field": "f", "before": 0.0, "after": 4e-7, "noise": 1e-7, "verdict": "moved"}],
        "findings": [],
    }
    (row,) = findings.changed_fields("mix", done, {"f": "ratio"}, exact=False)
    assert row["change"] == 0.0
    assert row["overNoise"] == 4.0


def test_a_zero_noise_ranks_first_on_an_exact_node_and_last_on_one_whose_pair_merely_agreed():
    row = lambda node, over, exact: {"id": f"{node}.f", "overNoise": over, "noiseExact": exact}  # noqa: E731
    ranked = findings.rank_changes(
        [row("b-pair", None, False), row("c-small", 2.0, False), row("a-exact", None, True), row("d-big", 90.0, False)]
    )
    assert [r["id"].split(".")[0] for r in ranked] == ["a-exact", "d-big", "c-small", "b-pair"]


class TwinKeys(TreeHost):
    """Two tracks named Keys; `order` is their track-window order."""

    X1, X2 = track_ref(uuid(11), "Keys"), track_ref(uuid(12), "Keys")

    def __init__(self, folder, order):
        super().__init__(folder)
        self.order = order
        self.levels = {"master": -10.0, self.X1["id"]: -20.0, self.X2["id"]: -30.0}

    def tracks_list(self, params):
        row = {"mute": False, "parent": None, "type": "Instrument"}
        return {"window": {"complete": True}, "tracks": [{**row, "ref": r, "name": "Keys"} for r in self.order]}

    def arranger_list(self, params):
        return {**ARRANGER, "clips": [clip(r, 0) for r in self.order]}


def test_nodes_are_matched_across_runs_by_track_identity_not_by_their_numbered_display_id(tmp_path):
    first = run(tmp_path, TwinKeys(tmp_path, [TwinKeys.X1, TwinKeys.X2]), calibrate=True)[1]
    host = TwinKeys(tmp_path, [TwinKeys.X2, TwinKeys.X1])  # the quieter track now comes first, and is raised
    host.levels[TwinKeys.X2["id"]] = -20.0
    second = run(tmp_path, host, since=first["runId"])[1]
    assert second["compare"]["nodes"] == {"compared": 3, "onlyBefore": [], "onlyAfter": []}
    moved = {c["node"]: c["change"] for c in second["compare"]["changes"] if c["field"] == "loudness.integratedLufs"}
    assert moved == {"track:Keys": pytest.approx(10.0, abs=0.1)}  # X2 is "track:Keys" now: its own baseline was -30
    assert by_id(second)["track:Keys#2"]["compare"]["changed"] == 0  # X1 is unchanged against its own


def test_a_baseline_without_identities_matches_nothing(tmp_path):
    host = TreeHost(tmp_path)
    first = run(tmp_path, host, calibrate=True)[1]
    tree = Path(first["tree"]["path"])
    saved = json.loads(tree.read_text(encoding="utf-8"))
    for row in saved["nodes"]:
        del row["identity"]
    tree.write_text(json.dumps(saved), encoding="utf-8")
    nodes = run(tmp_path, host, since=first["runId"])[1]["compare"]["nodes"]
    assert nodes["compared"] == 0
    assert len(nodes["onlyBefore"]) == len(nodes["onlyAfter"]) == 5


def test_since_refuses_another_tail_and_checks_targets_against_the_inherited_modes(tmp_path):
    host = TreeHost(tmp_path)
    first = run(tmp_path, host, calibrate=True, modes=["loudness", "stereo"])[1]
    with pytest.raises(BridgeError, match="not comparable"):
        run(tmp_path, host, since=first["runId"], tailBeats=8)
    inherited = run(tmp_path, host, since=first["runId"], targets={"stereo.correlation": {"min": 0, "max": 1}})[1]
    assert inherited["findings"] == [] or all(f["node"] == "mix" for f in inherited["findings"])
    with pytest.raises(BridgeError, match="not fields of the measured modes"):
        run(tmp_path, host, since=first["runId"], targets={"spectrum.tiltDbPerOctave": {"min": 0, "max": 1}})
    with pytest.raises(ValueError, match="not fields of the measured modes"):
        validate_call(
            "project.analyzeTree",
            {"since": first["runId"], "modes": ["loudness"], "targets": {"stereo.correlation": {"min": 0, "max": 1}}},
        )


REVERB = track_ref(uuid(20), "Reverb")
MUTED_FX = track_ref(uuid(21), "Muted Delay")


class ReturnSectionHost(TreeHost):
    def __init__(self, folder: Path, markers=None):
        super().__init__(folder)
        self.levels[REVERB["id"]] = -22.0
        self.markers = markers or []

    def tracks_list(self, params):
        base = super().tracks_list(params)
        base["tracks"] = [
            *base["tracks"],
            {"ref": REVERB, "name": "Reverb", "type": "Effect", "parent": None, "mute": False},
            {"ref": MUTED_FX, "name": "Muted Delay", "type": "Effect", "parent": None, "mute": True},
        ]
        return base

    def arranger_list(self, params):
        return {**ARRANGER, "markers": self.markers}

    def export_audio(self, params):
        self.exports.append(params)
        total_seconds = (params["end"] - params["start"]) * 0.5
        half = min(2.0, total_seconds / 2)
        tail = max(0.0, total_seconds - 2 * half)
        signals = []
        for source in params["sources"]:
            key = "master" if source == "master" else source["id"]
            base_db = self.levels[key]
            first = tone(half, base_db - 4.0)
            second = tone(half, base_db + 2.0)
            parts = [first, second] + ([tone(tail, base_db - 10.0)] if tail > 0 else [])
            signals.append(np.concatenate(parts, axis=0))
        return self.rendered(params, signals)


def test_include_returns_adds_unmuted_effect_tracks_and_changes_fingerprint(tmp_path):
    host_default = ReturnSectionHost(tmp_path)
    _, without_ret = run(tmp_path, host_default, modes=["loudness"])
    assert "return:Reverb" not in by_id(without_ret)

    host_ret = ReturnSectionHost(tmp_path)
    _, with_ret = run(tmp_path, host_ret, modes=["loudness"], includeReturns=True)
    nodes = by_id(with_ret)
    assert "return:Reverb" in nodes
    assert nodes["return:Reverb"]["kind"] == "return"
    assert nodes["return:Reverb"]["parent"] == "mix"
    assert nodes["return:Reverb"]["role"] == {"role": "fx", "confidence": "high", "source": "type", "group": None}
    assert nodes["return:Reverb"]["level"] == "track:fx"
    assert {"node": "return:Muted Delay", "reason": "muted"} in with_ret["skipped"]
    assert without_ret["fingerprint"] != with_ret["fingerprint"]

    with pytest.raises(BridgeError, match="not comparable"):
        run(tmp_path, host_ret, since=with_ret["runId"], includeReturns=False)


def test_sections_measures_multiple_spans_from_a_single_host_render_and_reports_contrast(tmp_path):
    host = ReturnSectionHost(tmp_path)
    sections = [{"name": "verse", "start": 0, "end": 4}, {"name": "chorus", "start": 4, "end": 8}]
    _, res = run(tmp_path, host, modes=["loudness"], sections=sections)
    assert len(host.exports) == 1
    assert res["cost"]["jobs"] == 1
    assert res["sections"] == sections
    nodes = by_id(res)
    mix_secs = nodes["mix"]["sections"]
    assert set(mix_secs) == {"verse", "chorus"}
    verse_lufs = mix_secs["verse"]["values"]["loudness.integratedLufs"]
    chorus_lufs = mix_secs["chorus"]["values"]["loudness.integratedLufs"]
    assert 5.5 < chorus_lufs - verse_lufs < 6.5

    (contrast,) = res["sectionContrast"]
    assert (contrast["from"], contrast["to"]) == ("verse", "chorus")
    assert 5.5 < contrast["mix"]["loudness.integratedLufs"] < 6.5
    assert "track:Kick" in contrast["nodes"]

    stored = asyncio.run(
        execute.analyze_tree(
            host,
            validate_call(
                "project.analyzeTree",
                {"run": res["runId"], "cacheDir": str(tmp_path / "cache")},
            )[0],
            5000,
        )
    )
    assert stored["stored"] is True
    assert stored["sections"] == sections
    assert stored["sectionContrast"] == res["sectionContrast"]
    assert len(host.exports) == 1

    _, plain = run(tmp_path, ReturnSectionHost(tmp_path), modes=["loudness"])
    assert plain["fingerprint"] != res["fingerprint"]


def test_sections_markers_uses_project_cue_markers_with_single_render_and_validates_bounds(tmp_path):
    markers = [
        {"ref": {"kind": "marker", "index": 0, "name": "Intro", "beat": 0}, "name": "Intro", "beat": 0},
        {"ref": {"kind": "marker", "index": 1, "name": "Drop", "beat": 4}, "name": "Drop", "beat": 4},
        {"ref": {"kind": "marker", "index": 2, "name": "Drop", "beat": 6}, "name": "Drop", "beat": 6},
    ]
    host = ReturnSectionHost(tmp_path, markers=markers)
    _, res = run(tmp_path, host, modes=["loudness"], sections="markers")
    assert len(host.exports) == 1
    assert [s["name"] for s in res["sections"]] == ["Intro", "Drop", "Drop#2"]
    assert [c["from"] for c in res["sectionContrast"]] == ["Intro", "Drop"]

    params, _ = validate_call(
        "project.analyzeTree",
        {
            "cacheDir": str(tmp_path / "cache"),
            "modes": ["loudness"],
            "sections": [{"name": "past", "start": 4, "end": 120}],
        },
    )
    with pytest.raises(BridgeError, match="lies outside"):
        asyncio.run(execute.analyze_tree(host, params, 5000))

    for bad in (
        {"sections": [{"name": "a", "start": 4, "end": 4}]},
        {"sections": [{"name": "a", "start": 0, "end": 2}, {"name": "a", "start": 2, "end": 4}]},
        {"start": 4, "end": 8, "sections": [{"name": "early", "start": 0, "end": 6}]},
        {"start": 0, "end": 8, "sections": [{"name": "late", "start": 4, "end": 10}]},
    ):
        with pytest.raises(ValidationError):
            validate_call("project.analyzeTree", bad)


def test_sections_markers_normalizes_empty_long_names_and_rejects_over_cap_before_render(tmp_path):
    long_name = "L" * 70
    markers = [
        {"ref": {"kind": "marker", "index": 0, "name": "   ", "beat": 0}, "name": "   ", "beat": 0},
        {"ref": {"kind": "marker", "index": 1, "name": long_name, "beat": 2}, "name": long_name, "beat": 2},
        {"ref": {"kind": "marker", "index": 2, "name": long_name, "beat": 4}, "name": long_name, "beat": 4},
    ]
    host = ReturnSectionHost(tmp_path, markers=markers)
    _, res = run(tmp_path, host, modes=["loudness"], sections="markers")
    names = [s["name"] for s in res["sections"]]
    assert names[0] == "section-1"
    assert all(1 <= len(n) <= 64 for n in names)
    assert len(set(names)) == 3

    too_many = [
        {"ref": {"kind": "marker", "index": i, "name": f"M{i}", "beat": i * 0.05}, "name": f"M{i}", "beat": i * 0.05}
        for i in range(130)
    ]
    crowded = ReturnSectionHost(tmp_path, markers=too_many)
    with pytest.raises(BridgeError, match="at most 128"):
        run(tmp_path, crowded, modes=["loudness"], sections="markers")
    assert crowded.exports == []


def test_analyze_tree_calls_project_read_once_and_matches_standalone_song_view_hash(tmp_path):
    host = TreeHost(tmp_path)
    _, result = run(tmp_path, host)
    assert host.calls.count("project.read") == 1

    standalone_default = asyncio.run(song_view.handle(TreeHost(tmp_path), {}, 5000))
    assert result["viewHash"] == standalone_default["source"]["viewHash"]

    song = asyncio.run(acquire.from_host(TreeHost(tmp_path), 5000, include_muted=True, inputs=frozenset({"devices"})))
    l0_hash = asyncio.run(song_view.view_hash_for(song, TreeHost(tmp_path), 5000, {"level": 0}))
    standalone_l0 = asyncio.run(song_view.handle(TreeHost(tmp_path), {"level": 0}, 5000))
    assert l0_hash == standalone_l0["source"]["viewHash"]


def test_analyze_modes_decodes_each_stem_once_and_matches_individual_analyze(tmp_path, monkeypatch):
    path = tmp_path / "stem.wav"
    sig = tone(4.0, -14.0)
    sf.write(path, np.stack([sig, sig], axis=1), RATE, subtype="FLOAT")

    loads: list[str] = []
    real_load = audio_analysis.load

    def counting_load(p: str):
        loads.append(p)
        return real_load(p)

    monkeypatch.setattr(audio_analysis, "load", counting_load)

    assert execute.analyze_modes(str(path), [], {}) == {}
    assert loads == []

    whole_req: dict[str, Any] = {"bpm": 120.0, "offsetBeats": 0.0, "endBeat": 8.0}
    sec_req: dict[str, Any] = {
        "bpm": 120.0,
        "offsetBeats": 0.0,
        "sections": [{"name": "a", "startBeat": 0.0, "endBeat": 4.0}, {"name": "b", "startBeat": 4.0, "endBeat": 8.0}],
    }
    requests: dict[str, dict[str, Any]] = {
        "loudness": whole_req,
        "spectrum": whole_req,
        "loudness:sections": sec_req,
        "spectrum:sections": sec_req,
    }
    out = execute.analyze_modes(str(path), list(requests), requests)
    assert loads == [str(path)]
    assert out["loudness"] == audio_analysis.analyze({**whole_req, "path": str(path), "mode": "loudness"})
    assert out["spectrum"] == audio_analysis.analyze({**whole_req, "path": str(path), "mode": "spectrum"})
    assert out["loudness:sections"] == audio_analysis.analyze({**sec_req, "path": str(path), "mode": "loudness"})


def test_cache_fingerprint_is_order_independent_and_prune_tracks_running_size(tmp_path):
    first = cache.fingerprint(
        {"a": 1, "b": {"x": 2, "y": 3}},
        frozenset({"z", "a"}),
        Path("/tmp/example"),
    )
    second = cache.fingerprint(
        {"b": {"y": 3, "x": 2}, "a": 1},
        frozenset({"a", "z"}),
        Path("/tmp/example"),
    )
    assert first == second

    project = tmp_path / "proj"
    project.mkdir()
    keep = project / "20261222T000003000000Z-keep"
    keep.mkdir()
    (keep / "k.bin").write_bytes(b"k" * 100)
    assert cache.prune(project, keep, execute.finished_run, cap=50) == []

    for name, nbytes in (
        ("20261222T000001000000Z-old1", 100),
        ("20261222T000002000000Z-old2", 100),
    ):
        folder = project / name
        folder.mkdir()
        (folder / "f.bin").write_bytes(b"x" * nbytes)
        (folder / execute.RESULT).write_text("{}", encoding="utf-8")

    removed = cache.prune(project, keep, execute.finished_run, cap=205)
    assert removed == ["20261222T000001000000Z-old1"]
    assert not (project / "20261222T000001000000Z-old1").exists()
    assert (project / "20261222T000002000000Z-old2").exists()


def test_since_without_noise_surfaces_raw_changes_pages_them_and_skips_series_bins(tmp_path):
    host = TreeHost(tmp_path)
    first = run(tmp_path, host)[1]
    second = since(tmp_path, host, first, levels={KICK["id"]: -23.0, BASS["id"]: -12.0}, limit=2)
    compared = second["compare"]
    assert compared["noise"] == "none"
    assert compared["noiseModel"] is None
    assert compared["changes"] == []
    raw = compared["rawChanges"]
    assert len(raw) == 2
    assert compared["rawChangesTruncated"]["nextOffset"] == 2
    assert all(row["noise"] is None and row["verdict"] == "unknown_noise" for row in raw)
    assert all(not row["field"].startswith("spectrum.ltasDb") for row in raw)
    assert abs(raw[0]["change"]) >= abs(raw[1]["change"])

    full = follow(tmp_path, TreeHost(tmp_path), second["runId"], limit=200)
    all_raw = full["compare"]["rawChanges"]
    assert "rawChangesTruncated" not in full["compare"]
    assert all(not row["field"].startswith("spectrum.ltasDb") for row in all_raw)
    assert all(row["node"] != "mix" for row in all_raw)
    kick_lufs = next(r for r in all_raw if r["node"] == "track:Kick" and r["field"] == "loudness.integratedLufs")
    bass_lufs = next(r for r in all_raw if r["node"] == "track:Bass" and r["field"] == "loudness.integratedLufs")
    assert kick_lufs["change"] == pytest.approx(-3.0, abs=0.1)
    assert bass_lufs["change"] == pytest.approx(6.0, abs=0.1)
    assert all_raw.index(bass_lufs) < all_raw.index(kick_lufs)

    nodes = by_id(second)
    assert nodes["track:Kick"]["compare"]["rawChanges"]["loudness.integratedLufs"] == pytest.approx(-3.0, abs=0.1)
    assert "rawChanges" not in nodes["mix"]["compare"]

    calibrated = run(tmp_path, host, calibrate=True)[1]
    cal_since = since(tmp_path, host, calibrated, levels={KICK["id"]: -26.0})
    assert "rawChanges" not in cal_since["compare"]
    assert "noiseModel" not in cal_since["compare"]


def test_section_contrast_excludes_ltas_bins_and_keeps_core_metrics(tmp_path):
    _, res = run(
        tmp_path,
        ReturnSectionHost(tmp_path),
        modes=["loudness", "spectrum", "stereo", "dynamics"],
        sections=[{"name": "intro", "start": 0, "end": 4}, {"name": "drop", "start": 4, "end": 8}],
    )
    mix_intro = by_id(res)["mix"]["sections"]["intro"]["values"]
    assert any(k.startswith("spectrum.ltasDb[") for k in mix_intro)
    (contrast,) = res["sectionContrast"]
    for node_deltas in (contrast["mix"], *contrast["nodes"].values()):
        assert not any("ltasDb" in k or "thirdOctaveDb" in k for k in node_deltas)
    for expected in (
        "loudness.integratedLufs",
        "loudness.truePeakDbtp",
        "dynamics.crestFactorDb",
        "spectrum.tiltDbPerOctave",
        "stereo.sideFraction",
        "stereo.correlation",
        "stereo.bands[0-120].correlation",
    ):
        assert expected in contrast["mix"]


def test_since_refuses_unfinished_run_with_invalid_params_and_follow_hint(tmp_path):
    host = TreeHost(tmp_path)
    cache_dir = tmp_path / "cache"
    run_id = "20261204T000000000000Z-cafebabe"
    unfinished = cache_dir / "project" / run_id
    unfinished.mkdir(parents=True)
    with pytest.raises(BridgeError) as exc:
        run(tmp_path, host, since=run_id)
    assert exc.value.code == "invalid_params"
    assert exc.value.reason == "invalid_params"
    assert exc.value.next == f"project.analyzeTree run={run_id} cacheDir={cache_dir}"
    assert host.exports == []


def test_project_dir_sanitizes_windows_reserved_names_macos_nfd_and_long_cjk(tmp_path):
    import unicodedata  # noqa: PLC0415

    for reserved in ("Aux", "CON", "NUL", "COM1", "lpt9", "aux.v1", "con.mix"):
        folder = cache.project_dir(tmp_path, reserved)
        assert folder.name.split(".", 1)[0].upper() not in cache._WINDOWS_RESERVED
        folder.mkdir(exist_ok=True)
    assert cache.project_dir(tmp_path, "AUX") != cache.project_dir(tmp_path, "project_AUX")
    assert cache.project_dir(tmp_path, "aux.v1") != cache.project_dir(tmp_path, "project_aux.v1")
    assert cache.project_dir(tmp_path, "aux_bus").name == "aux_bus"

    nfc = unicodedata.normalize("NFC", "ベース")
    nfd = unicodedata.normalize("NFD", "ベース")
    assert nfc != nfd
    assert cache.project_dir(tmp_path, nfd) == cache.project_dir(tmp_path, nfc)
    assert cache.project_dir(tmp_path, nfd).name == nfc

    long_a = "あ" * 90
    long_b = "あ" * 89 + "い"
    dir_a = cache.project_dir(tmp_path, long_a)
    dir_b = cache.project_dir(tmp_path, long_b)
    assert len(dir_a.name.encode("utf-8")) <= 120
    assert dir_a != dir_b
    dir_a.mkdir()
    assert dir_a.is_dir()

    long_reserved = "AUX." + "x" * 200
    dir_res = cache.project_dir(tmp_path, long_reserved)
    assert dir_res.name.split(".", 1)[0].upper() not in cache._WINDOWS_RESERVED
    assert len(dir_res.name.encode("utf-8")) <= 120


def test_cache_size_and_prune_tolerate_concurrent_removals(tmp_path, monkeypatch):
    import shutil  # noqa: PLC0415

    assert cache.size(tmp_path / "missing") == 0
    assert cache.prune(tmp_path / "missing", tmp_path / "keep", execute.finished_run, cap=0) == []

    project = cache.project_dir(tmp_path, "Race")
    project.mkdir()
    r1 = project / "20260101T000000000001Z-aaaaaaaa"
    r2 = project / "20260101T000000000002Z-bbbbbbbb"
    keep = project / "20260101T000000000003Z-cccccccc"
    for d in (r1, r2, keep):
        d.mkdir()
        (d / "a.bin").write_bytes(b"x" * 100)
        (d / execute.RESULT).write_text("{}", encoding="utf-8")

    # Vanishing file during size() stat does not crash.
    vanishing = r1 / "vanish.tmp"
    vanishing.write_bytes(b"y" * 50)
    real_stat = Path.stat

    def flaky_stat(self, *args, **kwargs):
        if self == vanishing:
            raise FileNotFoundError(self)
        return real_stat(self, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", flaky_stat)
    assert cache.size(r1) == 102  # 100 + len("{}")
    monkeypatch.undo()

    # Vanishing run during finished() check is skipped cleanly.
    vanished_in_check = project / "20260101T000000000000Z-00000000"
    vanished_in_check.mkdir()

    def flaky_finished(p):
        if p == vanished_in_check:
            raise FileNotFoundError(p)
        return execute.finished_run(p)

    # Concurrent prune deleting r1 right as shutil.rmtree runs: prune skips r1 and still prunes r2.
    real_rmtree = shutil.rmtree

    def racing_rmtree(path, *args, **kwargs):
        if path == r1:
            real_rmtree(path)
            raise FileNotFoundError(path)
        return real_rmtree(path, *args, **kwargs)

    monkeypatch.setattr(shutil, "rmtree", racing_rmtree)
    removed = cache.prune(project, keep, flaky_finished, cap=120)
    assert removed == [r2.name]
    assert not r1.exists()
    assert not r2.exists()
    assert keep.exists()


def test_muted_children_inside_unmuted_group_do_not_propagate_into_sounds():
    song = inventory(
        ("g", "Drums", "Group", None, False),
        ("a", "Kick", "Instrument", "g", True),
        ("b", "Snare", "Instrument", "g", True),
    )
    roles = classify.classify(classify.members(song))
    planned = plan.plan(song, roles, {}, (0, 8))
    assert [n.id for n in planned.nodes] == ["mix"]
    assert planned.skipped == (
        {"node": "group:Drums", "reason": "plays nothing in the span"},
        {"node": "track:Kick", "reason": "muted"},
        {"node": "track:Snare", "reason": "muted"},
    )

    # Adding one unmuted sounding child keeps the group and that child only.
    mixed = inventory(
        ("g", "Drums", "Group", None, False),
        ("a", "Kick", "Instrument", "g", True),
        ("b", "Snare", "Instrument", "g", False),
    )
    mixed_roles = classify.classify(classify.members(mixed))
    mixed_plan = plan.plan(mixed, mixed_roles, {}, (0, 8))
    assert [n.id for n in mixed_plan.nodes] == ["mix", "group:Drums", "track:Snare"]
    assert mixed_plan.skipped == ({"node": "track:Kick", "reason": "muted"},)


def test_hybrid_stems_and_preroll_use_only_audible_clips(tmp_path, monkeypatch):
    host = TreeHost(tmp_path)
    clips = [
        clip(KICK, 0, 4),
        {**clip(KICK, 4, 4), "kind": "audio"},
        {**clip(HAT, 4), "muted": True},
        {**clip(BASS, 4), "kind": "audio", "muted": True},
    ]
    monkeypatch.setattr(host, "arranger_list", lambda params: {**ARRANGER, "clips": clips})
    song = asyncio.run(acquire.from_host(host, 5000, include_muted=True, inputs=frozenset({"devices"})))
    roles, categories = execute.classified(song, {})
    planned = plan.plan(song, roles, categories, (4, 8))
    assert [n.source for n in planned.nodes] == ["master", BUS, KICK]
    assert plan.crossing_tracks(song, planned, 4) == ()
    assert plan.crossing_tracks(song, planned, 5) == ("track:Kick",)
    assert plan.crossing_tracks(song, planned, 2) == ()
    assert [n.source for n in plan.plan(song, roles, categories, (1, 4)).nodes] == ["master"]


@pytest.mark.parametrize("sectioned", [False, True])
def test_tree_uses_project_meter_for_whole_span_and_sections(tmp_path, monkeypatch, sectioned):
    host = TreeHost(tmp_path)
    monkeypatch.setattr(host, "arranger_list", lambda params: {**ARRANGER, "timeSignature": "3/4"})
    observed = {}
    analyze = execute.offline.analyze_source_sync

    def capture(source, args):
        observed[args["mode"], "sections" in args] = args.get("beatsPerBar")
        return analyze(source, args)

    monkeypatch.setattr(execute.offline, "analyze_source_sync", capture)
    modes = ["dynamics", "spectrum", "loudness", "level"]
    options = {"sections": [{"name": "verse", "start": 0, "end": 6}]} if sectioned else {}
    _, result = run(tmp_path, host, modes=modes, tailBeats=1, **options)
    assert observed == {
        (mode, section): None if mode == "level" else 3
        for mode in modes
        for section in ([False, True] if sectioned else [False])
    }
    mix = json.loads(Path(result["tree"]["path"]).read_text(encoding="utf-8"))["nodes"][0]
    assert mix["metrics"]["dynamics"]["beatsPerBar"] == 3
    if sectioned:
        assert mix["sectionMetrics"]["dynamics"]["sections"][0]["beatsPerBar"] == 3


def test_tree_caps_reads_and_refuses_dispatch_below_minimum(tmp_path, clock):
    client = TreeHost(tmp_path)
    host = execute.TreeHost(client, 1000)
    clock[0] = 0.75
    asyncio.run(host.call("status", {}, 5000))
    assert client.waits == {"status": 250}
    clock[0] = 0.9
    asyncio.run(host.call("tracks.list", {}, 5000))
    assert client.waits["tracks.list"] == execute.MIN_TIMEOUT_MS
    for now, method in [(0.95, "status"), (1.0, "export.audio"), (2.0, "project.read")]:
        clock[0] = now
        assert 0 <= host.remaining_ms() < execute.MIN_TIMEOUT_MS
        with pytest.raises(BridgeError) as refused:
            asyncio.run(host.call(method, {}, 5000))
        assert refused.value.reason == "deadline"
    assert client.calls == ["status", "tracks.list"]
    assert (host.reads, host.renders) == (2, 0)


@pytest.mark.parametrize("before_first_poll", [True, False])
def test_tree_returns_running_handle_without_polling_past_deadline(tmp_path, clock, monkeypatch, before_first_poll):
    client = TreeHost(tmp_path)
    client.follows = True
    export = client.export_audio

    def slow_export(params):
        handle = export(params)
        clock[0] = 4.95 if before_first_poll else 4.5
        return handle

    monkeypatch.setattr(client, "export_audio", slow_export)
    client.running = 0 if before_first_poll else 1
    with pytest.raises(HostChanged) as waiting:
        run(tmp_path, client)
    handle = waiting.value.result
    assert handle["job"] == client.handle()["job"]
    assert client.calls.count("jobs.get") == (0 if before_first_poll else 1)
    stays_pending(tmp_path, handle)
    assert follow(tmp_path, client, handle["runId"])["outcome"] == "applied"
    assert len(client.exports) == 1


def test_calibration_stops_between_renders_and_can_resume(tmp_path, clock, monkeypatch):
    client = TreeHost(tmp_path)
    export = client.export_audio

    def warmup(params):
        result = export(params)
        clock[0] = 5.0
        return result

    monkeypatch.setattr(client, "export_audio", warmup)
    with pytest.raises(BridgeError) as stopped:
        run(tmp_path, client, calibrate=True, modes=["level"])
    assert stopped.value.reason == "deadline"
    assert len(client.exports) == 1
    (pending,) = (tmp_path / "cache").glob("*/*/pending.json")
    data = json.loads(pending.read_text(encoding="utf-8"))
    assert data["phase"] is None
    assert data["cost"]["renders"] == 1
    assert data["runId"] in (stopped.value.next or "")
    result = follow(tmp_path, client, data["runId"])
    assert result["cost"]["jobs"] == len(client.exports) == 4


def test_resuming_with_only_time_for_project_reads_preserves_the_full_job(tmp_path, monkeypatch):
    client, handle = running(tmp_path, monkeypatch)
    now = spent_clock(monkeypatch)
    read = client.project_key_get
    polls = client.calls.count("jobs.get")

    def exhaust_budget(params):
        now[0] = 4.99
        return read(params)

    monkeypatch.setattr(client, "project_key_get", exhaust_budget)
    with pytest.raises(HostChanged) as stopped:
        follow(tmp_path, client, handle["runId"])
    assert stopped.value.result["job"] == handle["job"]
    assert client.calls.count("jobs.get") == polls
    assert len(client.exports) == 1
    stays_pending(tmp_path, handle)


def test_tree_omits_out_of_range_beats_per_bar_without_failing_post_render(tmp_path, monkeypatch):
    host = TreeHost(tmp_path)
    monkeypatch.setattr(host, "arranger_list", lambda params: {**ARRANGER, "timeSignature": "3/16"})
    observed = {}
    analyze = execute.offline.analyze_source_sync

    def capture(source, args):
        observed[args["mode"]] = args.get("beatsPerBar")
        return analyze(source, args)

    monkeypatch.setattr(execute.offline, "analyze_source_sync", capture)
    _, result = run(tmp_path, host, modes=["loudness", "spectrum"], tailBeats=1)
    assert result["outcome"] == "applied"
    assert observed == {"loudness": None, "spectrum": None}


def test_tree_propagates_budget_deadline_from_swallowed_acquire_and_key_reads(tmp_path, monkeypatch):
    client, handle = running(tmp_path, monkeypatch)
    now = spent_clock(monkeypatch)
    original_call = client.call

    async def exhaust_after_read(method, params, timeout_ms=5000):
        result = await original_call(method, params, timeout_ms)
        if method == "project.read":
            now[0] = 4.99
        return result

    monkeypatch.setattr(client, "call", exhaust_after_read)
    with pytest.raises(BridgeError) as key_stopped:
        follow(tmp_path, client, handle["runId"])
    assert key_stopped.value.reason == "deadline"
    assert handle["runId"] in (key_stopped.value.next or "")

    now[0] = 0.0

    async def partial_read_and_exhaust(method, params, timeout_ms=5000):
        result = await original_call(method, params, timeout_ms)
        if method == "project.read":
            now[0] = 4.99
            return {**result, "complete": False, "stoppedAt": "limit_reached", "devices": []}
        return result

    monkeypatch.setattr(client, "call", partial_read_and_exhaust)
    with pytest.raises(BridgeError) as acquire_stopped:
        follow(tmp_path, client, handle["runId"])
    assert acquire_stopped.value.reason == "deadline"
    assert handle["runId"] in (acquire_stopped.value.next or "")
    stays_pending(tmp_path, handle)

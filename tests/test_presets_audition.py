"""presets.audition over a fake host that renders synthetic tones for the notes each track was given."""

import asyncio
import math
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf
from audition_support import (
    EXISTING,
    SWEEP,
    Preset,
    file_insert,
    host_for,
    killed,
    resume,
    rows,
    run,
)

from bitwig_agent.analysis_tree import cache
from bitwig_agent.analysis_tree.execute import analyze_modes
from bitwig_agent.core.composed import HANDLERS
from bitwig_agent.errors import BridgeError, bridge_error
from bitwig_agent.presets_audition import execute, measure, plan
from bitwig_agent.presets_audition.manifest import Manifest
from bitwig_agent.protocol import TOOLS, validate_call
from bitwig_agent.protocol.presets import SCAN_MARGIN_DB, SCAN_SILENCE_DB, TAIL_CEILING_BEATS

POLYMER_A = Preset("Warm A", db=-14.0)
POLYMER_B = Preset("Warm B", db=-20.0)
RHODES = Preset("Amped Rhodes", device="Sampler", db=-26.0)
DRUMS = Preset("Kit", device="Drum Machine", db=-18.0, sounds=frozenset(range(36, 40)), pads=(36, 37, 38, 39))
PAD = Preset("Slow Pad", db=-24.0, drone=True)
LIAR = Preset("File Name", shows_as="Other Name", db=-22.0)
EFFECT = Preset("Chorus", device="Chorus+", kind="audio-effect")


pytestmark = pytest.mark.usefixtures("in_process_pool")


def test_five_presets_one_job_each_file_belongs_to_its_track_and_the_original_is_untouched(tmp_path):
    presets = [POLYMER_A, POLYMER_B, RHODES, DRUMS, PAD]
    host = host_for(tmp_path, presets)
    result = run(tmp_path, host, presets)
    assert (result["outcome"], result["verification"]) == ("applied", "file_readback")
    (export,) = host.exports
    assert [s["name"] for s in export["sources"]] == [f"Audition {i}" for i in range(1, 6)]
    items = {r["requested"]["name"]: r for r in result["items"]}
    assert [r["index"] for r in result["items"]] == [0, 1, 2, 3, 4]
    for i, row in enumerate(items.values()):
        assert row["track"]["name"] == f"Audition {i + 1}"
        assert Path(row["file"]).name == f"stem-{i + 1:02d}.flac"
        assert row["outcome"] == "applied"
    assert items["Amped Rhodes"]["device"]["name"] == "Sampler"
    assert items["Amped Rhodes"]["identity"] == "confirmed"
    assert items["Warm A"]["device"]["name"] == items["Warm B"]["device"]["name"] == "Polymer"
    assert items["Warm A"]["presetName"] != items["Warm B"]["presetName"]
    assert items["Warm A"]["loudness"]["integratedLufs"] > items["Warm B"]["loudness"]["integratedLufs"]
    assert result["original"] == {
        "viewHashBefore": result["original"]["viewHashBefore"],
        "viewHashAfter": result["original"]["viewHashBefore"],
        "equal": True,
        "trackIdsEqual": True,
        "projectModified": True,
    }
    assert host.tracks == EXISTING
    assert len(result["cleanup"]["deleted"]) == 5
    assert result["cleanup"]["unknown"] == result["cleanup"]["leftovers"] == []
    assert result["cost"]["renders"] == 1
    assert host.methods().count("tracks.delete") == 5


def test_a_drum_machine_is_swept_on_its_pads_and_a_silent_phrase_does_not_make_it_silent(tmp_path):
    host = host_for(tmp_path, [DRUMS, POLYMER_A])
    result = run(tmp_path, host, [DRUMS, POLYMER_A])
    drums, synth = result["items"]
    assert (drums["scanSource"], synth["scanSource"]) == ("pads", "range")
    assert drums["soundingKeys"] == [36, 37, 38, 39]
    assert drums["range"] == {"low": 36, "high": 39}
    assert drums["loudnessSource"] == "scan"
    assert drums["silent"] is False
    assert synth["soundingKeys"] == list(range(36, 48))
    assert (synth["scanVelocity"], synth["scanDuration"]) == (100, 0.5)
    assert [n["pitch"] for n in host.notes[drums["track"]["id"]] if n["beat"] >= 8] == [36, 37, 38, 39]


def test_a_preset_that_makes_no_sound_is_silent_and_gets_no_matched_copy(tmp_path):
    mute = Preset("Mute", sounds=frozenset())
    host = host_for(tmp_path, [mute, POLYMER_B])
    result = run(tmp_path, host, [mute, POLYMER_B])
    silent, sound = result["items"]
    assert silent["silent"] is True
    assert "matchedFile" not in silent
    assert sound["gainDb"] == 0


def test_equal_loudness_copies_are_lowered_to_the_quietest_stem_and_never_raised(tmp_path):
    presets = [POLYMER_A, POLYMER_B, RHODES]
    host = host_for(tmp_path, presets)
    result = run(tmp_path, host, presets)
    a, b, rhodes = result["items"]
    assert rhodes["gainDb"] == 0
    assert a["gainDb"] == pytest.approx(-12.0, abs=0.1)
    assert b["gainDb"] == pytest.approx(-6.0, abs=0.1)
    assert all(r["gainDb"] <= 0 for r in result["items"])
    original, copy = sf.read(a["file"])[0], sf.read(a["matchedFile"])[0]
    assert abs(copy).max() == pytest.approx(abs(original).max() * 10 ** (a["gainDb"] / 20), rel=1e-3)
    unmatched = run(tmp_path, host_for(tmp_path, presets), presets, match=False)
    assert all("matchedFile" not in r for r in unmatched["items"])


def test_a_drone_still_sounding_at_the_end_reports_tail_cut(tmp_path):
    host = host_for(tmp_path, [PAD, POLYMER_A])
    result = run(tmp_path, host, [PAD, POLYMER_A])
    pad, synth = result["items"]
    assert (pad["tailCut"], synth["tailCut"]) == (True, False)


def test_the_preset_the_device_reports_decides_identity_not_its_name(tmp_path):
    host = host_for(tmp_path, [LIAR])
    (row,) = run(tmp_path, host, [LIAR])["items"]
    assert (row["identity"], row["presetName"]) == ("mismatch", "Other Name")
    plugin = {"items": [{"insert": {"kind": "vst3", "id": "0" * 32}}]}
    assert execute.steps.identity(plugin["items"][0], "Whatever") == "unknown"
    assert execute.steps.identity(rows([LIAR])[0], None) == "unknown"


def test_a_device_that_is_not_an_instrument_ends_not_applied_is_not_rendered_and_its_track_is_deleted(tmp_path):
    host = host_for(tmp_path, [EFFECT, POLYMER_A])
    result = run(tmp_path, host, [EFFECT, POLYMER_A])
    effect, synth = result["items"]
    assert (result["outcome"], result["reason"]) == ("not_applied", "not_instrument")
    assert result["message"] == "1 of 2 items ended not_applied; see items."
    assert (effect["outcome"], effect["reason"]) == ("not_applied", "not_instrument")
    assert "file" not in effect
    assert synth["outcome"] == "applied"
    assert len(host.exports[0]["sources"]) == 1
    assert host.tracks == EXISTING
    assert len(result["cleanup"]["deleted"]) == 2


def test_a_row_whose_search_result_names_another_device_type_is_refused_before_anything_is_written(tmp_path):
    host = host_for(tmp_path, [POLYMER_A])
    params, _ = validate_call(
        "presets.audition",
        {"items": [{"deviceType": "audio-effect", "insert": file_insert("Warm A")}], "directory": str(tmp_path)},
    )
    with pytest.raises(BridgeError) as refused:
        asyncio.run(HANDLERS["presets.audition"](host, params, 5000))
    assert refused.value.error["reason"] == "invalid_params"
    assert host.methods() == []


def test_a_playing_transport_is_refused_before_a_write(tmp_path):
    host = host_for(tmp_path, [POLYMER_A])
    host.playing = True
    with pytest.raises(BridgeError) as refused:
        run(tmp_path, host, [POLYMER_A])
    assert refused.value.error["reason"] == "not_ready"
    assert "tracks.insert" not in host.methods()


def test_keep_leaves_the_tracks_and_lists_them(tmp_path):
    host = host_for(tmp_path, [POLYMER_A])
    result = run(tmp_path, host, [POLYMER_A], keep=True)
    assert "original" not in result
    assert result["kept"] == [result["items"][0]["track"]]
    assert "tracks.delete" not in host.methods()
    assert len(host.tracks) == 3


def test_a_delete_that_ends_unknown_is_reported_never_retried_and_the_others_are_deleted(tmp_path):
    presets = [POLYMER_A, POLYMER_B, RHODES]
    host = host_for(tmp_path, presets)
    host.unknown_delete = {"Audition 2"}
    result = run(tmp_path, host, presets)
    assert [t["name"] for t in result["cleanup"]["deleted"]] == ["Audition 3", "Audition 1"]
    assert [e["track"]["name"] for e in result["cleanup"]["unknown"]] == ["Audition 2"]
    assert host.methods().count("tracks.delete") == 3
    assert result["original"]["trackIdsEqual"] is False
    assert result["original"]["equal"] is False
    assert (result["outcome"], result["reason"]) == ("unknown", "not_observed")
    assert "verification" not in result
    assert "Audition 2" in result["next"]
    assert result["next"].startswith("Inspect with tracks.list")
    assert {r["outcome"] for r in result["items"]} == {"applied"}


def test_a_delete_the_host_refuses_before_dispatch_is_a_leftover_and_the_call_is_unknown(tmp_path):
    presets = [POLYMER_A, POLYMER_B]
    host = host_for(tmp_path, presets)
    host.refused_delete = {"Audition 1"}
    result = run(tmp_path, host, presets)
    (left,) = result["cleanup"]["leftovers"]
    assert (left["track"]["name"], left["reason"]) == ("Audition 1", "unsafe_state")
    assert result["cleanup"]["refused"] == result["cleanup"]["unknown"] == []
    assert (result["outcome"], result["reason"]) == ("unknown", "unsafe_state")
    assert "Audition 1" in result["next"]
    assert host.methods().count("tracks.delete") == 2


def test_a_delete_that_came_back_not_applied_is_filed_as_refused_and_the_call_is_unknown(tmp_path):
    presets = [POLYMER_A, POLYMER_B]
    host = host_for(tmp_path, presets)
    host.not_applied_delete = {"Audition 1"}
    result = run(tmp_path, host, presets)
    assert result["cleanup"]["unknown"] == result["cleanup"]["leftovers"] == []
    (refused,) = result["cleanup"]["refused"]
    assert (refused["track"]["name"], refused["reason"], refused["next"]) == (
        "Audition 1",
        "unsafe_state",
        "tracks.list",
    )
    assert [t["name"] for t in result["cleanup"]["deleted"]] == ["Audition 2"]
    assert (result["outcome"], result["reason"]) == ("unknown", "unsafe_state")
    assert "Audition 1" in result["next"]
    assert "Audition 2" not in result["next"]
    assert host.methods().count("tracks.delete") == 2
    assert result["original"]["trackIdsEqual"] is False
    again = resume(tmp_path, host, result["runId"])
    assert again["outcome"] == "unknown"
    assert host.methods().count("tracks.delete") == 2


def test_a_track_renamed_by_the_preset_load_is_left_and_reported_not_deleted(tmp_path):
    presets = [POLYMER_A, RHODES]
    host = host_for(tmp_path, presets)
    host.renamed_on_load = {"Amped Rhodes"}
    result = run(tmp_path, host, presets)
    assert [e["track"]["name"] for e in result["cleanup"]["leftovers"]] == ["Audition 2"]
    assert result["cleanup"]["leftovers"][0]["reason"] == "target_changed"
    assert (result["outcome"], result["reason"]) == ("unknown", "target_changed")
    assert [t["name"] for t in result["cleanup"]["deleted"]] == ["Audition 1"]


def test_an_insert_that_ends_unknown_stops_the_writes_and_the_render_and_keeps_the_tracks(tmp_path):
    presets = [POLYMER_A, POLYMER_B, RHODES]
    host = host_for(tmp_path, presets)
    host.unknown_insert = "Audition 2"
    result = run(tmp_path, host, presets)
    assert result["outcome"] == "unknown"
    assert host.exports == []
    assert "tracks.delete" not in host.methods()
    assert [r["outcome"] for r in result["items"]] == ["not_applied", "unknown", "not_applied"]
    assert [r["reason"] for r in result["items"]] == ["not_rendered", "not_observed", "not_reached"]
    assert result["cleanup"]["leftovers"] == [
        {"item": 1, "step": "tracks.insert", "reason": "not_observed", "next": "tracks.list"},
        {"track": result["tracks"][0], "reason": "not_observed", "next": "tracks.list"},
    ]
    assert [t["name"] for t in result["tracks"]] == ["Audition 1"]


def test_devices_insert_unknown_records_orphaned_tracks_in_manifest_and_result(tmp_path):
    presets = [POLYMER_A, DRUMS]
    host = host_for(tmp_path, presets)
    host.unknown_insert_device = {"Kit"}
    result = run(tmp_path, host, presets)
    assert (result["outcome"], result["reason"]) == ("unknown", "not_observed")
    assert "tracks.delete" not in host.methods()
    assert [t["name"] for t in result["tracks"]] == ["Audition 1", "Audition 2"]
    audition_1, audition_2 = result["tracks"]
    expected_leftovers = [
        {
            "item": 1,
            "step": "devices.insert",
            "reason": "not_observed",
            "next": "tracks.list",
            "track": audition_2,
        },
        {"track": audition_1, "reason": "not_observed", "next": "tracks.list"},
    ]
    assert result["cleanup"]["leftovers"] == expected_leftovers
    stored = Manifest.load(Path(result["folder"])).data
    assert stored["cleanup"]["leftovers"] == expected_leftovers
    assert stored["result"]["cleanup"]["leftovers"] == expected_leftovers
    assert "Audition 1" in result["next"]
    assert "Audition 2" in result["next"]


def test_single_item_devices_insert_unknown_records_audition_1_leftover(tmp_path):
    host = host_for(tmp_path, [DRUMS])
    host.unknown_insert_device = {"Kit"}
    result = run(tmp_path, host, [DRUMS])
    assert result["outcome"] == "unknown"
    (audition_1,) = result["tracks"]
    expected = [
        {
            "item": 0,
            "step": "devices.insert",
            "reason": "not_observed",
            "next": "tracks.list",
            "track": audition_1,
        }
    ]
    assert result["cleanup"]["leftovers"] == expected
    assert Manifest.load(Path(result["folder"])).data["cleanup"]["leftovers"] == expected
    assert "Audition 1" in result["next"]


def test_a_render_that_ends_not_applied_deletes_the_tracks_and_marks_every_row_not_rendered(tmp_path):
    host = host_for(tmp_path, [POLYMER_A, POLYMER_B])
    host.export_answer = {"outcome": "not_applied", "reason": "busy", "message": "A render is running."}
    result = run(tmp_path, host, [POLYMER_A, POLYMER_B])
    assert (result["outcome"], result["reason"]) == ("not_applied", "busy")
    assert [r["reason"] for r in result["items"]] == ["not_rendered", "not_rendered"]
    assert host.tracks == EXISTING
    assert host.methods().count("export.audio") == 1


def test_a_render_that_ends_unknown_keeps_the_tracks(tmp_path):
    host = host_for(tmp_path, [POLYMER_A])
    host.export_answer = unknown_export()
    result = run(tmp_path, host, [POLYMER_A])
    assert result["outcome"] == "unknown"
    assert "tracks.delete" not in host.methods()
    assert len(host.tracks) == 3


def unknown_export():
    return {"outcome": "unknown", "reason": "not_observed", "message": "No file was observed."}


def test_nothing_is_rendered_when_no_item_is_an_instrument(tmp_path):
    host = host_for(tmp_path, [EFFECT])
    result = run(tmp_path, host, [EFFECT])
    assert (result["outcome"], result["reason"]) == ("not_applied", "nothing_to_render")
    assert host.exports == []
    assert host.tracks == EXISTING


def test_a_refusal_of_one_insert_ends_that_row_and_the_others_go_on(tmp_path, monkeypatch):
    host = host_for(tmp_path, [POLYMER_A, POLYMER_B])
    original = host.devices_insert

    def refuse_first(params):
        if params["to"]["name"] == "Audition 1":
            raise BridgeError({"code": "invalid_params", "reason": "invalid_file", "message": "Cannot load."})
        return original(params)

    monkeypatch.setattr(host, "devices_insert", refuse_first)
    first, second = run(tmp_path, host, [POLYMER_A, POLYMER_B])["items"]
    assert (first["outcome"], first["reason"], first["step"]) == ("not_applied", "invalid_file", "devices.insert")
    assert second["outcome"] == "applied"
    assert host.tracks == EXISTING


def test_a_render_over_the_budget_returns_the_running_job_and_run_follows_it_without_a_second_render(tmp_path, clock):
    presets = [POLYMER_A, RHODES]
    host = host_for(tmp_path, presets)
    host.follows, host.running = True, 10**9
    handle = run(tmp_path, host, presets)
    assert handle["job"]["state"] == "running"
    assert handle["next"] == f"presets.audition run={handle['runId']} directory={tmp_path / 'cache'}"
    assert len(host.tracks) == 4
    manifest = Manifest.load(Path(handle["folder"]))
    assert (manifest.data["stage"], manifest.data["job"]["id"]) == ("exporting", host.JOB)
    assert resume(tmp_path, host, handle["runId"])["job"]["state"] == "running"
    host.running = 1
    result = resume(tmp_path, host, handle["runId"])
    assert result["outcome"] == "applied"
    assert [r["outcome"] for r in result["items"]] == ["applied", "applied"]
    assert result["original"]["equal"] is True
    assert host.tracks == EXISTING
    assert host.methods().count("export.audio") == 1
    assert host.methods().count("tracks.insert") == 2
    again = resume(tmp_path, host, handle["runId"], limit=1)
    assert again["stored"] is True
    assert len(again["items"]) == 1
    assert again["truncated"] == {"shown": 1, "total": 2, "nextOffset": 1}
    calls = len(host.calls)
    resume(tmp_path, host, handle["runId"], offset=1)
    assert len(host.calls) == calls


def test_a_followed_render_that_ends_without_files_deletes_the_tracks(tmp_path, clock, monkeypatch):
    host = host_for(tmp_path, [POLYMER_A])
    host.follows, host.running = True, 10**9
    handle = run(tmp_path, host, [POLYMER_A])
    host.running = 0
    host.finished = {"outcome": "not_applied", "reason": "busy", "message": "A render is running."}
    result = resume(tmp_path, host, handle["runId"])
    assert result["reason"] == "busy"
    assert host.tracks == EXISTING


def test_a_run_killed_between_steps_deletes_only_its_tracks_and_never_writes_again(tmp_path):
    host = host_for(tmp_path, [POLYMER_A])
    host.kill_before = ("devices.list", 1)
    run_id = killed(tmp_path, host)
    assert Manifest.load(next((tmp_path / "cache").glob(f"*/{run_id}"))).data["stage"] == "writing"
    host.kill_before = None
    result = resume(tmp_path, host, run_id)
    assert (result["outcome"], result["reason"]) == ("not_applied", "interrupted")
    assert host.tracks == EXISTING
    assert host.methods().count("tracks.insert") == 1
    assert "export.audio" not in host.methods()
    assert resume(tmp_path, host, run_id)["reason"] == "interrupted"


@pytest.mark.parametrize("step", ["tracks.insert", "devices.insert", "clips.insert"])
def test_a_write_whose_answer_was_never_seen_is_unknown_listed_and_not_done_again(tmp_path, step):
    host = host_for(tmp_path, [POLYMER_A])
    host.kill_after = (step, 1)
    run_id = killed(tmp_path, host)
    manifest = Manifest.load(next((tmp_path / "cache").glob(f"*/{run_id}")))
    assert manifest.rows[0]["pending"] == step
    host.kill_after = None
    before = list(host.methods())
    result = resume(tmp_path, host, run_id)
    assert (result["outcome"], result["reason"]) == ("unknown", "not_observed")
    expected_entry = {"item": 0, "step": step, "reason": "not_observed", "next": "tracks.list"}
    if step != "tracks.insert":
        expected_entry["track"] = result["tracks"][0]
    assert result["cleanup"]["leftovers"] == [expected_entry]
    assert "tracks.list" in result["next"]
    assert host.methods() == before
    assert result["items"][0]["outcome"] == "unknown"


def test_a_delete_whose_answer_was_never_seen_is_unknown_and_the_others_are_still_deleted(tmp_path):
    presets = [POLYMER_A, POLYMER_B]
    host = host_for(tmp_path, presets)
    host.kill_after = ("tracks.delete", 1)
    run_id = killed(tmp_path, host, presets)
    assert Manifest.load(next((tmp_path / "cache").glob(f"*/{run_id}"))).data["deleting"][0]["name"] == "Audition 2"
    host.kill_after = None
    result = resume(tmp_path, host, run_id)
    assert [e["track"]["name"] for e in result["cleanup"]["unknown"]] == ["Audition 2"]
    assert [t["name"] for t in result["cleanup"]["deleted"]] == ["Audition 1"]
    assert host.methods().count("tracks.delete") == 2
    assert host.methods().count("export.audio") == 1
    assert (result["outcome"], result["reason"]) == ("unknown", "not_observed")


def test_a_run_killed_as_the_render_was_dispatched_is_unknown_and_touches_nothing(tmp_path):
    host = host_for(tmp_path, [POLYMER_A])
    host.kill_before = ("export.audio", 1)
    run_id = killed(tmp_path, host)
    host.kill_before = None
    calls = len(host.calls)
    result = resume(tmp_path, host, run_id)
    assert (result["outcome"], result["reason"]) == ("unknown", "not_observed")
    assert len(host.calls) == calls
    assert result["items"][0]["outcome"] == "unknown"
    assert len(host.tracks) == 3


def test_a_run_killed_while_following_its_render_resumes_from_the_job_in_its_manifest(tmp_path, clock):
    host = host_for(tmp_path, [POLYMER_A])
    host.follows = True
    host.kill_before = ("jobs.get", 1)
    run_id = killed(tmp_path, host)
    manifest = Manifest.load(next((tmp_path / "cache").glob(f"*/{run_id}")))
    assert (manifest.data["stage"], manifest.data["job"]["id"]) == ("exporting", host.JOB)
    host.kill_before = None
    result = resume(tmp_path, host, run_id)
    assert result["outcome"] == "applied"
    assert host.methods().count("export.audio") == 1
    assert host.tracks == EXISTING


def test_a_run_killed_after_its_render_finishes_from_its_manifest(tmp_path):
    host = host_for(tmp_path, [POLYMER_A])
    host.kill_before = ("tracks.delete", 1)
    run_id = killed(tmp_path, host)
    manifest = Manifest.load(next((tmp_path / "cache").glob(f"*/{run_id}")))
    assert manifest.data["stage"] == "rendered"
    host.kill_before = None
    result = resume(tmp_path, host, run_id)
    assert [e["track"]["name"] for e in result["cleanup"]["unknown"]] == ["Audition 1"]
    assert result["outcome"] == "unknown"
    assert host.methods().count("export.audio") == 1
    assert host.methods().count("tracks.delete") == 1


def test_a_followed_job_that_cannot_be_read_is_unknown_and_deletes_nothing(tmp_path, clock, monkeypatch):
    host = host_for(tmp_path, [POLYMER_A])
    host.follows = True

    def lost(params):
        raise bridge_error("transport", "The bridge dropped.")

    monkeypatch.setattr(host, "jobs_get", lost)
    result = run(tmp_path, host, [POLYMER_A])
    assert (result["outcome"], result["reason"]) == ("unknown", "transport")
    assert "never resend" in result["next"]
    assert f"run={result['runId']}" in result["next"]
    assert "tracks.delete" not in host.methods()
    assert len(host.tracks) == 3
    monkeypatch.undo()
    host.running = 0
    assert resume(tmp_path, host, result["runId"])["outcome"] == "applied"
    assert host.tracks == EXISTING


def test_run_with_an_unknown_id_is_refused(tmp_path):
    with pytest.raises(BridgeError) as refused:
        resume(tmp_path, host_for(tmp_path, []), "20260101T000000000000Z-00000000")
    assert refused.value.error["reason"] == "invalid_params"


def test_prune_removes_only_finished_runs_of_this_tool(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    finished, open_run, bare, unreadable = (project / n for n in ("a", "b", "c", "d"))
    for folder, text in ((finished, '{"stage": "done"}'), (open_run, '{"stage": "exporting"}'), (unreadable, "{")):
        folder.mkdir()
        (folder / "manifest.json").write_text(text, encoding="utf-8")
    bare.mkdir()
    (bare / "mine.bin").write_bytes(b"x")
    keep = project / "e"
    keep.mkdir()
    assert cache.prune(project, keep, execute.finished, cap=0) == ["a"]
    assert all(p.exists() for p in (open_run, bare, unreadable, keep))


def test_a_run_in_a_folder_the_caller_named_is_never_pruned_and_a_default_one_keeps_foreign_folders(tmp_path):
    host = host_for(tmp_path, [POLYMER_A])
    first = run(tmp_path, host, [POLYMER_A])
    foreign = Path(first["folder"]).parent / "mine"
    foreign.mkdir()
    host.tracks = list(EXISTING)
    run(tmp_path, host, [POLYMER_A])
    assert foreign.exists()
    assert Path(first["folder"]).exists()


def test_a_render_still_running_blocks_the_audition_before_any_write(tmp_path):
    host = host_for(tmp_path, [POLYMER_A])
    host.holds = [{"id": "render.job", "description": "A export.audio is still rendering natively."}]
    with pytest.raises(BridgeError) as refused:
        run(tmp_path, host, [POLYMER_A])
    assert refused.value.error["reason"] == "busy"
    assert "No audition was started" in refused.value.error["message"]
    assert "tracks.insert" not in host.methods()


def test_a_phrase_clips_insert_would_refuse_is_refused_before_any_write(tmp_path):
    host = host_for(tmp_path, [POLYMER_A])
    phrase = [
        {"beat": 0, "pitch": 60, "velocity": 90, "duration": 2},
        {"beat": 1, "pitch": 60, "velocity": 90, "duration": 2},
    ]
    with pytest.raises(BridgeError) as refused:
        run(tmp_path, host, [POLYMER_A], phrase=phrase)
    assert refused.value.error["reason"] == "invalid_params"
    assert "tracks.insert" not in host.methods()


def test_a_stem_whose_phrase_is_silent_but_whose_sweep_sounds_is_measured_and_matched_by_the_sweep(tmp_path):
    presets = [DRUMS, POLYMER_A]
    host = host_for(tmp_path, presets)
    drums, synth = run(tmp_path, host, presets)["items"]
    assert (drums["loudnessSource"], synth["loudnessSource"]) == ("scan", "phrase")
    assert drums["silent"] is False
    assert drums["loudness"]["integratedLufs"] is not None
    assert "matchedFile" in drums
    assert min(drums["gainDb"], synth["gainDb"]) <= 0
    assert max(drums["gainDb"], synth["gainDb"]) == 0


def test_a_sweep_over_a_drum_machine_without_pads_falls_back_to_the_key_range(tmp_path):
    pitched = Preset("Plain Drum", device="Drum Machine", db=-18.0)
    host = host_for(tmp_path, [pitched])
    (row,) = run(tmp_path, host, [pitched])["items"]
    assert row["scanSource"] == "range"


def test_without_a_phrase_loudness_is_measured_over_the_sweep(tmp_path):
    host = host_for(tmp_path, [POLYMER_A])
    params, _ = validate_call(
        "presets.audition", {"items": rows([POLYMER_A]), "scan": SWEEP, "directory": str(tmp_path / "cache")}
    )
    (row,) = asyncio.run(HANDLERS["presets.audition"](host, params, 5000))["items"]
    assert row["loudness"]["integratedLufs"] is not None
    assert row["soundingKeys"] == list(range(36, 48))


def test_a_phrase_without_a_sweep_has_no_sounding_keys(tmp_path):
    host = host_for(tmp_path, [POLYMER_A])
    (row,) = run(tmp_path, host, [POLYMER_A], scan=False)["items"]
    assert "soundingKeys" not in row
    assert "scanSource" not in row
    assert row["silent"] is False


def test_the_timeline_puts_the_phrase_after_the_pre_roll_and_the_sweep_after_the_phrase():
    line = plan.timeline(
        {"phrase": [{"beat": 0, "pitch": 60, "velocity": 90, "duration": 5}], "scan": {"low": 60, "high": 62}}, 4.0
    )
    assert (line.pre_roll, line.phrase_end, line.tail) == (4.0, 12.0, TAIL_CEILING_BEATS)
    item = plan.item_plan(line, [])
    assert [(n["beat"], n["pitch"]) for n in item.notes] == [(4.0, 60), (12.0, 60), (13.0, 61), (14.0, 62)]
    assert (item.scan_span, item.end, item.clip_length) == ((12.0, 15.0), 15.0, 16.0)
    assert item.phrase == (4.0, 12.0)
    assert plan.resolve_scan(False) is None


def test_the_method_is_composed_and_its_examples_validate():
    spec = TOOLS["presets.audition"]
    assert not spec.host
    for example in spec.examples:
        validate_call("presets.audition", example)


@pytest.mark.parametrize(
    ("args", "message"),
    [
        ({"items": [{"insert": file_insert("x")}], "scan": False}, "nothing to play"),
        ({"items": [{"insert": file_insert("x")}], "scan": {"low": 70, "high": 60}}, "low must not be above high"),
        ({"run": "20260101T000000000000Z-00000000", "items": [{"insert": file_insert("x")}]}, "start a new audition"),
        ({"phrase": [{"beat": 0, "pitch": 60, "velocity": 90, "duration": 1}]}, "items is required"),
        ({"items": []}, "at least 1"),
        ({"items": [{"name": "no insert"}]}, "insert"),
        ({"run": "20261211T120000000000Z-0123abcd", "directory": "../outside"}, "absolute normalized path"),
        ({"run": "20261211T120000000000Z-0123abcd", "directory": "relative/dir"}, "absolute normalized path"),
        ({"run": "20261211T120000000000Z-0123abcd", "directory": "/tmp/../outside"}, "absolute normalized path"),
        ({"run": "20261211T120000000000Z-0123abcd", "directory": "/tmp/bad\x00dir"}, "absolute normalized path"),
        ({"items": [{"insert": file_insert("x")}], "directory": "../outside"}, "absolute normalized path"),
    ],
)
def test_a_request_that_could_not_play_anything_or_mixes_run_with_a_new_audition_is_refused(args, message):
    with pytest.raises(ValueError, match=message):
        validate_call("presets.audition", args)


def test_presets_audition_run_accepts_absolute_normalized_directory():
    args, _ = validate_call(
        "presets.audition",
        {"run": "20261211T120000000000Z-0123abcd", "directory": "/tmp/audition"},
    )
    assert args["directory"] == "/tmp/audition"


def test_a_stem_the_export_does_not_report_ends_not_rendered_and_the_others_are_measured(tmp_path, monkeypatch):
    host = host_for(tmp_path, [POLYMER_A, POLYMER_B])
    original = host.rendered

    def without_first(params, signals):
        done = original(params, signals)
        return {**done, "files": done["files"][1:]}

    monkeypatch.setattr(host, "rendered", without_first)
    first, second = run(tmp_path, host, [POLYMER_A, POLYMER_B])["items"]
    assert (first["outcome"], first["reason"]) == ("not_applied", "not_rendered")
    assert second["outcome"] == "applied"
    assert host.tracks == EXISTING


KEYS = list(range(60, 66))
LONG = {"low": 60, "high": 65, "duration": 4, "gap": 4}


def test_a_slow_attack_pad_sounds_on_every_key_and_reports_its_attack(tmp_path):
    slow = Preset("Glam Pad", db=-20.0, attack=1.5)
    (row,) = run(tmp_path, host_for(tmp_path, [slow]), [slow], scan=LONG)["items"]
    assert row["soundingKeys"] == KEYS
    assert 900 <= row["attackMs"] <= 1500


def test_a_long_retriggered_sound_sounds_on_every_key_and_the_result_does_not_vary(tmp_path):
    kick = Preset("Long Kick", db=-10.0, release=6.0)
    first, second = (
        run(tmp_path, host_for(tmp_path, [kick]), [kick], scan={"low": 36, "high": 47})["items"][0] for _ in range(2)
    )
    assert first["soundingKeys"] == list(range(36, 48))
    assert {k: first[k] for k in ("soundingKeys", "attackMs", "range")} == {
        k: second[k] for k in ("soundingKeys", "attackMs", "range")
    }


def test_a_sound_that_is_only_a_short_click_still_sounds_and_attacks_at_once(tmp_path):
    click = Preset("Click", db=-6.0, click=True)
    (row,) = run(tmp_path, host_for(tmp_path, [click]), [click], scan=LONG)["items"]
    assert row["soundingKeys"] == KEYS
    assert row["attackMs"] <= 10


def test_a_key_sounds_only_when_it_rises_the_margin_above_the_pre_roll_noise(tmp_path):
    noisy = Preset("Noisy", db=-20.0, noise_db=-40.0, sounds=frozenset({62}))
    (row,) = run(tmp_path, host_for(tmp_path, [noisy]), [noisy], scan=LONG)["items"]
    assert row["soundingKeys"] == [62]
    assert row["noiseFloorDb"] == pytest.approx(-40.0, abs=1.0)
    assert row["silent"] is False


def test_a_row_says_why_it_was_measured_the_way_it_was(tmp_path):
    presets = [DRUMS, LIAR]
    drums, liar = run(tmp_path, host_for(tmp_path, presets), presets)["items"]
    assert any("loudness is measured over the sweep" in w for w in drums["warnings"])
    assert any("not the requested file" in w for w in liar["warnings"])
    assert "warnings" not in run(tmp_path, host_for(tmp_path, [POLYMER_A]), [POLYMER_A])["items"][0]


def test_the_render_wall_time_of_a_resumed_run_counts_the_following_of_the_job(tmp_path, clock, monkeypatch):
    host = host_for(tmp_path, [POLYMER_A])
    host.follows, host.running = True, 10**9
    handle = run(tmp_path, host, [POLYMER_A])
    before = Manifest.load(Path(handle["folder"])).data["cost"]["renderWallSeconds"]
    ticks = iter(range(1000, 2000, 7))
    monkeypatch.setattr(execute, "time", type("Ticking", (), {"monotonic": staticmethod(lambda: next(ticks))}))
    host.running = 0
    result = resume(tmp_path, host, handle["runId"])
    assert result["cost"]["renderWallSeconds"] == pytest.approx(before + 7, abs=0.2)


def scanned(tmp_path, preset):
    (row,) = run(tmp_path, host_for(tmp_path, [preset]), [preset], scan=LONG)["items"]
    return row


def test_a_quiet_tone_over_a_digitally_silent_pre_roll_sounds(tmp_path):
    row = scanned(tmp_path, Preset("Quiet", db=-58.0))
    assert row["soundingKeys"] == KEYS
    assert row["noiseFloorDb"] == SCAN_SILENCE_DB


def test_true_digital_silence_does_not_sound(tmp_path):
    row = scanned(tmp_path, Preset("Mute", sounds=frozenset()))
    assert row["soundingKeys"] == []
    assert set(row["keyLevelsDb"].values()) == {None}


def test_a_noisy_pre_roll_still_sets_the_floor_plus_the_margin(tmp_path):
    row = scanned(tmp_path, Preset("Noisy", db=-20.0, noise_db=-40.0, sounds=frozenset({62})))
    assert row["noiseFloorDb"] == pytest.approx(-40.0, abs=1.0)
    assert row["soundingKeys"] == [62]
    assert row["keyLevelsDb"]["62"] > row["noiseFloorDb"] + SCAN_MARGIN_DB
    assert row["keyLevelsDb"]["61"] < row["noiseFloorDb"] + SCAN_MARGIN_DB


def test_key_levels_list_every_scanned_key_with_its_window_level(tmp_path):
    levels = scanned(tmp_path, Preset("Tone", db=-20.0, sounds=frozenset({61, 62})))["keyLevelsDb"]
    assert list(levels) == [str(k) for k in KEYS]
    assert all(levels[str(k)] == pytest.approx(-26.0, abs=1.0) for k in (61, 62))
    assert all(levels[str(k)] is None for k in (60, 63, 64, 65))


def test_a_second_resume_of_the_same_run_is_busy_and_deletes_nothing(tmp_path):
    host = host_for(tmp_path, [POLYMER_A])
    host.kill_before = ("tracks.delete", 1)
    run_id = killed(tmp_path, host, [POLYMER_A])
    host.kill_before = None
    folder = next((tmp_path / "cache").glob(f"*/{run_id}"))
    calls = len(host.calls)
    with cache.exclusive(folder, "later"), pytest.raises(BridgeError) as busy:
        resume(tmp_path, host, run_id)
    assert busy.value.error["reason"] == "busy"
    assert len(host.calls) == calls


def _cold_setup(tmp_path, monkeypatch, wait=0.0):
    monkeypatch.setattr(execute, "COLD_SAMPLE_WAIT_SECONDS", wait)
    pair = [
        Preset("Warm Vibes", device="Sampler", db=-18.0),
        Preset("Grand Piano", device="Sampler", db=-24.0, cold_silent_passes=1),
    ]
    return pair, host_for(tmp_path, pair)


def test_cold_multisample_preset_all_zero_on_first_render_recovers_on_retry(tmp_path, monkeypatch):
    pair, host = _cold_setup(tmp_path, monkeypatch, wait=0.01)
    result = run(tmp_path, host, pair)
    assert (result["outcome"], result["verification"]) == ("applied", "file_readback")
    assert len(host.exports) == 2
    assert [s["name"] for s in host.exports[0]["sources"]] == ["Audition 1", "Audition 2"]
    assert [s["name"] for s in host.exports[1]["sources"]] == ["Audition 2"]
    row_warm, row_cold = result["items"]
    assert (Path(row_warm["file"]).name, Path(row_cold["file"]).name) == ("stem-01.flac", "stem-02.flac")
    assert (row_warm["silent"], row_cold["silent"]) == (False, False)
    assert "warnings" not in row_warm
    assert execute.COLD_SAMPLE_RECOVERED in row_cold["warnings"]
    assert "matchedFile" in row_warm
    assert "matchedFile" in row_cold
    assert host.tracks == EXISTING
    assert result["cost"]["renders"] == 2


def test_cold_retry_failure_preserves_first_pass_stems_and_cleans_up(tmp_path, monkeypatch):
    pair, host = _cold_setup(tmp_path, monkeypatch)
    original_export = host.export_audio
    host.export_audio = lambda p: (
        (_ for _ in ()).throw(bridge_error("busy", "Render busy")) if len(host.exports) == 1 else original_export(p)
    )
    result = run(tmp_path, host, pair)
    assert (result["outcome"], result["verification"]) == ("applied", "file_readback")
    assert (result["items"][0]["silent"], result["items"][1]["silent"]) == (False, True)
    assert any("Cold-sample retry failed" in w for w in result["warnings"])
    assert host.tracks == EXISTING
    assert execute._is_all_zero(tmp_path / "missing.flac") is False


def test_cold_retry_that_returns_running_job_resumes_and_merges_first_pass_stems(tmp_path, monkeypatch, clock):
    pair, host = _cold_setup(tmp_path, monkeypatch)
    original_export = host.export_audio

    def slow_on_retry(params):
        if len(host.exports) == 1:
            host.follows = True
        return original_export(params)

    host.export_audio = slow_on_retry
    host.kill_before = ("jobs.get", 1)
    run_id = killed(tmp_path, host, pair)
    host.kill_before = None
    finished = resume(tmp_path, host, run_id)
    assert (finished["outcome"], finished["verification"]) == ("applied", "file_readback")
    assert [r["silent"] for r in finished["items"]] == [False, False]
    assert execute.COLD_SAMPLE_RECOVERED in finished["items"][1]["warnings"]
    assert host.tracks == EXISTING


def test_resume_cannot_clean_up_an_active_audition(tmp_path, monkeypatch):
    host = host_for(tmp_path, [POLYMER_A])
    build = execute.steps.build_item
    finish = execute.finish

    async def assert_locked(manifest):
        before = manifest.path.read_bytes()
        calls = len(host.calls)
        with pytest.raises(BridgeError) as busy:
            await execute.resume(host, {"directory": str(tmp_path / "cache"), "run": manifest.folder.name}, 5000)
        assert busy.value.reason == "busy"
        assert len(host.calls) == calls
        assert manifest.path.read_bytes() == before

    async def after_setup(client, manifest, index, setup):
        await build(client, manifest, index, setup)
        assert manifest.rows[index]["track"] in host.tracks
        await assert_locked(manifest)

    async def during_cleanup(client, manifest, started):
        await assert_locked(manifest)
        await finish(client, manifest, started)

    monkeypatch.setattr(execute.steps, "build_item", after_setup)
    monkeypatch.setattr(execute, "finish", during_cleanup)
    result = run(tmp_path, host, [POLYMER_A])
    assert result["outcome"] == "applied"
    assert host.methods().count("tracks.delete") == 1
    assert resume(tmp_path, host, result["runId"])["stored"] is True


def _write_stereo_flac(path: Path, left: np.ndarray, right: np.ndarray, rate: int = 48000) -> Path:
    sf.write(path, np.stack([left, right], axis=1), rate, subtype="PCM_24")
    return path


def test_opposite_polarity_stereo_preset_sounds_on_sweep_phrase_and_noise_floor(tmp_path):
    preset = Preset("Wide Out Of Phase", db=-12.0, noise_db=-40.0, sounds=frozenset({60, 62}))
    host = host_for(tmp_path, [preset])

    def render_opposite_polarity(params, signals):
        files = []
        for i, (source, signal) in enumerate(zip(params["sources"], signals, strict=True)):
            path = Path(params["directory"]) / f"{params['baseName']}-{i + 1:02d}.flac"
            _write_stereo_flac(path, signal, -signal)  # R = -L -> mid channel cancels identically to 0
            files.append({"source": source, "file": str(path)})
        return host.followed({"outcome": "applied", "files": files})

    host.rendered = render_opposite_polarity
    (row,) = run(tmp_path, host, [preset], scan={"low": 60, "high": 62, "duration": 1, "gap": 1})["items"]
    assert row["silent"] is False
    assert row["soundingKeys"] == [60, 62]
    assert row["noiseFloorDb"] == pytest.approx(-40.0, abs=1.5)
    assert row["keyLevelsDb"]["60"] > row["noiseFloorDb"] + SCAN_MARGIN_DB
    assert row["keyLevelsDb"]["61"] < row["noiseFloorDb"] + SCAN_MARGIN_DB
    assert row["loudness"]["truePeakDbtp"] is not None
    assert "attackMs" in row


def test_short_audible_phrase_under_400ms_is_not_classified_silent(tmp_path):
    # 0.5 beats at 120 BPM = 250 ms (< 400 ms BS.1770 block): LUFS is unavailable, yet the tone is clearly audible.
    rate = 48000
    pre_roll = np.zeros(int(2.0 * rate))
    t = np.arange(int(0.25 * rate)) / rate
    phrase = 0.5 * np.sin(2 * math.pi * 440.0 * t)
    tail = np.zeros(int(1.0 * rate))
    sig = np.concatenate([pre_roll, phrase, tail])
    wav = _write_stereo_flac(tmp_path / "short_phrase.flac", sig, -sig, rate=rate)

    line = plan.timeline(
        {"preRollBeats": 4.0, "phrase": [{"beat": 0, "pitch": 60, "velocity": 100, "duration": 0.5}], "scan": False},
        4.0,
        phrase_beats=0.5,
    )
    item = plan.item_plan(line, [])
    item_dict = {
        "phrase": item.phrase,
        "scan_span": item.scan_span,
        "windows": item.windows,
        "floor": item.floor,
        "end": item.end,
        "scan_duration": item.scan_duration,
    }
    reqs = measure.requests(item_dict, {"bpm": 120.0}, 1.0)
    envelopes = analyze_modes(str(wav), list(reqs), reqs)
    summary = measure.summarize(envelopes)
    assert summary["loudness"]["integratedLufs"] is None
    assert summary["loudness"]["truePeakDbtp"] == pytest.approx(-6.02, abs=0.2)
    assert summary["silent"] is False

    # Short audible phrase with a silent scan still prefers the phrase and stays non-silent.
    with_silent_scan = {
        **envelopes,
        measure.SCAN_LOUDNESS: {"integratedLufs": None, "truePeakDbtp": None, "loudnessRangeLu": None},
    }
    summary_with_scan = measure.summarize(with_silent_scan)
    assert summary_with_scan["loudnessSource"] == measure.PHRASE
    assert summary_with_scan["silent"] is False

    # Short muted phrase containing only the same -40 dB noise floor as the pre-roll remains silent.
    noise = 10 ** (-40.0 / 20) * np.random.default_rng(7).standard_normal(len(sig))
    noisy_wav = _write_stereo_flac(tmp_path / "noisy_short.flac", noise, -noise, rate=rate)
    noisy_envelopes = analyze_modes(str(noisy_wav), list(reqs), reqs)
    assert measure.summarize(noisy_envelopes)["silent"] is True

    # Synthetic fallback without PHRASE_LEFT/PHRASE_RIGHT still respects truePeakDbtp against the silence floor.
    assert (
        measure.summarize({measure.LOUDNESS: {"integratedLufs": None, "truePeakDbtp": -12.0, "loudnessRangeLu": None}})[
            "silent"
        ]
        is False
    )
    assert (
        measure.summarize({measure.LOUDNESS: {"integratedLufs": None, "truePeakDbtp": None, "loudnessRangeLu": None}})[
            "silent"
        ]
        is True
    )


def test_attack_ms_is_bounded_to_note_on_interval_and_excludes_post_note_gap(tmp_path):
    line = plan.timeline({"preRollBeats": 2.0, "scan": {"low": 60, "high": 61, "duration": 0.5, "gap": 1.5}}, 4.0)
    item = plan.item_plan(line, [])
    assert item.windows[0] == {"key": 60, "start": 2.0, "note_end": 2.5, "end": 4.0}
    assert item.windows[1] == {"key": 61, "start": 4.0, "note_end": 4.5, "end": 6.0}

    # At 120 BPM (0.5 s/beat):
    # - Key 60: note-on is [1.0s, 1.25s) (250 ms), gap is [1.25s, 2.0s).
    #   Plays immediate -20 dB tone during note-on AND a louder -6 dB burst in the gap at 1.6s..1.8s.
    # - Key 61: note-on is [2.0s, 2.25s) (250 ms), gap is [2.25s, 3.0s).
    #   Silent during note-on, audible -12 dB burst ONLY in the gap at 2.6s..2.8s.
    rate = 48000
    sig = np.zeros(int(4.0 * rate))
    t = np.arange(len(sig)) / rate
    tone_wave = np.sin(2 * math.pi * 440.0 * t)
    sig[int(1.0 * rate) : int(1.25 * rate)] = 10 ** (-20.0 / 20) * tone_wave[int(1.0 * rate) : int(1.25 * rate)]
    sig[int(1.6 * rate) : int(1.8 * rate)] = 10 ** (-6.0 / 20) * tone_wave[int(1.6 * rate) : int(1.8 * rate)]
    sig[int(2.6 * rate) : int(2.8 * rate)] = 10 ** (-12.0 / 20) * tone_wave[int(2.6 * rate) : int(2.8 * rate)]
    wav = _write_stereo_flac(tmp_path / "gap_attack.flac", sig, sig, rate=rate)

    plan_dict = {
        "phrase": item.phrase,
        "scan_span": item.scan_span,
        "windows": item.windows,
        "floor": item.floor,
        "end": item.end,
        "scan_duration": item.scan_duration,
    }
    reqs = measure.requests(plan_dict, {"bpm": 120.0}, 0.0)
    summary = measure.summarize(analyze_modes(str(wav), list(reqs), reqs))
    # Both keys sound across their full stride (including key 61 whose audio arrived in the gap).
    assert summary["soundingKeys"] == [60, 61]
    # Attack is measured strictly within note-on [0, 250 ms]: key 60 attacks immediately (0 ms), ignoring the -6 dB gap burst at 600 ms.
    assert summary["attackMs"] <= 20.0

    # Key sounding ONLY in the gap produces no spurious >duration attackMs and does not crash.
    gap_only_plan = {**plan_dict, "windows": [item.windows[1]], "scan_span": (4.0, 6.0)}
    gap_only_reqs = measure.requests(gap_only_plan, {"bpm": 120.0}, 0.0)
    gap_only = measure.summarize(analyze_modes(str(wav), list(gap_only_reqs), gap_only_reqs))
    assert gap_only["soundingKeys"] == [61]
    assert "attackMs" not in gap_only
    # Note-on windows containing only sub-threshold noise also return None instead of reporting 0 ms noise attack.
    assert measure.attack_ms([{"t": 0.0, "rmsDb": -40.0}, {"t": 0.01, "rmsDb": -40.0}], min_db=-34.0) is None

    # Legacy manifest windows without explicit note_end still fall back to scan_duration cleanly.
    legacy_plan = {
        **plan_dict,
        "windows": [{"key": w["key"], "start": w["start"], "end": w["end"]} for w in item.windows],
    }
    legacy_reqs = measure.requests(legacy_plan, {"bpm": 120.0}, 0.0)
    assert legacy_reqs[measure.ATTACK_LEFT]["sections"][0]["endBeat"] == 2.5

    # Slow swell lasting past note-off is bounded by note duration (<= 2000 ms for 4 beats at 120 BPM).
    slow = Preset("Very Slow Pad", db=-20.0, attack=3.5, drone=True)
    (row,) = run(tmp_path, host_for(tmp_path, [slow]), [slow], scan=LONG)["items"]
    assert row["soundingKeys"] == KEYS
    assert row["attackMs"] <= 2000.0

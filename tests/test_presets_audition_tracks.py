"""presets.audition of the project's own tracks, blind runs, a phrase taken from a clip and the automatic tail."""

import json
from pathlib import Path
from typing import Any

import audition_support as fake
import pytest
import soundfile as sf
from audition_support import PHRASE, AuditionHost, Original, Preset

from bitwig_agent.presets_audition import plan, steps
from bitwig_agent.presets_audition.manifest import Manifest
from bitwig_agent.protocol import validate_call
from bitwig_agent.protocol.presets import TAIL_CEILING_BEATS

pytestmark = pytest.mark.usefixtures("in_process_pool")

POLYMER_A = Preset("Warm A", db=-14.0)
POLYMER_B = Preset("Warm B", db=-20.0)
LEAD = Original(
    "Lead",
    Preset("Lead Sound", db=-16.0),
    clips=3,
    lanes=({"name": "Cutoff", "count": 4, "clips": 1}, {"name": "Level", "count": 1}),
)
WRITES = {"clips.delete", "clips.insert", "automation.points.set", "tracks.delete"}


def audition(tmp_path, originals=(LEAD,), presets=(POLYMER_A,), **args):
    host = AuditionHost(tmp_path, [*presets, *(o.preset for o in originals)])
    refs = [host.add_original(o) for o in originals]
    before = list(host.tracks)
    return host, refs, before, lambda items, **more: fake.run(tmp_path, host, items, **{**args, **more})


def test_a_track_is_auditioned_as_its_copy_beside_the_presets_and_only_the_copy_goes(tmp_path):
    host, (lead,), before, play = audition(tmp_path)
    result = play([POLYMER_A, {"track": lead}])
    preset, track = result["items"]
    assert result["outcome"] == "applied"
    assert track["requested"] == {"track": lead}
    assert track["track"]["name"] == "Lead 2"
    assert track["source"] == lead
    assert "identity" not in track
    assert track["device"]["name"] == "Polymer"
    assert track["loudness"]["integratedLufs"] is not None
    assert host.tracks == before
    (export,) = host.exports
    assert [s["name"] for s in export["sources"]] == ["Audition 1", "Lead 2"]
    assert (result["original"]["equal"], result["original"]["trackIdsEqual"]) == (True, True)
    assert len(result["cleanup"]["deleted"]) == 2
    assert preset["identity"] == "confirmed"


def test_no_write_names_the_original_and_every_clip_of_the_copy_is_deleted(tmp_path):
    host, (lead,), _, play = audition(tmp_path)
    track = play([{"track": lead}])["items"][0]
    copy = track["track"]["id"]
    for method, params in host.calls:
        if method in WRITES:
            assert steps.track_ids(params) <= {copy}, method
    assert [c["track"]["id"] for c in host.deleted_clips] == [copy] * 3
    assert host.copies[copy]["clips"] == []
    assert ("arranger.list", {"target": track["track"]}) in host.calls
    assert not any(m.startswith("launcher.") for m in host.methods())
    assert host.notes[copy][-1]["pitch"] == 47


def test_a_write_that_would_name_the_original_ends_its_row_before_it_is_sent(tmp_path, monkeypatch):
    host, (lead,), before, play = audition(tmp_path)
    original = host.arranger_list

    def foreign(params):
        listed = original(params)
        if params.get("target") is None:
            return listed
        return {**listed, "clips": [{"ref": {"kind": "clip", "track": lead, "lane": "main", "start": 0, "name": "C"}}]}

    monkeypatch.setattr(host, "arranger_list", foreign)
    row = play([{"track": lead}])["items"][0]
    assert (row["outcome"], row["reason"], row["step"]) == ("not_applied", "side_effect", "clips.delete")
    assert host.deleted_clips == []
    assert host.tracks == before


def test_automation_is_cleared_by_default_and_the_row_says_what_still_moves(tmp_path):
    stuck = Original("Stuck", Preset("Stuck Sound"), lanes=({"name": "Filter in chain", "count": 9, "unmapped": True},))
    host, (lead, other), _, play = audition(tmp_path, originals=(LEAD, stuck))
    first, second = play([{"track": lead}, {"track": other}])["items"]
    assert first["automation"] == {"mode": "static", "kept": []}
    assert [t["id"] for t in host.cleared_lanes] == ["Cutoff"]
    assert second["automation"] == {"mode": "static", "kept": ["Filter in chain"]}
    assert any("Filter in chain" in w for w in second["warnings"])
    assert "warnings" not in first


def test_automation_keep_leaves_every_lane(tmp_path):
    host, (lead,), _, play = audition(tmp_path)
    row = play([{"track": lead}], automation="keep")["items"][0]
    assert row["automation"] == {"mode": "keep"}
    assert host.cleared_lanes == []
    assert "automation.lanes.list" not in host.methods()


def test_a_track_with_an_active_send_is_refused_before_anything_is_written(tmp_path):
    reverb = {"name": "Reverb", "display": "-6.0 dB", "enabled": True}
    off = {"name": "Delay", "display": "-Inf dB", "enabled": True}
    sending = Original("Sends", Preset("Sends Sound"), sends=(reverb, off))
    quiet = Original("Quiet", Preset("Quiet Sound"), sends=(off, {**reverb, "enabled": False}))
    host, (sends, silent), before, play = audition(tmp_path, originals=(sending, quiet))
    refused, served = play([{"track": sends}, {"track": silent}])["items"]
    assert (refused["outcome"], refused["reason"]) == ("not_applied", "sends_not_supported")
    assert "Reverb (-6.0 dB)" in refused["message"]
    assert "Delay" not in refused["message"]
    assert "track" not in refused
    assert served["outcome"] == "applied"
    assert len(host.copies) == 1
    assert host.tracks == before


def test_sends_that_tracks_list_did_not_observe_are_read_with_tracks_get(tmp_path):
    reverb = {"name": "Reverb", "display": "-6.0 dB", "enabled": True}
    host, (lead,), _, play = audition(tmp_path, originals=(Original("Sends", Preset("S"), sends=(reverb,)),))
    listed = host.tracks_list

    def unobserved(params):
        return {**listed(params), "tracks": [{**t, "sends": None} for t in listed(params)["tracks"]]}

    host.tracks_list = unobserved
    row = play([{"track": lead}])["items"][0]
    assert row["reason"] == "sends_not_supported"
    assert "tracks.get" in host.methods()


@pytest.mark.parametrize(
    "original",
    [
        Original("Bus", Preset("B"), type="Group", is_group=True),
        Original("Loop", Preset("L"), type="Audio"),
        Original("Verb", Preset("V"), type="Effect"),
    ],
)
def test_a_track_that_cannot_play_notes_is_refused_without_a_copy(tmp_path, original):
    host, (ref,), before, play = audition(tmp_path, originals=(original,))
    refused, served = play([{"track": ref}, POLYMER_A])["items"]
    assert (refused["outcome"], refused["reason"]) == ("not_applied", "not_instrument")
    assert served["outcome"] == "applied"
    assert "tracks.duplicate" not in host.methods()
    assert host.tracks == before


def test_a_duplicate_bitwig_refuses_ends_only_its_row(tmp_path):
    refuses = Original("Odd", Preset("Odd Sound"), refuses_duplicate=True)
    host, (odd,), before, play = audition(tmp_path, originals=(refuses,))
    refused, served = play([{"track": odd}, POLYMER_A])["items"]
    assert (refused["reason"], refused["step"]) == ("unsupported_scope", "tracks.duplicate")
    assert served["outcome"] == "applied"
    assert host.tracks == before


def test_a_refused_write_of_a_preset_ends_only_its_row_and_an_unobserved_one_stops_the_run(tmp_path):
    host = fake.host_for(tmp_path, [POLYMER_A, POLYMER_B])
    host.refused_inserts = {"Warm A"}
    first, second = fake.run(tmp_path, host, [POLYMER_A, POLYMER_B])["items"]
    assert (first["outcome"], first["reason"], first["step"]) == ("not_applied", "invalid_file", "devices.insert")
    assert second["outcome"] == "applied"


def test_a_duplicate_that_ends_unknown_is_a_leftover_never_retried_and_stops_the_run(tmp_path):
    host, (lead,), _, play = audition(tmp_path)
    host.unknown_duplicate = True
    result = play([POLYMER_A, {"track": lead}, POLYMER_A])
    assert result["outcome"] == "unknown"
    assert [r["outcome"] for r in result["items"]] == ["not_applied", "unknown", "not_applied"]
    assert result["cleanup"]["leftovers"] == [
        {"item": 1, "step": "tracks.duplicate", "reason": "not_observed", "next": "tracks.list"}
    ]
    assert host.exports == []
    assert host.methods().count("tracks.duplicate") == 1


def test_a_duplicate_whose_answer_was_never_seen_is_pending_unknown_and_not_done_again(tmp_path):
    host, (lead,), _, _ = audition(tmp_path, presets=())
    host.kill_after = ("tracks.duplicate", 1)
    run_id = fake.killed(tmp_path, host, [{"track": lead}])
    (folder,) = (tmp_path / "cache").glob("*/*")
    assert Manifest.load(folder).rows[0]["pending"] == "tracks.duplicate"
    host.kill_after = None
    before = list(host.methods())
    result = fake.resume(tmp_path, host, run_id)
    assert result["cleanup"]["leftovers"][0]["step"] == "tracks.duplicate"
    assert host.methods() == before


def test_a_copy_whose_ref_was_saved_is_deleted_when_the_run_is_resumed(tmp_path):
    host, (lead,), before, _ = audition(tmp_path, presets=())
    host.kill_before = ("devices.list", 1)
    run_id = fake.killed(tmp_path, host, [{"track": lead}])
    host.kill_before = None
    result = fake.resume(tmp_path, host, run_id)
    assert result["reason"] == "interrupted"
    assert host.tracks == before


def test_what_feeds_the_copy_from_another_track_and_the_state_of_the_track_are_warned(tmp_path):
    busy = Original(
        "Busy",
        Preset("Busy Sound"),
        mute=True,
        note_effects=("Arpeggiator",),
        input_kind="post_fader",
        sidechain="pre_fader",
    )
    _host, (ref,), _, play = audition(tmp_path, originals=(busy,))
    warnings = play([{"track": ref}])["items"][0]["warnings"]
    joined = " ".join(warnings)
    for word in ("muted", "Arpeggiator", "input from Other Track", "listens to Kick"):
        assert word in joined


def test_a_drum_machine_track_is_swept_on_its_pads(tmp_path):
    kit = Original("Kit", Preset("Kit Sound", device="Drum Machine", sounds=frozenset({36, 37}), pads=(36, 37)))
    _host, (ref,), _, play = audition(tmp_path, originals=(kit,))
    row = play([{"track": ref}])["items"][0]
    assert (row["scanSource"], row["soundingKeys"]) == ("pads", [36, 37])


def test_a_track_may_be_given_once_and_next_to_presets():
    ref = {"kind": "track", "id": "00000000-0000-4000-8000-000000000001", "name": "Lead"}
    with pytest.raises(ValueError, match="once"):
        validate_call("presets.audition", {"items": [{"track": ref}, {"track": ref}]})
    validate_call("presets.audition", {"items": [{"track": ref}, {"insert": fake.file_insert("x")}]})


def phrase_clip(tmp_path, notes, **more):
    host, (lead,), _, play = audition(tmp_path)
    ref = {"kind": "clip", "track": lead, "lane": "main", "start": 0, "name": "Phrase"}
    host.clip_notes["Phrase"] = {"notes": notes, "loop": {"start": 0, "length": 8}, "exact": True, **more}
    return host, ref, play


def test_a_phrase_taken_from_a_clip_plays_its_notes_and_its_loop_length(tmp_path):
    notes: list[dict[str, Any]] = [
        {"beat": 0, "pitch": 60, "velocity": 90, "duration": 1, "timbre": 0.4, "channel": 2},
        {"beat": 1, "pitch": 64, "velocity": 90, "duration": 1},
    ]
    host, ref, play = phrase_clip(tmp_path, notes)
    result = play([POLYMER_A], phrase=ref)
    assert result["items"][0]["outcome"] == "applied"
    played = host.notes[result["items"][0]["track"]["id"]]
    assert played[0] == {**notes[0], "beat": 4.0}
    assert played[2]["beat"] == 4.0 + 8.0
    assert "warnings" not in result
    inline = AuditionHost(tmp_path / "other", [POLYMER_A])
    again = fake.run(tmp_path / "other", inline, [POLYMER_A], phrase=notes)
    assert inline.notes[again["items"][0]["track"]["id"]][:2] == played[:2]


def test_a_clip_read_without_expressions_and_with_rolled_operators_is_warned(tmp_path):
    notes = [{"beat": 0, "pitch": 60, "velocity": 90, "duration": 1, "chance": 0.5}]
    _, ref, play = phrase_clip(tmp_path, notes, exact=False, unreadFields=["timbre"], complete=False)
    warnings = play([POLYMER_A], phrase=ref)["warnings"]
    assert len(warnings) == 3
    assert "timbre were not read" in warnings[0]
    assert "chance" in warnings[2]


def test_a_clip_phrase_loop_start_is_cut_and_rebased_and_an_empty_clip_is_refused(tmp_path):
    notes = [{"beat": b, "pitch": 60, "velocity": 90, "duration": 1} for b in (0, 2, 5)]
    host, ref, play = phrase_clip(tmp_path, notes, loop={"start": 2, "length": 2})
    result = play([POLYMER_A], phrase=ref)
    assert [n["beat"] for n in host.notes[result["items"][0]["track"]["id"]]][:1] == [4.0]
    host.clip_notes["Phrase"]["notes"] = []
    with pytest.raises(Exception, match="no notes"):
        play([POLYMER_A], phrase=ref)


def test_a_blind_run_names_nothing_until_it_is_revealed(tmp_path):
    host, (lead,), before, play = audition(tmp_path, presets=(POLYMER_A, POLYMER_B))
    result = play([POLYMER_A, {"track": lead}, POLYMER_B], blind=True)
    shown = json.dumps(result)
    for word in ("Warm", "Lead", "Audition 1", lead["id"], "requested", "presetName", "manifest.json", "source"):
        assert word not in shown, word
    labels = [r["label"] for r in result["items"]]
    assert labels == [1, 2, 3]
    assert [Path(r["file"]).name for r in result["items"]] == ["01.flac", "02.flac", "03.flac"]
    assert all(Path(r["matchedFile"]).name.endswith("-matched.flac") for r in result["items"])
    assert result["blind"] is True
    key = json.loads((Path(result["key"])).read_text(encoding="utf-8"))
    assert sorted(k["index"] for k in key.values()) == [0, 1, 2]
    assert sum("track" in v["requested"] for v in key.values()) == 1
    assert {v["track"]["name"] for v in key.values()} == {"Audition 1", "Audition 3", "Lead 2"}
    export_names = [s["name"] for s in host.exports[0]["sources"]]
    assert sorted(export_names) == ["Audition 1", "Audition 3", "Lead 2"]
    assert host.tracks == before


def test_reveal_names_every_label_in_one_call_and_only_on_a_blind_run(tmp_path):
    host, (lead,), _, play = audition(tmp_path)
    shown = play([POLYMER_A, {"track": lead}], blind=True)
    run_id = Path(shown["folder"]).name
    deletes = host.methods().count("tracks.delete")
    revealed = fake.resume(tmp_path, host, run_id, reveal=True)
    by_label = {r["label"]: r for r in revealed["items"]}
    key = json.loads(Path(revealed["key"]).read_text(encoding="utf-8"))
    for label, row in by_label.items():
        assert key[f"{label:02d}"]["index"] == row["index"]
        assert row["requested"] in ({"track": lead}, fake.rows([POLYMER_A])[0])
    assert revealed["blind"] is True
    assert host.methods().count("tracks.delete") == deletes
    assert host.methods().count("export.audio") == 1
    again = fake.resume(tmp_path, host, run_id)
    assert "requested" not in again["items"][0]
    plain_host = fake.host_for(tmp_path / "p", [POLYMER_A])
    plain = fake.run(tmp_path / "p", plain_host, [POLYMER_A])
    with pytest.raises(Exception, match="not blind"):
        fake.resume(tmp_path / "p", plain_host, Path(plain["folder"]).name, reveal=True)


def test_blind_labels_depend_on_the_run_and_not_on_the_order_of_the_items(tmp_path):
    from bitwig_agent.presets_audition import blind  # noqa: PLC0415

    assert blind.labels("20261212T000000000000Z-0123abcd", 6) == blind.labels("20261212T000000000000Z-0123abcd", 6)
    assert sorted(blind.labels("20261212T000000000000Z-0123abcd", 6)) == [1, 2, 3, 4, 5, 6]
    assert any(blind.labels(f"20261212T000000000000Z-{i:08x}", 6) != [1, 2, 3, 4, 5, 6] for i in range(8))


def test_blind_requires_run_for_reveal_in_the_schema():
    with pytest.raises(ValueError, match="reveal needs run"):
        validate_call("presets.audition", {"items": fake.rows([POLYMER_A]), "reveal": True})
    validate_call("presets.audition", {"run": "20261212T000000000000Z-0123abcd", "reveal": True})


LONG = Preset("Long Release", db=-14.0, release=1.0)


def test_each_stem_is_cut_where_its_release_fell_to_the_noise_floor(tmp_path):
    host = fake.host_for(tmp_path, [LONG, POLYMER_A])
    result = fake.run(tmp_path, host, [LONG, POLYMER_A])
    long, short = result["items"]
    assert long["tailCut"] is False
    assert 4 < long["releaseSeconds"] < 14
    assert short["releaseSeconds"] == 0
    raw = sf.info(next((Path(result["folder"]) / "render").glob("stem-01.flac")))
    assert sf.info(long["file"]).duration == pytest.approx(long["fileSeconds"], abs=0.01)
    assert sf.info(long["file"]).duration < raw.duration
    assert sf.info(short["file"]).duration < sf.info(long["file"]).duration
    assert sf.info(long["matchedFile"]).duration == pytest.approx(sf.info(long["file"]).duration, abs=0.01)
    assert "warnings" not in long
    assert host.exports[0]["end"] - host.exports[0]["start"] > TAIL_CEILING_BEATS


def test_a_release_that_outlasts_the_tail_is_cut_and_the_warning_names_the_beats(tmp_path):
    host = fake.host_for(tmp_path, [LONG])
    row = fake.run(tmp_path, host, [LONG], tailBeats=4)["items"][0]
    assert row["tailCut"] is True
    assert "raise tailBeats above 4" in row["warnings"][0]


def test_tail_beats_zero_renders_no_tail_and_keeps_the_whole_file(tmp_path):
    host = fake.host_for(tmp_path, [POLYMER_A])
    row = fake.run(tmp_path, host, [POLYMER_A], tailBeats=0)["items"][0]
    assert "releaseSeconds" not in row
    assert "tailCut" not in row


def test_an_item_can_start_its_clip_later_so_a_segment_of_its_own_stays_possible():
    line = plan.timeline({"phrase": PHRASE, "scan": {"low": 60, "high": 61}}, 4.0)
    base, later = plan.item_plan(line, []), plan.item_plan(line, [], origin=100.0)
    assert plan.clip_request({"id": "t"}, later)["to"]["start"] == 100.0
    assert later.notes == base.notes
    assert base.phrase is not None
    assert later.phrase == (base.phrase[0] + 100.0, base.phrase[1] + 100.0)
    assert later.end == base.end + 100.0
    assert later.windows[0]["start"] == base.windows[0]["start"] + 100.0

"""presets.audition of the project's own tracks, blind runs, a phrase taken from a clip and the automatic tail."""

import json
from pathlib import Path
from typing import Any

import audition_support as fake
import pytest
import soundfile as sf
from audition_support import PHRASE, AuditionHost, Original, Preset

from bitwig_agent.presets_audition import measure, plan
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
    lanes=({"name": "Cutoff", "count": 4, "attached": 2}, {"name": "Level", "count": 1}),
)
WRITES = {"clips.delete", "clips.insert", "automation.points.set", "tracks.delete"}


def named_tracks(value):
    """Every track id a request names."""
    if isinstance(value, dict):
        own = {value["id"]} if value.get("kind") == "track" else set()
        return own.union(*(named_tracks(v) for v in value.values()))
    if isinstance(value, list):
        return set().union(*(named_tracks(v) for v in value))
    return set()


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
            assert named_tracks(params) <= {copy}, method
    assert [c["track"]["id"] for c in host.deleted_clips] == [copy] * 3
    assert host.copies[copy]["clips"] == []
    assert ("arranger.list", {"target": track["track"]}) in host.calls
    assert [p["target"]["id"] for m, p in host.calls if m.startswith("launcher.")] == [lead["id"]]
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


def test_a_track_whose_sends_were_not_fully_observed_is_refused_not_assumed_to_have_none(tmp_path):
    unseen = Original("Unseen", Preset("Unseen Sound"), sends_observed=False)
    host, (ref,), before, play = audition(tmp_path, originals=(unseen,))
    row = play([{"track": ref}])["items"][0]
    assert (row["outcome"], row["reason"]) == ("not_applied", "sends_not_supported")
    assert "not fully observed" in row["message"]
    assert "tracks.duplicate" not in host.methods()
    assert host.tracks == before


@pytest.mark.parametrize(
    "original",
    [
        Original("Bus", Preset("B"), type="Group", is_group=True),
        Original("Loop", Preset("L"), type="Audio"),
        Original("Verb", Preset("V"), type="Effect"),
        Original("Mixed", Preset("M"), type="Hybrid"),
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
        {"item": 1, "step": "tracks.duplicate", "reason": "not_observed", "next": "tracks.list"},
        {"track": result["tracks"][0], "reason": "not_observed", "next": "tracks.list"},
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


def test_a_track_without_an_instrument_or_with_a_queued_launcher_clip_is_refused_before_any_write(tmp_path):
    bare = Original("Bare", Preset("Bare Sound"), no_instrument=True)
    waiting = Original("Waiting", Preset("Waiting Sound"), queued=True)
    host, (empty, queued), before, play = audition(tmp_path, originals=(bare, waiting))
    first, second = play([{"track": empty}, {"track": queued}, POLYMER_A])["items"][:2]
    assert (first["reason"], second["reason"]) == ("not_instrument", "unsafe_state")
    assert "launcher.returnToArrangement" in second["message"]
    assert "tracks.duplicate" not in host.methods()
    assert host.tracks == before


def test_a_lane_that_still_holds_an_automation_clip_refuses_the_row_and_writes_no_lane(tmp_path):
    held = Original("Held", Preset("Held Sound"), lanes=({"name": "Cutoff", "count": 4, "clips": 1},))
    host, (ref,), before, play = audition(tmp_path, originals=(held,))
    row = play([{"track": ref}])["items"][0]
    assert (row["outcome"], row["reason"], row["step"]) == ("not_applied", "unsupported_scope", "automation.points.set")
    assert "Cutoff" in row["message"]
    assert "automation.points.set" not in host.methods()
    assert host.tracks == before


def test_an_automation_write_Bitwig_refuses_ends_its_row_and_one_it_did_not_observe_stops_the_run(tmp_path):
    host, (lead,), before, play = audition(tmp_path)
    host.refuse_automation = True
    refused, served = play([{"track": lead}, POLYMER_A])["items"]
    assert (refused["reason"], refused["step"]) == ("overlap", "automation.points.set")
    assert served["outcome"] == "applied"
    assert host.tracks == before
    host.refuse_automation = False
    host.automation_points_set = lambda params: {"outcome": "unknown", "reason": "not_observed"}
    result = play([{"track": lead}, POLYMER_A])
    assert result["outcome"] == "unknown"
    assert [r["outcome"] for r in result["items"]] == ["unknown", "not_applied"]
    assert "message" in result["items"][0]
    assert host.exports == [host.exports[0]]
    assert len(host.tracks) == len(before) + 1


def test_an_unknown_without_a_message_still_ends_every_path_with_text(tmp_path):
    host, _, _, play = audition(tmp_path)
    host.unknown_insert_device = {"Warm A"}
    result = play([POLYMER_A])
    assert result["outcome"] == "unknown"
    assert result["items"][0]["message"]


def test_the_manifest_never_holds_a_new_track_without_its_ref_or_a_pending_write(tmp_path, monkeypatch):
    host, (lead,), before, play = audition(tmp_path)
    ids = {t["id"] for t in before}
    seen = []
    save = Manifest.save

    def checked(self):
        made = {t["id"] for t in host.tracks} - ids
        recorded = {r["track"]["id"] for r in self.rows if "track" in r}
        seen.append((made <= recorded) or any("pending" in r for r in self.rows))
        save(self)

    monkeypatch.setattr(Manifest, "save", checked)
    play([POLYMER_A, {"track": lead}])
    assert seen
    assert all(seen)


def test_a_run_killed_after_the_copy_is_saved_deletes_it_when_resumed(tmp_path):
    host, (lead,), before, _ = audition(tmp_path, presets=())
    host.kill_before = ("arranger.list", 1)
    run_id = fake.killed(tmp_path, host, [{"track": lead}])
    (folder,) = (tmp_path / "cache").glob("*/*")
    (row,) = Manifest.load(folder).rows
    assert "pending" not in row
    assert row["track"]["name"] == "Lead 2"
    host.kill_before = None
    assert fake.resume(tmp_path, host, run_id)["reason"] == "interrupted"
    assert host.tracks == before


def test_export_warnings_come_through_and_a_blind_run_shows_them_by_item_tag(tmp_path):
    host, (lead,), _, play = audition(tmp_path)
    host.export_warnings = ["{track} is playing a launcher clip, which overrides the arranger."]
    plain = play([{"track": lead}])
    assert "is playing a launcher clip" in plain["warnings"][0]
    assert plain["items"][0]["track"]["id"] in plain["warnings"][0]
    host2, (lead2,), _, play2 = audition(tmp_path / "b")
    host2.export_warnings = ["{track} is playing a launcher clip, which overrides the arranger."]
    blind = play2([{"track": lead2}], blind=True)
    assert blind["warnings"] == ["item 01 is playing a launcher clip, which overrides the arranger."]


def test_an_item_has_insert_or_track_never_both_or_neither():
    ref = {"kind": "track", "id": "00000000-0000-4000-8000-000000000001", "name": "Lead"}
    for item in ({"insert": fake.file_insert("x"), "track": ref}, {"name": "nothing"}, {}):
        with pytest.raises(ValueError, match=r"insert|track"):
            validate_call("presets.audition", {"items": [item]})


SECRETS = (
    "Warm",
    "Lead",
    "Audition ",
    "Sends",
    "Reverb",
    "Bus",
    "/presets/",
    "Hidden Name",
    "requested",
    "presetName",
)
LIAR = Preset("Warm B", db=-20.0, shows_as="Hidden Name")


def assert_blind(result, host):
    """No name, preset, track or ref of the run in a blind result, however it ended."""
    shown = json.dumps(result)
    ids = set().union(*(named_tracks(params) for _, params in host.calls))
    for word in (*SECRETS, *ids):
        assert word not in shown, word
    return result


def stage(tmp_path, **more):
    sending = Original(
        "Sends", Preset("Sends Sound"), sends=({"name": "Reverb", "display": "-6.0 dB", "enabled": True},)
    )
    group = Original("Bus", Preset("Bus Sound"), type="Group", is_group=True)
    host, (lead, sends, bus), _, play = audition(tmp_path, originals=(LEAD, sending, group), presets=(POLYMER_A, LIAR))
    return host, (lead, sends, bus), lambda items, **extra: play(items, blind=True, **{**more, **extra})


def test_a_blind_result_names_nothing_however_the_run_ended(tmp_path, clock):
    host, (lead, sends, bus), play = stage(tmp_path)
    mixed = [POLYMER_A, {"track": lead}, {"track": sends}, {"track": bus}, LIAR]
    assert_blind(play(mixed), host)
    host.export_warnings = ["{track}, Warm A, Hidden Name and /presets/Warm B.bwpreset were rendered."]
    assert_blind(play(mixed), host)
    host.export_warnings = []
    host.export_answer = {"outcome": "not_applied", "reason": "busy", "message": "A render runs for Lead 2 and Warm A."}
    assert_blind(play(mixed), host)
    host.export_answer = {"outcome": "unknown", "reason": "not_observed", "message": "Nothing seen for Audition 1."}
    assert_blind(play(mixed), host)
    host.export_answer = None
    host.unknown_delete = {"Lead 2", "Audition 1", "Audition 5"}
    unknown = assert_blind(play(mixed), host)["cleanup"]["unknown"]
    assert len(unknown) == 3
    assert [e["item"] for e in unknown] == sorted(e["item"] for e in unknown)
    host.unknown_delete = set()
    host.refused_delete = {"Lead 2"}
    host.not_applied_delete = {"Audition 1"}
    refused = assert_blind(play(mixed), host)

    assert refused["outcome"] == "unknown"
    assert refused["next"].startswith("Inspect with tracks.list; still to look for: items ")
    host.refused_delete = host.not_applied_delete = set()
    assert_blind(play(mixed, keep=True), host)
    host.unknown_duplicate = True
    assert_blind(play(mixed), host)
    host.unknown_duplicate = False
    host.follows, host.running = True, 10**9
    handle = assert_blind(play([POLYMER_A, {"track": lead}]), host)
    assert handle["job"]["state"] == "running"
    assert_blind(fake.resume(tmp_path, host, handle["runId"]), host)
    host.running = 1
    assert_blind(fake.resume(tmp_path, host, handle["runId"]), host)
    assert_blind(fake.resume(tmp_path, host, handle["runId"], limit=1), host)


def test_a_blind_run_killed_while_a_write_was_pending_is_concealed_when_resumed(tmp_path):
    host, (lead, _, _), _ = stage(tmp_path)
    host.kill_after = ("tracks.duplicate", 1)
    run_id = fake.killed(tmp_path, host, [{"track": lead}], blind=True)
    host.kill_after = None
    result = assert_blind(fake.resume(tmp_path, host, run_id), host)
    assert result["cleanup"]["leftovers"] == [{"item": 1, "reason": "not_observed", "next": "tracks.list"}]


def test_a_clip_phrase_is_cut_at_the_loop_end_and_keeps_the_exact_loop_length(tmp_path):
    notes = [
        {"beat": 0, "pitch": 60, "velocity": 90, "duration": 1},
        {"beat": 5, "pitch": 62, "velocity": 90, "duration": 4},
    ]
    host, ref, play = phrase_clip(tmp_path, notes, loop={"start": 0, "length": 6})
    track = play([POLYMER_A], phrase=ref)["items"][0]["track"]["id"]
    played = host.notes[track]
    assert played[1]["duration"] == 1
    assert played[2]["beat"] == 4.0 + 6.0


def test_unread_fields_of_an_exact_read_are_named_in_the_warning(tmp_path):
    notes = [{"beat": 0, "pitch": 60, "velocity": 90, "duration": 1}]
    _, ref, play = phrase_clip(tmp_path, notes, unreadFields=["timbre", "pressure"])
    (warning,) = play([POLYMER_A], phrase=ref)["warnings"]
    assert "timbre, pressure" in warning


def test_a_release_only_one_channel_rings_in_is_still_found(tmp_path):
    host = fake.host_for(tmp_path, [LONG])
    rendered = host.rendered

    def anti_phase(params, signals):
        done = rendered(params, signals)
        for entry in done["files"]:
            data, rate = sf.read(entry["file"], always_2d=True)
            data[int(host.last_note_end * rate) :, 1] *= -1
            sf.write(entry["file"], data, rate, subtype="PCM_24")
        return done

    host.rendered = anti_phase
    export = host.export_audio

    def noting(params):
        notes = host.notes[params["sources"][0]["id"]]
        host.last_note_end = (notes[-1]["beat"] + 1) * 0.5
        return export(params)

    host.export_audio = noting
    row = fake.run(tmp_path, host, [LONG])["items"][0]
    assert 4 < row["releaseSeconds"] < 14
    assert row["tailCut"] is False


def test_a_ringing_partial_last_window_ends_the_stem_at_the_file_end_and_is_a_cut_tail():
    def channel(levels):
        return {
            "windowSeconds": 0.1,
            "endSeconds": 1.35,
            "windows": [{"t": round(1.0 + i * 0.1, 3), "rmsDb": level} for i, level in enumerate(levels)],
        }

    found = {
        measure.TAIL_LEFT: channel([-30.0, -60.0, None, -95.0]),
        measure.TAIL_RIGHT: channel([-90.0, -40.0, -50.0, -20.0]),
    }
    assert measure.release(found) == {"releaseSeconds": 0.35, "fileSeconds": 1.35, "tailCut": True}


def test_a_blind_warning_that_names_a_preset_its_file_or_a_track_is_rewritten_by_item_tag(tmp_path):
    host, (lead, _, _), play = stage(tmp_path)
    host.export_warnings = ["{track}, Warm B, Hidden Name and /presets/Warm B.bwpreset were rendered."]
    result = assert_blind(play([{"track": lead}, LIAR]), host)
    (warning,) = result["warnings"]
    tags = {"item 01", "item 02"}
    assert set(warning.replace(" were rendered.", "").replace(" and ", ", ").split(", ")) <= tags


def test_a_track_with_sends_beyond_the_window_or_an_enabled_send_without_a_display_is_refused(tmp_path):
    reverb = {"name": "Reverb", "display": "-6.0 dB", "enabled": True}
    beyond = Original("Beyond", Preset("B"), sends=(), sends_window=False)
    blank = Original("Blank", Preset("K"), sends=({**reverb, "hide_display": True},))
    off = Original("Off", Preset("O"), sends=({**reverb, "enabled": False, "hide_display": True},))
    host, (a, b, c), _, play = audition(tmp_path, originals=(beyond, blank, off))
    first, second, third = play([{"track": a}, {"track": b}, {"track": c}])["items"]
    assert (first["reason"], second["reason"]) == ("sends_not_supported", "sends_not_supported")
    assert "not fully observed" in first["message"]
    assert "not fully observed" in second["message"]
    assert third["outcome"] == "applied"
    assert host.methods().count("tracks.duplicate") == 1


def test_automation_clips_on_a_lane_that_cannot_be_addressed_refuse_the_row_before_any_write(tmp_path):
    chain = Original("Chain", Preset("C"), lanes=({"name": "Filter", "count": 2, "unmapped": True, "clips": 1},))
    host, (ref,), before, play = audition(tmp_path, originals=(chain,))
    row = play([{"track": ref}])["items"][0]
    assert (row["reason"], row["step"]) == ("unsupported_scope", "automation.points.set")
    assert "Filter" in row["message"]
    assert "automation.points.set" not in host.methods()
    assert host.tracks == before


def saved_state(host, rows, unknown):
    """What a saved manifest must hold: every write that was answered is in a row, unless a write is pending."""
    cleared = [r.get("cleared", {}) for r in rows]
    return any("pending" in r for r in rows) or (
        len(host.deleted_clips) <= sum(c.get("clips", 0) for c in cleared)
        and len(host.cleared_lanes) <= sum(c.get("lanes", 0) for c in cleared)
        and all(r.get("reason") != "not_reached" for r in rows if "track" in r and r["track"]["id"] in host.notes)
        and unknown[0] <= sum(1 for r in rows if r["outcome"] == "unknown")
    )


@pytest.mark.parametrize("unknown_lane", [False, True])
def test_no_answered_write_is_ever_missing_from_a_saved_manifest(tmp_path, monkeypatch, unknown_lane):
    host, (lead,), _, play = audition(tmp_path)
    unknown = [0]
    if unknown_lane:

        def lost(params):
            unknown[0] += 1
            return {"outcome": "unknown", "reason": "not_observed"}

        host.automation_points_set = lost
    seen = []
    save = Manifest.save

    def checked(self):
        seen.append(saved_state(host, self.rows, unknown))
        save(self)

    monkeypatch.setattr(Manifest, "save", checked)
    play([POLYMER_A, {"track": lead}])
    assert seen
    assert all(seen)


def test_unrevealed_blind_rows_include_scan_metadata_without_leaking_notes(tmp_path):
    kit = Original(
        "Kit",
        Preset("Kit Sound", device="Drum Machine", db=-18.0, sounds=frozenset({36, 37}), pads=(36, 37)),
        note_effects=("Arpeggiator",),
        input_kind="post_fader",
        sidechain="pre_fader",
    )
    _host, (kit_ref,), _, play = audition(tmp_path, originals=(kit,), presets=(POLYMER_A,))
    result = play([POLYMER_A, {"track": kit_ref}], blind=True)
    shown = json.dumps(result)
    for secret in ("Kit", "Arpeggiator", "Other Track", "Kick", "Warm A", "Audition "):
        assert secret not in shown, secret
    sources = {row["scanSource"] for row in result["items"]}
    assert sources == {"pads", "range"}
    for row in result["items"]:
        assert row["scanVelocity"] == 100
        assert row["scanDuration"] == 0.5
        assert "notes" not in row

    no_scan = play([POLYMER_A], blind=True, scan=False)
    (row,) = no_scan["items"]
    assert "scanSource" not in row
    assert "scanVelocity" not in row
    assert "scanDuration" not in row

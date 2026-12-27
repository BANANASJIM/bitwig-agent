"""song.diff levels 0-2: the comparator table, the tolerances, ambiguous names, unknown never failing and the
suggestions validated against the protocol, over the 8-bar song fixture of test_song_view."""

import asyncio
import json
from copy import deepcopy

import pytest
from fakes import track_ref
from song_support import (
    IDS,
    EndMarkerHost,
    Host,
    clip,
    ids,
    locked,
    looped_drums,
    mutated,
    only,
    point,
    remap,
    seen,
    valid,
)
from song_support import diff_run as run

from bitwig_agent.core.invoke import Error, Result, invoke
from bitwig_agent.errors import BridgeError, bridge_error
from bitwig_agent.protocol import TOOLS, validate_call
from bitwig_agent.song import chords, diff, diff_handler, diff_notes, view
from bitwig_agent.song.findings import Context, Scope, narrowest

# --- the round trip and the summary -------------------------------------------------------------------------


def test_the_locked_state_diffs_to_nothing_at_every_level():
    for level in (0, 1, 2):
        _, doc = locked(level)
        result = run(doc)
        assert result["findings"] == []
        assert result["summary"]["total"] == 0
        assert result["summary"]["differences"] == 0
        assert result["summary"]["viewHash"]


@pytest.mark.usefixtures("music21")
def test_the_result_carries_the_summary_the_findings_and_the_views_source():
    result = run(mutated(["song", "bpm"], 140))
    assert result["summary"]["byLevel"] == {"L0": {"different": 1}}
    assert result["summary"]["differences"] == 1
    assert result["summary"]["unknown"] == 0
    assert result["summary"]["complete"] is True
    assert result["source"]["viewHash"] == result["summary"]["viewHash"]
    assert set(result["findings"][0]) >= {
        "id",
        "level",
        "kind",
        "path",
        "bar",
        "expected",
        "actual",
        "tolerance",
        "source",
        "refs",
        "suggestion",
    }


def test_energy_and_a_mix_left_out_of_the_levels_are_listed_as_not_compared_never_as_findings():
    doc = {"intent": 1, "mix": {"Lead": {"devices": [{"name": "Polymer"}]}}, "energy": []}
    result = run(doc, levels=[0, 1, 2])
    assert result["findings"] == []
    assert result["summary"]["notCompared"] == ["mix", "energy"]


# --- level 0 -------------------------------------------------------------------------------------------------


def test_bpm_is_compared_within_a_hundredth_and_the_signature_and_length_exactly():
    assert run({"intent": 1, "song": {"bpm": 150.005, "timeSignature": "4/4", "bars": 8}})["findings"] == []
    bpm = only(run({"intent": 1, "song": {"bpm": 150.5, "source": "plan"}}), "L0.bpm")
    assert (bpm["kind"], bpm["expected"], bpm["actual"], bpm["tolerance"], bpm["source"]) == (
        "different",
        150.5,
        150,
        0.01,
        "plan",
    )
    assert only(run({"intent": 1, "song": {"timeSignature": "3/4"}}), "L0.timeSignature")["actual"] == "4/4"
    assert only(run({"intent": 1, "song": {"bars": 9}}), "L0.bars")["actual"] == 8


@pytest.mark.usefixtures("music21")
def test_a_different_declared_key_suggests_project_key_set_with_the_pitch_class_and_mask():
    found = only(run({"intent": 1, "song": {"key": "D:aeolian"}}), "L0.key")
    assert (found["kind"], found["expected"], found["actual"]) == ("different", "D:aeolian", (5, "ionian"))
    assert found["estimated"]["name"]
    assert found["suggestion"]["calls"] == [{"method": "project.key.set", "params": {"root": 2, "scale": 1453}}]
    valid(found)
    assert run({"intent": 1, "song": {"key": "F:major"}})["findings"] == []


def test_a_custom_scale_is_different_and_an_unreadable_key_is_unknown_without_a_suggestion():
    host = Host()
    host.key = {"root": {"value": 5, "label": "F"}, "scale": {"value": 5, "label": None}, "scaleName": "custom [0, 2]"}
    found = only(run({"intent": 1, "song": {"key": "F:ionian"}}, host), "L0.key")
    assert found["kind"] == "different"
    assert found["actual"] == {"root": "F", "scale": None}
    host = Host()
    host.fails["project.key.get"] = bridge_error("native_unavailable", "no name table", next="update")
    found = only(run({"intent": 1, "song": {"key": "F:ionian"}}, host), "L0.key")
    assert (found["kind"], found["reason"], found["suggestion"]) == ("unknown", "native_unavailable", None)


def test_a_missing_section_suggests_markers_insert_at_its_bar_and_a_moved_one_replaces_the_marker():
    result = run({"intent": 1, "timeline": {"originBeat": 4}, "sections": [{"name": "outro", "bars": "8-10"}]})
    found = only(result, "L0.section.outro@8")
    assert found["kind"] == "missing"
    assert found["suggestion"]["calls"] == [{"method": "markers.insert", "params": {"beat": 32.0, "name": "outro"}}]
    valid(found)
    moved = only(run({"intent": 1, "sections": [{"name": "pre", "bars": "6-8"}]}), "L0.section.pre@6")
    assert (moved["kind"], moved["actual"]) == ("different", [5])
    assert [c["method"] for c in moved["suggestion"]["calls"]] == ["markers.delete", "markers.insert"]
    valid(moved)
    assert (
        run({"intent": 1, "sections": [{"name": "verse", "bars": "1-4"}, {"name": "pre", "bars": "5-8"}]})["findings"]
        == []
    )


def test_no_marker_is_suggested_at_a_beat_where_another_section_already_starts():
    found = only(run({"intent": 1, "sections": [{"name": "chorus", "bars": "5"}]}), "L0.section.chorus@5")
    assert found["kind"] == "missing"
    assert found["suggestion"] is None
    assert "suggestionNote" not in found


def test_a_section_after_the_end_of_the_song_is_unknown_because_the_view_lists_only_sections_inside_it():
    found = only(run({"intent": 1, "sections": [{"name": "coda", "bars": "9-10"}]}), "L0.section.coda@9")
    assert (found["kind"], found["reason"], found["suggestion"]) == ("unknown", "beyond_song_end", None)


def test_tracks_are_checked_for_kind_and_drums_and_an_unreadable_drums_flag_is_unknown():
    result = run({"intent": 1, "tracks": {"Pad": {"kind": "audio", "drums": True}, "Band": {"kind": "Group"}}})
    assert ids(result) == ["L0.track.Pad.drums", "L0.track.Pad.kind"]
    assert only(result, "L0.track.Pad.kind")["refs"]["track"]["name"] == "Pad"
    assert only(result, "L0.track.Pad.drums")["actual"] is False
    unknown = only(run({"intent": 1, "tracks": {"FX": {"drums": False}}}), "L0.track.FX.drums")
    assert unknown["kind"] == "unknown"


def test_a_name_no_track_has_is_missing_once_wherever_it_is_used():
    doc = {
        "intent": 1,
        "tracks": {"Ghost": {"kind": "instrument"}},
        "bars": {"5": {"layers": ["Ghost", "Pad", "Bass", "Lead"]}},
        "notes": {"Ghost": {"exact": {"5": [{"beat": 0, "pitch": 60, "duration": 1}]}}},
    }
    result = run(doc)
    assert ids(result) == ["L0.track.Ghost"]
    assert only(result, "L0.track.Ghost")["kind"] == "missing"


def test_two_tracks_with_one_name_are_ambiguous_with_both_refs_and_never_compared():
    host = Host()
    twin = deepcopy(host.rows[4])
    twin["ref"]["id"] = IDS["f"].replace("5", "9")
    host.rows.append(twin)
    host.clips.append(deepcopy(host.clips[3]))
    doc = {
        "intent": 1,
        "tracks": {"Lead": {"kind": "audio"}},
        "bars": {"5": {"layers": ["Lead"]}},
        "notes": {"Lead": {"exact": {"5": [{"beat": 0, "pitch": 1, "duration": 1}]}}},
    }
    result = run(doc, host)
    found = only(result, "L0.track.Lead")
    assert found["kind"] == "ambiguous"
    assert len(found["candidates"]) == 2
    assert found["suggestion"] is None
    assert [f["id"] for f in result["findings"] if f["id"] != "L0.track.Lead"] == ["L1.5.layers"]


# --- level 1 -------------------------------------------------------------------------------------------------


def test_layers_are_the_complete_set_of_sounding_tracks_per_bar_with_missing_and_extra_named():
    doc = {"intent": 1, "bars": {"5-6": {"layers": ["Pad", "Bass"]}, "1": {"layers": ["Pad", "Bass", "Drums", "Lead"]}}}
    result = run(doc)
    assert ids(result) == ["L1.1.layers", "L1.5.layers", "L1.6.layers"]
    extra = only(result, "L1.5.layers")
    assert (extra["kind"], extra["extra"], extra["missing"], extra["bar"]) == ("extra", ["Lead"], [], 5)
    assert extra["refs"]["tracks"]["Lead"]["name"] == "Lead"
    missing = only(result, "L1.1.layers")
    assert (missing["kind"], missing["missing"], missing["extra"]) == ("missing", ["Lead"], [])
    assert missing["suggestion"] is None
    both = run({"intent": 1, "bars": {"1": {"layers": ["Pad", "Lead"]}}})["findings"][0]
    assert (both["kind"], both["missing"], both["extra"]) == ("different", ["Lead"], ["Bass", "Drums"])


def test_a_muted_track_does_not_sound_and_a_narrower_bar_key_wins_over_a_range():
    muted = {"intent": 1, "bars": {"1-4": {"layers": ["Pad", "Bass", "Drums", "Keys"]}}}
    assert ids(run(muted)) == ["L1.1.layers", "L1.2.layers", "L1.3.layers", "L1.4.layers"]
    doc = {"intent": 1, "bars": {"1-8": {"layers": ["Pad"]}, "1": {"layers": ["Pad", "Bass", "Drums"]}}}
    assert "L1.1.layers" not in ids(run(doc))
    assert "L1.2.layers" in ids(run(doc))


def test_an_unreadable_clip_makes_the_layer_unknown_never_missing():
    host = Host()
    host.fails["notes.get", "Lead pre"] = bridge_error("native_unavailable", "no names")
    found = only(run({"intent": 1, "bars": {"5": {"layers": ["Pad", "Bass"]}}}, host), "L1.5.layers")
    assert (found["kind"], found["actual"], found["reason"], found["suggestion"]) == (
        "unknown",
        ["Lead"],
        "notes",
        None,
    )


@pytest.mark.usefixtures("music21")
def test_a_chord_passes_when_its_tones_are_contained_and_the_bass_is_the_same_and_flats_are_read():
    assert (
        run({"intent": 1, "bars": {"1": {"chord": "F"}, "2": {"chord": "Dm"}, "3": {"chord": "Bb"}}})["findings"] == []
    )
    assert run({"intent": 1, "bars": {"2": {"chord": "Dm/F"}}})["findings"][0]["kind"] == "different"
    found = only(run({"intent": 1, "bars": {"4": {"chord": "Am"}}}), "L1.4.chord")
    assert found["expected"] == {"symbol": "Am", "tones": ["C", "E", "A"], "bass": "A"}
    assert found["actual"]["name"]
    assert found["provenance"] == {"metric": "project.harmony"}
    assert found["suggestion"] is None
    assert found["bar"] == 4


@pytest.mark.usefixtures("music21")
def test_a_bar_without_a_chord_is_missing_and_without_the_analysis_extra_unknown(monkeypatch):
    missing = only(run({"intent": 1, "bars": {"20": {"chord": "F"}}}), "L1.20.chord")
    assert missing["kind"] == "missing"
    assert missing["actual"] is None
    original = view.analyze.analyze

    def without_music21(song, args):
        if "harmony" in args["metrics"]:
            raise bridge_error("unsupported_platform", "no music21")
        return original(song, args)

    monkeypatch.setattr(view.analyze, "analyze", without_music21)
    found = only(run({"intent": 1, "bars": {"1": {"chord": "F"}}}), "L1.1.chord")
    assert (found["kind"], found["reason"], found["expected"]) == ("unknown", "unsupported_platform", {"symbol": "F"})


@pytest.mark.usefixtures("music21")
def test_an_unreadable_chord_symbol_is_invalid_params():
    with pytest.raises(BridgeError, match="not a chord symbol"):
        run({"intent": 1, "bars": {"1": {"chord": "Hm"}}})
    assert chords.parse("Bb/D") == (frozenset({10, 2, 5}), 2)


# --- level 2: exact notes ------------------------------------------------------------------------------------


def lead_bar5():
    return {"beat": 0, "pitch": 69, "duration": 16, "velocity": 100}


def exact(track, bar, notes, **extra):
    return {"intent": 1, "notes": {track: {"exact": {str(bar): notes}}}, **extra}


def test_an_exact_bar_passes_on_pitch_names_and_the_complete_list_and_reports_each_difference_once():
    assert run(exact("Lead", 5, [{"beat": 0, "pitch": "A4", "duration": 16}]))["findings"] == []
    result = run(exact("Lead", 5, [{**lead_bar5(), "velocity": 90, "duration": 3}]))
    assert ids(result) == ["L2.Lead.5[0].duration", "L2.Lead.5[0].velocity"]
    velocity = only(result, "L2.Lead.5[0].velocity")
    assert (velocity["kind"], velocity["expected"], velocity["actual"], velocity["path"]) == (
        "different",
        90,
        100,
        "notes.Lead.exact.5[0].velocity",
    )
    assert velocity["suggestion"]["calls"] == [
        {
            "method": "notes.set",
            "params": {"target": velocity["refs"]["clip"], "notes": [{"beat": 0, "pitch": 69, "velocity": 90}]},
        }
    ]
    valid(velocity)
    assert velocity["suggestion"]["affects"] == ["bar 5"]


def test_a_note_nobody_expected_is_extra_and_one_nobody_wrote_is_missing_with_validated_calls():
    notes = [{"beat": 1, "pitch": 72, "duration": 1, "velocity": 80}]
    result = run(exact("Lead", 5, notes))
    assert ids(result) == ["L2.Lead.5.extra[0]", "L2.Lead.5.missing[0]"]
    extra = only(result, "L2.Lead.5.extra[0]")
    assert extra["actual"]["pitch"] == 69
    call = extra["suggestion"]["calls"][0]["params"]
    assert call["notes"] == []
    assert call["range"]["pitches"] == [69, 69]
    valid(extra)
    missing = only(result, "L2.Lead.5.missing[0]")
    assert missing["kind"] == "missing"
    assert missing["suggestion"]["calls"][0]["params"]["notes"] == [
        {"beat": 1, "pitch": 72, "duration": 1, "velocity": 80}
    ]
    valid(missing)


def test_the_onset_tolerance_is_the_documents_and_without_one_the_match_is_exact():
    late = [{**lead_bar5(), "beat": 0.0234375}]
    assert ids(run(exact("Lead", 5, late))) == ["L2.Lead.5.extra[0]", "L2.Lead.5.missing[0]"]
    assert run(exact("Lead", 5, late, tolerance={"onsetBeats": 0.03125}))["findings"] == []
    short = [{**lead_bar5(), "duration": 15.9}]
    assert ids(run(exact("Lead", 5, short))) == ["L2.Lead.5[0].duration"]
    assert run(exact("Lead", 5, short, tolerance={"durationBeats": 0.125}))["findings"] == []
    vel = [{**lead_bar5(), "velocity": 90}]
    assert run(exact("Lead", 5, vel, tolerance={"velocity": 15}))["findings"] == []
    assert only(run(exact("Lead", 5, vel, tolerance={"velocity": 5})), "L2.Lead.5[0].velocity")["tolerance"] == 5


def test_a_channel_is_matched_only_when_the_intent_gives_one():
    assert run(exact("Lead", 5, [{**lead_bar5(), "channel": 0}]))["findings"] == []
    assert ids(run(exact("Lead", 5, [{**lead_bar5(), "channel": 3}]))) == ["L2.Lead.5.extra[0]", "L2.Lead.5.missing[0]"]


def test_a_range_key_is_each_bars_complete_list_and_a_bar_without_notes_is_all_missing():
    result = run({"intent": 1, "notes": {"Lead": {"exact": {"5-6": [lead_bar5()], "7": []}}}})
    assert ids(result) == ["L2.Lead.6.missing[0]"]
    assert only(result, "L2.Lead.6.missing[0]")["path"] == "notes.Lead.exact.5-6[0]"


def test_a_missing_note_in_a_bar_with_no_clip_is_one_clips_insert_carried_by_the_first_finding():
    notes = [{"beat": 0, "pitch": 36, "duration": 0.25, "velocity": 90}, {"beat": 1, "pitch": 38, "duration": 0.25}]
    result = run(exact("Drums", 5, notes))
    first, second = only(result, "L2.Drums.5.missing[0]"), only(result, "L2.Drums.5.missing[1]")
    call = first["suggestion"]["calls"][0]
    assert call["method"] == "clips.insert"
    assert call["params"]["to"]["start"] == 20.0
    assert call["params"]["length"] == 4.0
    assert [n["velocity"] for n in call["params"]["notes"]] == [90, 100]
    valid(first)
    assert second["suggestion"] is None
    assert second["suggestedBy"] == first["id"]


def test_a_suggestion_that_cannot_be_well_formed_is_null_with_a_note():
    notes = [{"beat": 3, "pitch": 36, "duration": 2}]  # leaves the one-bar clip
    found = only(run(exact("Drums", 5, notes)), "L2.Drums.5.missing[0]")
    assert found["suggestion"] is None
    assert "clips.insert" in found["suggestionNote"]


def test_a_missing_note_under_a_clip_that_holds_no_note_there_is_placed_through_the_clips_content():
    host = Host()
    host.notes["beat"] = [n for n in host.notes["beat"] if n["beat"] >= 8]  # bars 1-2 of the clip are silent
    found = only(run(exact("Drums", 2, [{"beat": 1, "pitch": 40, "duration": 0.25}]), host), "L2.Drums.2.missing[0]")
    call = found["suggestion"]["calls"][0]["params"]
    assert call["target"]["name"] == "beat"
    assert call["notes"][0]["beat"] == 5  # bar 2 starts at content beat 4: the clip starts at project beat 4
    assert found["suggestion"]["affects"] == ["bar 2"]
    valid(found)


def test_an_edit_in_a_looped_clip_says_every_bar_it_changes():
    host = Host()
    looped = looped_drums()
    host.clips, host.notes = looped.clips, looped.notes
    host.clips = remap(host.clips, IDS)
    doc = exact("Drums", 1, [{"beat": 0, "pitch": 36, "duration": 0.25, "velocity": 64}])
    found = only(run(doc, host), "L2.Drums.1[0].velocity")
    assert found["suggestion"]["affects"] == ["bar 1", "bar 2", "bar 3", "bar 4"]


def test_a_named_track_beats_star_and_then_the_narrower_key_wins_for_exact_notes_and_rules():
    doc = {"intent": 1, "notes": {"*": {"exact": {"5": [lead_bar5()]}}, "Lead": {"exact": {"5-8": []}}}}
    assert "L2.Lead.5.extra[0]" in ids(run(doc))  # the wide named entry beats the narrow star
    assert "L2.Pad.5.missing[0]" in ids(run(doc))  # the star still covers the other tracks
    assert narrowest([("1-8", "a"), ("3", "b")])[3] == ("3", "b")
    wide = {"intent": 1, "notes": {"Lead": {"rules": {"5-8": {"range": [0, 10]}}}}}
    assert ids(run(wide)) == ["L2.Lead.5.range"]
    both = {"intent": 1, "notes": {"Lead": {"rules": {"5-8": {"range": [0, 10]}, "5": {"range": [60, 80]}}}}}
    assert run(both)["findings"] == []
    star = {
        "intent": 1,
        "notes": {"*": {"rules": {"5": {"range": [60, 80]}}}, "Lead": {"rules": {"5-8": {"range": [0, 10]}}}},
    }
    assert only(run(star), "L2.Lead.5.range")["expected"] == [0, 10]


def test_notes_that_could_not_be_read_are_unknown_never_empty_never_extra():
    host = Host()
    host.fails["notes.get", "Lead pre"] = bridge_error("native_unavailable", "no names")
    result = run({"intent": 1, "notes": {"Lead": {"exact": {"5": []}, "rules": {"5": {"range": [60, 70]}}}}}, host)
    assert ids(result) == ["L2.Lead.5.notes", "L2.Lead.5.rules"]
    assert {f["kind"] for f in result["findings"]} == {"unknown"}
    assert all(f["suggestion"] is None for f in result["findings"])
    assert result["summary"]["differences"] == 0
    assert result["summary"]["unknown"] == 2
    assert result["summary"]["complete"] is False


def test_a_cut_view_makes_the_bars_after_the_cut_unknown(monkeypatch):
    monkeypatch.setattr(diff_handler, "ALL_NOTES", 8)
    result = run({"intent": 1, "notes": {"Pad": {"exact": {"1": [], "8": []}}}})
    assert only(result, "L2.Pad.8.notes")["reason"] == "truncated"
    assert ids(result)[:3] == ["L2.Pad.1.extra[0]", "L2.Pad.1.extra[1]", "L2.Pad.1.extra[2]"]


# --- level 2: rules ------------------------------------------------------------------------------------------


def rules(track, key, **rule):
    return {"intent": 1, "notes": {track: {"rules": {key: rule}}}}


def test_rules_name_the_offending_notes_and_hold_when_every_note_satisfies_them():
    ok = rules("Lead", "5", scale="F:ionian", range=[60, 72], onsetsPerBar=[1, 2], grid="1/16")
    assert run(ok)["findings"] == []
    scale = only(run(rules("Lead", "5", scale="F:aeolian", source="plan")), "L2.Lead.5.scale")
    assert (scale["kind"], scale["rule"], scale["expected"], scale["source"]) == (
        "different",
        "scale",
        "F:aeolian",
        "plan",
    )
    assert scale["actual"] == [{"bar": 5, "beat": 0, "pitch": 69, "name": "A4"}]
    assert scale["suggestion"] is None
    assert only(run(rules("Lead", "5", range=[40, 60])), "L2.Lead.5.range")["rule"] == "range"
    count = only(run(rules("Lead", "5", onsetsPerBar=[2, 4])), "L2.Lead.5.onsetsPerBar")
    assert (count["expected"], count["actual"]) == ([2, 4], 1)
    assert run(rules("Lead", "7", onsetsPerBar=[1, 4]))["findings"][0]["actual"] == 0


def test_the_grid_rule_uses_the_documents_onset_tolerance():
    host = Host()
    host.notes["Lead pre"] = [{"beat": 0.0234375, "pitch": 69, "velocity": 100, "duration": 1}]
    assert only(run(rules("Lead", "5", grid="1/16"), host), "L2.Lead.5.grid")["actual"][0]["beat"] == 0.0234375
    near = {**rules("Lead", "5", grid="1/16"), "tolerance": {"onsetBeats": 0.03125}}
    assert run(near, host)["findings"] == []


def test_the_operators_rule_suggests_clearing_the_operator_on_each_note_in_its_clip():
    host = Host()
    looped = looped_drums()
    host.clips, host.notes = remap(looped.clips, IDS), looped.notes
    found = only(
        run({"intent": 1, "notes": {"*": {"rules": {"1": {"operators": "none"}}}}}, host), "L2.Drums.1.operators"
    )
    assert [n["pitch"] for n in found["actual"]] == [42, 38]
    calls = found["suggestion"]["calls"]
    assert len(calls) == 1
    assert calls[0]["params"]["notes"] == [
        {"beat": 1, "pitch": 42, "chance": None},
        {"beat": 2, "pitch": 38, "velocitySpread": None},
    ]
    assert found["suggestion"]["affects"] == ["bar 1", "bar 2", "bar 3", "bar 4"]
    valid(found)


def test_star_rules_cover_every_track_with_notes():
    result = run({"intent": 1, "notes": {"*": {"rules": {"5": {"range": [0, 10]}}}}})
    assert ids(result) == [f"L2.{t}.5.range" for t in ("Bass", "Lead", "Pad")]


# --- scope, paging and the request ---------------------------------------------------------------------------


def test_levels_bars_and_tracks_narrow_what_is_compared():
    doc = {
        "intent": 1,
        "song": {"bpm": 1},
        "bars": {"1-8": {"layers": ["Pad"]}},
        "notes": {"Lead": {"exact": {"5-8": []}}, "Pad": {"exact": {"1": []}}},
    }
    everything = ids(run(doc))
    assert "L0.bpm" in everything
    assert ids(run(doc, levels=[1])) == [f"L1.{b}.layers" for b in range(1, 9)]
    assert ids(run(doc, levels=[0])) == ["L0.bpm"]
    assert ids(run(doc, levels=[2], bars="1")) == ["L2.Pad.1.extra[0]", "L2.Pad.1.extra[1]", "L2.Pad.1.extra[2]"]
    assert all(f.startswith("L2.Lead") for f in ids(run(doc, levels=[2], tracks=["Lead"], bars={"from": 5, "to": 6})))
    with pytest.raises(BridgeError, match="No track named"):
        run(doc, tracks=["Nope"])


def test_findings_are_ordered_and_paged_with_the_one_truncated_shape():
    doc = {"intent": 1, "bars": {"1-8": {"layers": []}}}
    whole = run(doc)
    assert [f["bar"] for f in whole["findings"]] == list(range(1, 9))
    assert "truncated" not in whole
    first = run(doc, limit=3)
    assert first["truncated"] == {"shown": 3, "total": 8, "nextOffset": 3}
    last = run(doc, limit=3, offset=6)
    assert last["truncated"] == {"shown": 2, "total": 8}
    assert [f["bar"] for f in last["findings"]] == [7, 8]
    assert first["summary"]["total"] == 8


def test_the_view_is_read_at_the_level_the_intent_needs_and_from_the_intents_origin():
    song = {"intent": 1, "song": {"bpm": 150}}
    assert diff_handler.view_args(song, {}, [0, 1, 2])["level"] == 0
    assert diff_handler.view_args({**song, "bars": {}}, {}, [0, 1, 2])["level"] == 1
    assert diff_handler.view_args({**song, "notes": {}}, {}, [0, 1])["level"] == 0
    assert diff_handler.view_args({**song, "notes": {}}, {}, [2])["level"] == 2
    stated = {"intent": 1, "timeline": {"originBeat": 4}}
    assert diff_handler.view_args(stated, {}, [0])["originBeat"] == 4
    assert diff_handler.view_args(stated, {"originBeat": 8}, [0])["originBeat"] == 8
    assert "originBeat" not in diff_handler.view_args(song, {}, [0])


def test_the_intents_own_origin_anchors_the_bars_and_the_call_goes_through_the_registry():
    doc = {"intent": 1, "timeline": {"originBeat": 4}, "song": {"bpm": 150, "bars": 8}}
    host = Host()
    envelope = asyncio.run(invoke("song.diff", {"intent": doc}, host))
    assert isinstance(envelope, Result)
    assert envelope.result["findings"] == []


def test_a_suggestion_applied_with_the_write_methods_diffs_to_nothing():
    """Apply every suggested notes.set to the fixture's own notes and diff again: the loop closes."""
    host = Host()
    doc = exact(
        "Lead",
        5,
        [{"beat": 0, "pitch": 69, "duration": 16, "velocity": 90}, {"beat": 2, "pitch": 72, "duration": 1}],
    )
    first = run(doc, host)
    assert ids(first) == ["L2.Lead.5.missing[1]", "L2.Lead.5[0].velocity"]
    for found in first["findings"]:
        for item in found["suggestion"]["calls"]:
            apply_notes_set(host, item["params"])
    assert run(doc, host)["findings"] == []


def apply_notes_set(host, params):
    """What notes.set does to the fixture: no range patches in place, a range replaces the notes of its pitches."""
    rows = host.notes[params["target"]["name"]]
    if "range" in params:
        window, low_high = params["range"], params["range"].get("pitches")
        rows[:] = [
            n
            for n in rows
            if not (window["start"] <= n["beat"] < window["end"] and low_high[0] <= n["pitch"] <= low_high[1])
        ]
    for patch in params["notes"]:
        same = [n for n in rows if n["pitch"] == patch["pitch"] and abs(n["beat"] - patch["beat"]) < 1e-6]
        if same:
            same[0].update(patch)
        else:
            rows.append(patch)


def test_a_bad_intent_is_refused_by_the_schema():
    with pytest.raises(ValueError, match="intent"):
        validate_call("song.diff", {"intent": {"song": {"bpm": 1}}})
    with pytest.raises(ValueError, match="bars"):
        validate_call("song.diff", {"intent": {"intent": 1}, "bars": "9-3"})
    assert Scope().bar(5)
    assert Scope(bars=(1, 2)).bar(2)
    assert not Scope(bars=(1, 2)).bar(3)
    assert Scope().track("x")
    assert not Scope(tracks=frozenset({"y"})).track("x")


@pytest.mark.usefixtures("music21")
def test_the_bass_counts_as_sounding_when_the_harmony_row_does_not_list_it_among_the_tones():
    _, out = seen(level=1)
    for item in out["bars"]:
        for row in item["perBar"]:
            if row["bar"] == 1:
                row["chord"] = {"name": "x", "bass": "D", "tones": ["C", "E", "A", "F"]}
    doc = {"intent": 1, "bars": {"1": {"chord": "Dm9"}}}
    assert diff.diff(doc, out)[0]["findings"] == []
    assert diff.diff({"intent": 1, "bars": {"1": {"chord": "Dm9/F"}}}, out)[0]["findings"][0]["kind"] == "different"


# --- review round 1: suggestions never destroy, mislead or rest on an incomplete read ---------------------------


def test_an_extra_note_that_shares_its_onset_and_pitch_with_another_channel_is_not_deleted_by_range():
    host = Host()
    host.notes["Lead pre"] = [
        {"beat": 0, "pitch": 69, "velocity": 100, "duration": 16},
        {"beat": 0, "pitch": 69, "velocity": 90, "duration": 16, "channel": 1},
    ]
    result = run(exact("Lead", 5, [{**lead_bar5(), "channel": 0}]), host)
    found = only(result, "L2.Lead.5.extra[1]")
    assert found["suggestion"] is None
    assert "another channel" in found["suggestionNote"]
    both = [{**lead_bar5(), "channel": 0}, {**lead_bar5(), "channel": 1, "velocity": 90}]
    assert run(exact("Lead", 5, both), host)["findings"] == []


def test_a_section_is_not_moved_onto_a_beat_where_another_marker_already_is():
    found = only(run({"intent": 1, "sections": [{"name": "verse", "bars": "5"}]}), "L0.section.verse@5")
    assert (found["kind"], found["actual"], found["suggestion"]) == ("different", [1], None)
    free = only(run({"intent": 1, "sections": [{"name": "verse", "bars": "6"}]}), "L0.section.verse@6")
    assert [c["method"] for c in free["suggestion"]["calls"]] == ["markers.delete", "markers.insert"]


def looped_host():
    """Drums as a 6-beat loop from project beat 4: passes start at 4, 10 and 16 (bar 2 begins at 8, mid-pass)."""
    host = Host()
    clip_row = next(c for c in host.clips if c["name"] == "beat")
    clip_row |= {"loopEnabled": True, "loop": {"start": 0, "length": 6}}
    host.notes["beat"] = [{"beat": 0, "pitch": 36, "velocity": 100, "duration": 0.25}]
    return host


def test_a_missing_note_across_a_loop_wrap_is_placed_inside_the_loop_and_says_every_bar_it_changes():
    host = looped_host()
    found = only(run(exact("Drums", 2, [{"beat": 3, "pitch": 40, "duration": 0.25}]), host), "L2.Drums.2.missing[0]")
    params = found["suggestion"]["calls"][0]["params"]
    assert (
        params["notes"][0]["beat"] == 1
    )  # bar 2 beat 3 is project beat 11, pass 1 starts at 10: content beat 1, not 7
    assert found["suggestion"]["affects"] == ["bar 1", "bar 2", "bar 4"]
    valid(found)
    across = only(run(exact("Drums", 2, [{"beat": 1.5, "pitch": 40, "duration": 1}]), host), "L2.Drums.2.missing[0]")
    assert across["suggestion"] is None
    assert "crosses_pass_end" in across["suggestionNote"]


def test_an_edit_to_a_clip_whose_content_equals_another_clips_is_withheld_as_a_possible_alias():
    host = Host()
    twin = remap(clip(track_ref("d", "Drums"), "beat copy", 20, 16), IDS)
    host.clips.append(twin)
    host.notes["beat copy"] = deepcopy(host.notes["beat"])
    found = only(
        run(exact("Drums", 1, [{"beat": 0, "pitch": 36, "duration": 0.25, "velocity": 64}]), host),
        "L2.Drums.1[0].velocity",
    )
    assert found["suggestion"] is None
    assert "scope unresolved" in found["suggestionNote"]
    assert "makeUnique" in found["suggestionNote"]
    assert [r["name"] for r in found["aliasCandidates"]] == ["beat copy"]
    other = only(run(exact("Lead", 5, [{**lead_bar5(), "velocity": 90}])), "L2.Lead.5[0].velocity")
    assert other["suggestion"] is not None  # unequal content is never an alias


def partial_host(*names):
    host = Host()
    host.partial = set(names)
    return host


@pytest.mark.usefixtures("music21")
def test_a_cut_notes_read_makes_its_bars_unknown_for_notes_layers_and_chords_with_no_suggestion():
    host = partial_host("Lead pre")
    doc = {
        "intent": 1,
        "bars": {"5": {"layers": ["Pad", "Bass"], "chord": "Dm"}, "2": {"chord": "Dm"}},
        "notes": {"Lead": {"exact": {"5": [], "20": []}}},
    }
    result = run(doc, host)
    assert {f["id"]: f["kind"] for f in result["findings"]} == {
        "L1.5.layers": "unknown",
        "L1.5.chord": "unknown",
        "L2.Lead.5.notes": "unknown",
    }
    assert all(f["suggestion"] is None for f in result["findings"])
    assert result["summary"]["complete"] is False


@pytest.mark.usefixtures("music21")
def test_a_chord_over_a_pitched_clip_that_could_not_be_read_is_unknown_and_a_muted_ones_is_not():
    host = Host()
    host.fails["notes.get", "Lead pre"] = bridge_error("native_unavailable", "no names")
    found = only(run({"intent": 1, "bars": {"5": {"chord": "Am"}}}, host), "L1.5.chord")
    assert (found["kind"], found["reason"], found["actual"]) == ("unknown", "notes", ["Lead"])
    host = Host()
    host.fails["notes.get", "Keys"] = bridge_error("native_unavailable", "no names")  # Keys is muted
    assert only(run({"intent": 1, "bars": {"4": {"chord": "Am"}}}, host), "L1.4.chord")["kind"] == "different"


def test_the_onset_pairing_finds_a_complete_matching_where_the_nearest_first_choice_would_not():
    host = Host()
    host.notes["Lead pre"] = [
        {"beat": 0, "pitch": 69, "velocity": 100, "duration": 1},
        {"beat": 0.05, "pitch": 69, "velocity": 100, "duration": 1},
    ]
    doc = exact("Lead", 5, [{"beat": 0.03, "pitch": 69, "duration": 1}, {"beat": 0.08, "pitch": 69, "duration": 1}])
    assert run({**doc, "tolerance": {"onsetBeats": 0.03125}}, host)["findings"] == []
    channels = exact("Lead", 5, [{"beat": 0, "pitch": 69, "duration": 1, "channel": 1}])
    assert ids(run(channels, host)) == ["L2.Lead.5.extra[0]", "L2.Lead.5.extra[1]", "L2.Lead.5.missing[0]"]


def lead_with(*rows):
    host = Host()
    host.notes["Lead pre"] = [{"velocity": 100, "duration": 1, **row} for row in rows]
    return host


def test_a_muted_note_at_the_same_beat_and_pitch_also_stops_the_range_delete():
    host = lead_with(
        {"beat": 0, "pitch": 69, "duration": 16},
        {"beat": 0, "pitch": 69, "velocity": 90, "duration": 16, "channel": 1, "muted": True},
    )
    found = only(run(exact("Lead", 5, []), host), "L2.Lead.5.extra[0]")
    assert found["suggestion"] is None
    assert "muted" in found["suggestionNote"]
    alone = only(run(exact("Lead", 5, []), Host()), "L2.Lead.5.extra[0]")
    assert alone["suggestion"] is not None


def test_a_mix_of_explicit_and_omitted_channels_still_finds_the_complete_matching():
    host = lead_with({"beat": 0, "pitch": 69}, {"beat": 0.06, "pitch": 69})
    doc = exact(
        "Lead", 5, [{"beat": 0.05, "pitch": 69, "duration": 1, "channel": 0}, {"beat": 0, "pitch": 69, "duration": 1}]
    )
    assert run({**doc, "tolerance": {"onsetBeats": 0.05}}, host)["findings"] == []
    split = exact(
        "Lead", 5, [{"beat": 0, "pitch": 69, "duration": 1, "channel": 1}, {"beat": 0, "pitch": 69, "duration": 1}]
    )
    host.notes["Lead pre"] = [
        {"beat": 0, "pitch": 69, "velocity": 100, "duration": 1},
        {"beat": 0, "pitch": 69, "velocity": 100, "duration": 1, "channel": 1},
    ]
    assert (
        run(split, host)["findings"] == []
    )  # the explicit channel 1 takes the channel-1 note, the other takes channel 0


def test_a_duration_that_would_cross_the_end_of_the_loop_pass_is_withheld():
    host = looped_host()
    found = only(run(exact("Drums", 1, [{"beat": 0, "pitch": 36, "duration": 7}]), host), "L2.Drums.1[0].duration")
    assert found["suggestion"] is None
    assert "crosses_pass_end" in found["suggestionNote"]
    ok = only(run(exact("Drums", 1, [{"beat": 0, "pitch": 36, "duration": 2}]), host), "L2.Drums.1[0].duration")
    assert ok["suggestion"] is not None


def test_no_marker_is_suggested_onto_a_beat_held_by_a_marker_that_is_no_section():
    found = only(
        run({"intent": 1, "sections": [{"name": "intro", "bars": "0"}]}, EndMarkerHost()), "L0.section.intro@0"
    )
    assert (found["kind"], found["suggestion"]) == ("missing", None)


def test_suggestion_lookups_wait_no_longer_than_their_own_ceiling():
    waits = {}

    class Client:
        async def call(self, method, params, timeout_ms):
            waits[method] = timeout_ms
            return {"devices": [], "parameters": []}

    asyncio.run(diff_handler.look_up(Client(), {"catalog:Polysynth", 'parameters:{"kind":"device"}'}, 60000))
    assert waits == {m: TOOLS[m].max_timeout_ms for m in ("devices.catalog", "parameters.list")}


@pytest.mark.parametrize(
    "root",
    [
        ("C♯ / D♭", "C#", "Db", 1),
        ("D♯ / E♭", "D#", "Eb", 3),
        ("F♯ / G♭", "F#", "Gb", 6),
        ("G♯ / A♭", "G#", "Ab", 8),
        ("A♯ / B♭", "A#", "Bb", 10),
    ],
)
@pytest.mark.parametrize("scale_info", [("Major", "major", "ionian"), ("Minor", "minor", "aeolian")])
def test_unicode_black_key_signatures_match_sharp_and_flat_intents(root, scale_info):
    label, sharp, flat, pc = root
    scale, scale_name, mode = scale_info
    host = Host()
    host.key = {"root": {"value": pc, "label": label}, "scale": {"label": scale}, "scaleName": scale_name}
    assert run({"intent": 1, "song": {"key": f"{flat}:{mode}"}}, host)["findings"] == []
    assert run({"intent": 1, "song": {"key": f"{sharp}:{mode}"}}, host)["findings"] == []

    other_mode = "aeolian" if mode == "ionian" else "ionian"
    found = only(run({"intent": 1, "song": {"key": f"{flat}:{other_mode}"}}, host), "L0.key")
    assert found["kind"] == "different"
    assert found["suggestion"]["calls"][0]["params"]["root"] == pc
    valid(found)


def test_declared_pair_parses_unicode_label_even_without_spec():
    declared = {"root": "A♯ / B♭", "scale": "Major", "scaleName": "major"}
    assert diff.declared_pair(declared) == (10, "ionian")


def _write_complete_view(tmp_path, name, view_doc):
    non_chord_unknown = [u for u in view_doc["source"]["unknown"] if u.get("element") != "chords"]
    cleaned = {
        **view_doc,
        "source": {**view_doc["source"], "unknown": non_chord_unknown, "complete": not non_chord_unknown},
    }
    path = tmp_path / name
    path.write_text(json.dumps(cleaned), encoding="utf-8")
    return str(path)


def test_exact_note_onset_outside_bar_is_refused_before_comparison_or_suggestion():
    bad = exact("Lead", 5, [{"beat": 4, "pitch": 70, "duration": 1}])
    with pytest.raises(BridgeError, match="beatsPerBar") as exc:
        run(bad)
    assert exc.value.error["reason"] == "invalid_params"
    env = asyncio.run(invoke("song.diff", {"intent": bad, "originBeat": 4}, Host()))
    assert isinstance(env, Error)
    assert env.error["code"] == "invalid_params"

    for bad_beat in (4.5, 4 - 1e-9, 3.9999999, 4 - 0.5 / 1048576):
        with pytest.raises(BridgeError, match="beatsPerBar"):
            run(exact("Lead", 5, [{"beat": bad_beat, "pitch": 70, "duration": 1}]))

    last_tick = 4 - 1 / 1048576
    at_last_tick = only(
        run(exact("Lead", 5, [lead_bar5(), {"beat": last_tick, "pitch": 70, "duration": 1}])),
        "L2.Lead.5.missing[1]",
    )
    assert at_last_tick["suggestion"]["affects"] == ["bar 5"]
    valid(at_last_tick)

    unreadable = Host()
    unreadable.fails["notes.get", "Lead pre"] = bridge_error("native_unavailable", "no names")
    with pytest.raises(BridgeError, match="beatsPerBar"):
        run(bad, unreadable)
    silent = Host()
    silent.notes = {name: [] for name in silent.notes}
    with pytest.raises(BridgeError, match="beatsPerBar"):
        run(exact("*", 5, [{"beat": 4, "pitch": 70, "duration": 1}]), silent)

    waltz = Host()
    waltz.lanes["timeSignature"] = [point(0, "3/4")]
    with pytest.raises(BridgeError, match="beatsPerBar"):
        run(exact("Lead", 5, [{"beat": 3, "pitch": 70, "duration": 1}]), waltz)
    ok_waltz = run(exact("Lead", 5, [{"beat": 2.5, "pitch": 70, "duration": 1}]), waltz)
    assert any(f["id"] == "L2.Lead.5.missing[0]" for f in ok_waltz["findings"])

    sustain = only(
        run(exact("Lead", 5, [lead_bar5(), {"beat": 3.75, "pitch": 72, "duration": 2}])), "L2.Lead.5.missing[1]"
    )
    assert sustain["suggestion"]["affects"] == ["bar 5"]
    valid(sustain)

    _, view_doc = seen(Host(), level=2)
    for bad_note in (
        {"beat": -0.25, "pitch": 69, "duration": 1},
        {"beat": True, "pitch": 69, "duration": 1},
        {"beat": float("nan"), "pitch": 69, "duration": 1},
        {"beat": 0, "pitch": "Z4", "duration": 1},
    ):
        with pytest.raises(diff_notes.NoteError):
            diff.diff(exact("Lead", 5, [bad_note]), view_doc)


def test_validate_notes_checks_ranges_in_constant_time_and_skips_empty_exact_lists(monkeypatch):
    _, view_doc = seen(Host(), level=2)

    def forbid_bars_of(_key):
        raise AssertionError("validate_notes must not expand bar spans")

    monkeypatch.setattr(diff_notes, "bars_of", forbid_bars_of)

    empty_wide = exact("Lead", "-49500-49500", [])
    diff_notes.validate_notes(Context(empty_wide, view_doc, Scope()))

    disjoint_exact = exact("Lead", "-49500-49500", [{"beat": 4, "pitch": 70, "duration": 1}])
    diff_notes.validate_notes(Context(disjoint_exact, view_doc, Scope(bars=(50000, 50010))))
    with pytest.raises(diff_notes.NoteError):
        diff_notes.validate_notes(Context(disjoint_exact, view_doc, Scope(bars=(1, 5))))

    disjoint_rule = rules("Lead", "-49500-49500", grid="1/0")
    diff_notes.validate_notes(Context(disjoint_rule, view_doc, Scope(bars=(50000, 50010))))
    with pytest.raises(diff_notes.NoteError):
        diff_notes.validate_notes(Context(disjoint_rule, view_doc, Scope(bars=(1, 5))))

    monkeypatch.undo()
    assert ids(run(exact("Lead", "5-6", []))) == ["L2.Lead.5.extra[0]"]


def test_filtered_view_file_marks_out_of_scope_tracks_unknown_and_incomplete(tmp_path):
    _, filtered = seen(Host(), level=2, tracks=["Drums"])
    assert filtered["trackFilter"] == ["Drums"]
    view_path = _write_complete_view(tmp_path, "drums-only.json", filtered)

    lead_exact = run(exact("Lead", 5, [lead_bar5()]), viewFile=view_path)
    found = only(lead_exact, "L2.Lead.5.notes")
    assert (found["kind"], found["reason"], found["suggestion"]) == ("unknown", "not_in_file", None)
    assert (
        lead_exact["summary"]["differences"],
        lead_exact["summary"]["unknown"],
        lead_exact["summary"]["complete"],
    ) == (0, 1, False)

    lead_rules = run(rules("Lead", "5", onsetsPerBar=[1, 4]), viewFile=view_path)
    rfound = only(lead_rules, "L2.Lead.5.rules")
    assert (rfound["kind"], rfound["reason"]) == ("unknown", "not_in_file")
    assert lead_rules["summary"]["complete"] is False

    for empty_rule in ({"grid": None}, {"grid": None, "source": "plan"}, {}):
        empty_res = run(rules("Lead", "5", **empty_rule), viewFile=view_path)
        assert empty_res["findings"] == []
        assert empty_res["summary"]["complete"] is True

    star_all = run(exact("*", 5, []), viewFile=view_path)
    assert ids(star_all) == [f"L2.{t}.5.notes" for t in ("Bass", "Keys", "Lead", "Pad")]
    assert all(f["kind"] == "unknown" and f["reason"] == "not_in_file" for f in star_all["findings"])
    assert star_all["summary"]["complete"] is False
    star_drums = run(exact("*", 5, []), viewFile=view_path, tracks=["Drums"])
    assert star_drums["findings"] == []
    assert star_drums["summary"]["complete"] is True

    drums_bar1 = [{"beat": b, "pitch": 36, "duration": 0.25, "velocity": 100} for b in range(4)]
    drums_ok = run(exact("Drums", 1, drums_bar1), viewFile=view_path)
    assert drums_ok["findings"] == []
    assert drums_ok["summary"]["complete"] is True

    layers_unfiltered = run({"intent": 1, "bars": {"1": {"layers": ["Drums"]}}}, viewFile=view_path)
    lf = only(layers_unfiltered, "L1.1.layers")
    assert (lf["kind"], lf["reason"], lf["actual"]) == ("unknown", "not_in_file", ["Pad", "Bass", "Lead"])
    assert layers_unfiltered["summary"]["complete"] is False
    layers_drums = run({"intent": 1, "bars": {"1": {"layers": ["Drums"]}}}, viewFile=view_path, tracks=["Drums"])
    assert layers_drums["findings"] == []
    assert layers_drums["summary"]["complete"] is True

    l0 = run({"intent": 1, "song": {"bpm": 150}, "tracks": {"Lead": {"kind": "instrument"}}}, viewFile=view_path)
    assert l0["findings"] == []
    assert l0["summary"]["complete"] is True


def test_filtered_view_wildcard_does_not_flag_excluded_duplicate_tracks_as_ambiguous(tmp_path):
    host = Host()
    twin = deepcopy(host.rows[4])
    twin["ref"]["id"] = IDS["f"].replace("5", "9")
    host.rows.append(twin)
    twin_clip = deepcopy(host.clips[3])
    twin_clip["ref"]["track"] = deepcopy(twin["ref"])
    host.clips.append(twin_clip)

    _, drums_view = seen(host, level=2, tracks=["Drums"])
    drums_path = _write_complete_view(tmp_path, "dup-drums.json", drums_view)

    star_exact = run(exact("*", 5, []), viewFile=drums_path)
    assert "L0.track.Lead" not in ids(star_exact)
    assert ids(star_exact) == [f"L2.{t}.5.notes" for t in ("Bass", "Keys", "Lead", "Pad")]
    lead_unknown = only(star_exact, "L2.Lead.5.notes")
    assert (lead_unknown["kind"], lead_unknown["reason"]) == ("unknown", "not_in_file")
    assert len(lead_unknown["refs"]["tracks"]) == 2
    assert (
        star_exact["summary"]["differences"],
        star_exact["summary"]["unknown"],
        star_exact["summary"]["complete"],
    ) == (
        0,
        4,
        False,
    )

    star_empty_rule = run(rules("*", "5", grid=None), viewFile=drums_path)
    assert star_empty_rule["findings"] == []
    assert star_empty_rule["summary"]["complete"] is True

    star_scoped = run(exact("*", 5, []), viewFile=drums_path, tracks=["Drums"])
    assert star_scoped["findings"] == []
    assert star_scoped["summary"]["complete"] is True

    explicit_lead = run(exact("Lead", 5, []), viewFile=drums_path)
    ambiguous = only(explicit_lead, "L0.track.Lead")
    assert ambiguous["kind"] == "ambiguous"
    assert len(ambiguous["candidates"]) == 2

    _, lead_view = seen(host, level=2, tracks=["Lead"])
    lead_path = _write_complete_view(tmp_path, "dup-lead.json", lead_view)
    included_star = run(exact("*", 5, []), viewFile=lead_path, tracks=["Lead"])
    assert only(included_star, "L0.track.Lead")["kind"] == "ambiguous"


def test_view_file_rejects_malformed_track_filter_and_non_positive_beats_per_bar(tmp_path):
    _, base = seen(Host(), level=2)
    for name, mutated_view in (
        ("str.json", {**base, "trackFilter": "Drums"}),
        ("empty.json", {**base, "trackFilter": []}),
        ("int.json", {**base, "trackFilter": [1]}),
        ("unknown-track.json", {**base, "trackFilter": ["Nope"]}),
        ("zero-bpb.json", {**base, "song": {**base["song"], "beatsPerBar": 0}}),
    ):
        path = tmp_path / name
        path.write_text(json.dumps(mutated_view), encoding="utf-8")
        with pytest.raises(BridgeError) as exc:
            run({"intent": 1}, viewFile=str(path))
        assert exc.value.error["reason"] == "invalid_file", name


def test_invalid_grid_denominator_and_scale_mode_are_invalid_params():
    for bad_rule in ({"grid": "1/0"}, {"grid": "1/00"}, {"scale": "F:notamode"}):
        doc = rules("Lead", "5", **bad_rule)
        with pytest.raises(BridgeError) as exc:
            run(doc)
        assert exc.value.error["reason"] == "invalid_params"
        env = asyncio.run(invoke("song.diff", {"intent": doc, "originBeat": 4}, Host()))
        assert isinstance(env, Error)
        assert env.error["code"] == "invalid_params"

    silent = Host()
    silent.notes = {name: [] for name in silent.notes}
    with pytest.raises(BridgeError) as exc:
        run(rules("*", "5", grid="1/0"), silent)
    assert exc.value.error["reason"] == "invalid_params"


def test_explicit_null_optional_note_and_rule_fields_behave_like_omitted():
    null_note = [{"beat": 0, "pitch": 69, "duration": 16, "velocity": None, "channel": None}]
    assert run(exact("Lead", 5, null_note))["findings"] == []

    missing_doc = exact(
        "Lead", 5, [lead_bar5(), {"beat": 2, "pitch": 72, "duration": 1, "velocity": None, "channel": None}]
    )
    missing = only(run(missing_doc), "L2.Lead.5.missing[1]")
    assert "velocity" not in missing["expected"]
    assert "channel" not in missing["expected"]
    assert missing["suggestion"]["calls"][0]["params"]["notes"] == [
        {"beat": 2, "pitch": 72, "duration": 1, "velocity": 100}
    ]
    valid(missing)
    assert diff_notes.new_note({"beat": 0, "pitch": 60, "duration": 1, "velocity": None}, 0)["velocity"] == 100
    assert (
        diff_notes.new_note({"beat": 0, "pitch": 60, "duration": 1, "velocity": None}, 0, {"velocity": 77})["velocity"]
        == 77
    )

    looped = looped_drums()
    looped_host_uuid = Host()
    looped_host_uuid.clips, looped_host_uuid.notes = remap(looped.clips, IDS), looped.notes
    null_rules = rules(
        "Drums",
        "1",
        grid=None,
        range=None,
        scale=None,
        onsetsPerBar=None,
        operators=None,
        source=None,
    )
    assert run(null_rules, looped_host_uuid)["findings"] == []

    null_intent = {
        "intent": 1,
        "timeline": None,
        "tolerance": {"onsetBeats": None, "durationBeats": None, "velocity": None},
        "song": {"bpm": None, "timeSignature": None, "key": None, "bars": None},
        "tracks": {"Lead": {"kind": None, "drums": None}},
        "bars": {"1": {"chord": None}},
    }
    assert run(null_intent)["findings"] == []
    assert run({"intent": 1, "tolerance": None})["findings"] == []

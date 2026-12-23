"""The intent schema v1 and song.view format=intent: the view's records as an intent skeleton, over the song fixtures."""

import json
from copy import deepcopy

import pytest
from pydantic import ValidationError
from song_support import SongHost
from song_support import view_run as run

from bitwig_agent.core import shaping, text_views, views
from bitwig_agent.errors import bridge_error
from bitwig_agent.protocol.bundle import export_bundle
from bitwig_agent.protocol.song import INTENT_EXAMPLE, Intent, intent_schema
from bitwig_agent.song import intent


def exported(**args):
    host, out = run(**args)
    return host, out, intent.export(out)


def test_the_example_round_trips_through_the_schema():
    parsed = Intent.model_validate(INTENT_EXAMPLE)
    assert parsed.model_dump(exclude_none=True, by_alias=True, mode="json") == INTENT_EXAMPLE


@pytest.mark.parametrize(
    "bad",
    [
        {},
        {"intent": 2},
        {"intent": 1, "unknown": 1},
        {"intent": 1, "song": {"bpm": 0}},
        {"intent": 1, "bars": {"x": {"chord": "F"}}},
        {"intent": 1, "notes": {"Lead": {"exact": {"5": [{"beat": 0, "pitch": "H4", "duration": 1}]}}}},
        {"intent": 1, "notes": {"Lead": {"rules": {"1-8": {"range": [80, 60]}}}}},
        {"intent": 1, "notes": {"Lead": {"rules": {"1-8": {"operators": "chance"}}}}},
        {"intent": 1, "energy": [{"section": "a", "vsSection": "b", "deltaLu": [4, 1]}]},
        {"intent": 1, "mix": {"Lead": {"automation": [{"parameter": {"device": 0}, "bars": "5-8", "range": [1, 0]}]}}},
    ],
)
def test_the_schema_refuses_what_it_does_not_define(bad):
    with pytest.raises(ValidationError):
        Intent.model_validate(bad)


def test_the_schema_takes_names_and_numbers_for_pitch_and_negative_bars_for_a_lead_in():
    doc = {
        "intent": 1,
        "bars": {"-1-4": {"chord": "Bb/D"}, "0": {"layers": ["Pad"]}},
        "notes": {"*": {"rules": {"1-8": {"operators": "none"}}}},
        "mix": {"Pad": {"sidechain": {"device": "Compressor+", "from": "Drums"}}},
    }
    assert Intent.model_validate(doc).model_dump(exclude_none=True, by_alias=True, mode="json") == doc


def test_the_skeleton_at_level_zero_is_the_song_map():
    _, _, doc = exported(level=0)
    assert doc["timeline"] == {"originBeat": 4}
    assert doc["song"] == {"bpm": 150, "timeSignature": "4/4", "key": "F:ionian", "bars": 8}
    assert doc["sections"] == [{"name": "verse", "bars": "1-4"}, {"name": "pre", "bars": "5-8"}]
    assert doc["tracks"]["Drums"] == {"kind": "instrument", "drums": True}
    assert doc["tracks"]["Band"] == {"kind": "group"}
    assert "bars" not in doc
    assert "notes" not in doc
    Intent.model_validate(doc)


@pytest.mark.usefixtures("music21")
def test_the_skeleton_at_level_one_adds_layers_and_one_chord_per_bar():
    _, _, doc = exported(level=1)
    assert doc["bars"]["5-8"]["layers"] == ["Pad", "Bass", "Lead"]  # Keys is muted: it does not sound
    chords = [doc["bars"][str(b)]["chord"] for b in range(1, 9)]
    assert [c[:2] for c in chords[:3]] == ["F", "Dm", "Bb"]  # the Lead's notes add extensions from bar 5
    Intent.model_validate(doc)


def test_the_skeleton_at_level_two_adds_the_exact_notes_from_the_bar_start():
    _, out, doc = exported(level=2, bars="5-6", tracks=["Lead"])
    lead = doc["notes"]["Lead"]["exact"]
    assert sorted(lead) == ["5"]
    assert all(set(n) <= {"beat", "pitch", "duration", "velocity", "channel"} for ns in lead.values() for n in ns)
    assert lead["5"][0]["beat"] == 0
    Intent.model_validate(doc)
    shown = out["notes"][0]["bars"][0]["notes"]
    assert [n["pitch"] for n in lead["5"]] == [n["pitch"] for n in shown]


def test_a_non_default_channel_is_kept_and_the_default_is_left_out():
    note = {"beat": 1, "pitch": 60, "duration": 1, "velocity": 90, "channel": 3}
    assert intent.note_intent(note)["channel"] == 3
    assert "channel" not in intent.note_intent(note | {"channel": 0})


def test_the_skeleton_is_deterministic_and_identical_in_the_text_form():
    _, out, doc = exported(level=2)
    again = intent.export(deepcopy(out))
    assert json.dumps(doc, sort_keys=True) == json.dumps(again, sort_keys=True)
    assert json.loads(text_views.render("song.view", "intent", out)) == doc


@pytest.mark.usefixtures("music21")
def test_nothing_unreadable_is_locked_as_an_expectation():
    host = SongHost()
    host.fails["notes.get", "Lead pre"] = bridge_error("native_unavailable", "private read", "update the extension")
    _, out = run(host, level=2)
    doc = intent.export(out)
    assert "Lead" not in doc["notes"]
    assert not any("Lead" in e.get("layers", ()) for e in doc["bars"].values())
    assert doc["bars"]["5"]["chord"]
    Intent.model_validate(doc)


def test_a_bar_without_a_chord_has_no_chord_expectation():
    _, out = run(level=1)
    out["bars"][0]["perBar"][0]["chord"] = None
    out["bars"][0]["perBar"][1]["chord"] = {"unknown": "unsupported_platform"}
    doc = intent.export(out)
    assert "1" not in doc["bars"]
    assert "2" not in doc["bars"]


def test_help_prints_the_schema_and_the_bundle_exports_it():
    text = views.help("song.intent")["text"]
    assert "song.view format=intent" in text
    assert json.dumps(intent_schema(), separators=(",", ":"), sort_keys=True) in text
    assert export_bundle()["songIntent"] == intent_schema()
    assert "intent" in views.formats("song.view")


@pytest.mark.parametrize(
    ("bass", "tones", "symbol"),
    [
        ("F", ["F", "A", "C"], "F"),
        ("Bb", ["Bb", "D", "F"], "Bb"),
        ("F", ["D", "F", "A"], "Dm/F"),
        ("Eb", ["Bb", "Eb", "G"], "Eb"),
    ],
)
@pytest.mark.usefixtures("music21")
def test_a_chord_is_written_as_a_symbol_in_the_flat_spelling(bass, tones, symbol):
    assert intent.chord_symbol({"bass": bass, "tones": tones}) == symbol


def test_a_track_name_shared_by_two_tracks_is_never_locked():
    _, out = run(level=2)
    twin = deepcopy(next(t for t in out["tracks"] if t["name"] == "Lead"))
    out["tracks"].append(twin)
    doc = intent.export(out)
    assert "Lead" not in doc["tracks"]
    assert "Lead" not in doc["notes"]
    assert "Pad" in doc["tracks"]
    assert "Pad" in doc["notes"]


@pytest.mark.usefixtures("music21")
def test_a_chord_music21_cannot_name_back_to_the_same_tones_is_not_locked():
    assert intent.chord_symbol({"tones": ["C", "E", "A"], "bass": "A"}) == "Am"
    assert intent.chord_symbol({"tones": ["C", "A", "F"], "bass": "Gb"}) == "F/Gb"
    assert intent.chord_symbol({"tones": ["A", "C"], "bass": "A"}) is None  # "Chord Symbol Cannot Be Identified"
    assert intent.chord_symbol({"tones": ["D", "A", "E", "C", "Gb"], "bass": "Gb"}) is None  # reads back as other tones
    rows = [
        {
            "from": 1,
            "to": 1,
            "layers": [],
            "perBar": [{"bar": 1, "chord": {"name": "x", "bass": "A", "tones": ["A", "C"]}}],
        }
    ]
    assert intent.bar_intents(rows) == {"1": {"layers": []}}


def test_an_export_cut_at_maxnotes_carries_the_cut_and_every_bar_in_it_is_whole():
    _, whole = run(level=2)
    _, cut = run(level=2, maxNotes=8)
    doc = intent.export(cut)
    assert doc["truncated"] == cut["truncated"]
    assert "truncated" not in intent.export(whole)
    shown = {int(b) for v in doc["notes"].values() for b in v["exact"]}
    first_left_out = int(cut["truncated"]["nextBars"].split("-")[0])
    assert shown
    assert max(shown) < first_left_out
    full = {t["track"]: {b["bar"]: len(b["notes"]) for b in t["bars"]} for t in whole["notes"]}
    for track, bars in doc["notes"].items():
        for bar, notes in bars["exact"].items():
            assert len(notes) == full[track][int(bar)]  # a bar is all of its notes or absent
    parsed = Intent.model_validate(doc).truncated
    assert parsed is not None
    assert parsed.nextBars == cut["truncated"]["nextBars"]


def test_tracks_sharing_a_name_are_left_out_and_named_with_their_ids_in_a_warning():
    _, out = run()
    twin = {**out["tracks"][1], "ref": {**out["tracks"][1]["ref"], "id": "twin-id"}}
    out["tracks"].append(twin)
    doc = intent.export(out)
    assert "Pad" not in doc["tracks"]
    assert "Bass" in doc["tracks"]
    Intent.model_validate(doc)
    shaped = shaping.apply("song.view", out, shaping.Shape("intent"))
    (warning,) = shaped.warnings
    assert warning["warning"] == "tracks_omitted"
    assert f"'Pad': {out['tracks'][1]['ref']['id']}, twin-id" in warning["message"]


def test_the_intent_of_distinct_track_names_has_no_warning():
    _, out = run()
    assert shaping.apply("song.view", out, shaping.Shape("intent")).warnings == ()


def test_sub_half_bar_section_is_omitted_instead_of_emitting_inverted_range():
    _, out = run(level=0)
    out["sections"].append(
        {
            "name": "tiny",
            "marker": {"kind": "marker", "id": "m-tiny"},
            "startBar": 5.0,
            "bars": 0.25,
        }
    )
    doc = intent.export(out)
    assert [s["name"] for s in doc["sections"]] == ["verse", "pre"]
    Intent.model_validate(doc)


def test_unnamed_device_automation_lane_exports_id_and_skips_unidentifiable_lanes():
    chain = [{"index": 0, "name": "Polymer"}]
    by_index = {0: chain[0]}
    unnamed = {"name": None, "target": {"owner": {"kind": "device", "index": 0}, "id": "CONTENTS/PID1a"}}
    assert intent.parameter_intent(unnamed, by_index, chain, []) == {"device": "Polymer", "id": "CONTENTS/PID1a"}
    empty_name = {"name": "", "target": {"owner": {"kind": "device", "index": 0}, "id": "CONTENTS/PID1a"}}
    assert intent.parameter_intent(empty_name, by_index, chain, []) == {"device": "Polymer", "id": "CONTENTS/PID1a"}
    no_id = {"name": None, "target": {"owner": {"kind": "device", "index": 0}}}
    assert intent.parameter_intent(no_id, by_index, chain, []) is None
    assert intent.parameter_intent(unnamed, by_index, None, []) is None
    assert intent.parameter_intent(unnamed, {}, chain, []) is None

"""analysis_tree classification: group-first roles, the ungrouped fallback and the drum taxonomy."""

import pytest

from bitwig_agent.analysis.sections import ConstantMeter
from bitwig_agent.analysis_tree import classify, taxonomy
from bitwig_agent.analysis_tree.classify import Member, Role
from bitwig_agent.project_analysis.model import Device, Note, Song, Track, TrackChain


def ref(i, name=None):
    return {"kind": "track", "id": i, "name": name or i}


# Taxonomy


@pytest.mark.parametrize(
    ("name", "category"),
    [
        ("Kick", "kick"),
        ("v9 Kick", "kick"),
        ("Stomp", "kick"),
        ("OpenHat", "hats"),
        ("Hi Hat", "hats"),
        ("Claps", "snare_clap"),
        ("Rim", "snare_clap"),
        ("Shaker", "hats"),
        ("Cabasa", "hats"),
        ("Crash", "cymbals"),
        ("Tom", "toms"),
        ("Marimba", "perc"),
        ("HH closed", "hats"),
        ("Snare Hat", None),  # two categories
        ("Pad", None),
        ("", None),
    ],
)
def test_names_point_at_one_category_or_none(name, category):
    assert taxonomy.from_name(name) == category


def test_general_midi_keys_map_to_categories_and_unknown_keys_to_perc():
    keys = {35: "kick", 36: "kick", 37: "snare_clap", 38: "snare_clap", 39: "snare_clap", 42: "hats", 46: "hats"}
    keys |= {49: "cymbals", 51: "cymbals", 41: "toms", 50: "toms", 56: "perc", 60: "perc"}
    assert {k: taxonomy.from_gm(k) for k in keys} == keys
    assert set(taxonomy.categories()) >= set(keys.values())


def test_evidence_combines_by_rank_and_confidence():
    combine = taxonomy.combine
    assert combine([]) == taxonomy.Classified("unclassified", "low", None)
    assert combine([("name", "kick"), ("gm", "kick")]) == taxonomy.Classified("kick", "high", "name")
    assert combine([("name", "kick"), ("gm", "perc")]) == taxonomy.Classified("kick", "medium", "name")
    assert combine([("gm", "perc")]) == taxonomy.Classified("perc", "low", "gm")
    assert combine([("features", "hats")]) == taxonomy.Classified("hats", "low", "features")
    assert combine([("features", "hats"), ("gm", "hats")]).confidence == "high"
    assert combine([("override", "kick"), ("name", "perc")]) == taxonomy.Classified("kick", "medium", "override")
    assert combine([("override", "kick"), ("override", "toms")]) == taxonomy.Classified(
        "unclassified", "low", "override"
    )
    assert combine([("name", "hats"), ("name", "perc")]).category == "hats"  # first listed of a rank wins


def test_a_drum_track_is_named_by_its_track_then_its_devices_and_an_override_wins():
    kick = Member("k", "Kick", devices=("v9 Kick",))
    assert classify.drum_category(kick) == taxonomy.Classified("kick", "high", "name")
    assert classify.drum_category(Member("p", "Perc", devices=("v9 Clap",))).category == "perc"
    assert classify.drum_category(Member("x", "Layer", devices=("v9 Clap",))).category == "snare_clap"
    assert classify.drum_category(Member("x", "Layer"), "toms") == taxonomy.Classified("toms", "high", "override")
    assert classify.drum_category(Member("x", "Layer")).category == "unclassified"


# Roles


def roles(*members, overrides=None):
    return classify.classify(members, overrides)


def test_group_names_decide_and_their_tracks_inherit_at_high_confidence():
    out = roles(
        Member("d", "Drums", group=True),
        Member("k", "Kick", parent="d"),
        Member("x", "Thing", parent="d", median_pitch=30, polyphony=1.0),  # notes do not argue with the group
    )
    assert out["d"] == Role("drums", "high", "name", "d")
    assert out["k"] == Role("drums", "high", "group", "d")
    assert out["x"] == Role("drums", "high", "group", "d")


def test_the_nearest_classified_group_wins_and_an_unclassified_group_defers():
    out = roles(
        Member("m", "Music", group=True),  # no role token
        Member("b", "Bass Bus", group=True, parent="m"),
        Member("s", "Sub", parent="b"),
        Member("l", "Lead", parent="m"),
        Member("n", "Noise", group=True, parent="b"),  # no token: takes Bass's
        Member("w", "Thing", parent="n"),
    )
    assert out["m"] == classify.UNCLASSIFIED
    assert out["s"].role == "bass"
    assert out["s"].source == "group"
    assert out["l"] == Role("lead", "medium", "name")  # in an unclassified group: the fallback
    assert out["w"] == Role("bass", "high", "group", "b")
    assert out["n"].role == "bass"


def test_an_override_wins_over_names_and_groups():
    out = roles(
        Member("g", "Drums", group=True),
        Member("t", "Shaker", parent="g"),
        Member("u", "Mystery"),
        overrides={"t": "fx", "u": "vocals", "g": "bass"},
    )
    assert out["g"] == Role("bass", "high", "override", "g")
    assert out["t"] == Role("fx", "high", "override")
    assert out["u"] == Role("vocals", "high", "override")


def test_an_ungrouped_track_routed_into_a_role_group_is_a_medium_member():
    out = roles(Member("g", "Bass", group=True), Member("t", "Stuff", feeds="g"), Member("o", "Stuff", feeds="zz"))
    assert out["t"] == Role("bass", "medium", "routing", "g")
    assert out["o"] == classify.UNCLASSIFIED


def test_the_fallback_goes_device_then_name_then_notes_and_never_beyond_medium():
    out = roles(
        Member("a", "Anything", drums=True, median_pitch=30, polyphony=1.0),
        Member("b", "Bass Bus"),
        Member("c", "Bass Drum"),  # two roles: no name verdict
        Member("v", "Lead Vox"),  # two roles
        Member("e", "Whoosh FX"),
        Member("h", "Kick"),
        Member("n1", "n1", median_pitch=36, polyphony=1.0),
        Member("n2", "n2", median_pitch=64, polyphony=1.2),
        Member("n3", "n3", median_pitch=55, polyphony=3.2),
        Member("n4", "n4", median_pitch=55, polyphony=1.0),  # mid register, one voice
        Member("n5", "n5", median_pitch=55, polyphony=2.0),  # between mono and chordal
        Member("n6", "n6"),  # no notes
    )
    assert out["a"] == Role("drums", "medium", "device")
    assert out["b"] == Role("bass", "medium", "name")
    assert out["c"] == classify.UNCLASSIFIED
    assert out["v"] == classify.UNCLASSIFIED
    assert out["e"] == Role("fx", "medium", "name")
    assert out["h"] == Role("drums", "medium", "name")
    assert [out[k] for k in ("n1", "n2", "n3")] == [
        Role("bass", "low", "notes"),
        Role("lead", "low", "notes"),
        Role("harmony", "low", "notes"),
    ]
    assert [out[k] for k in ("n4", "n5", "n6")] == [classify.UNCLASSIFIED] * 3
    assert all(r.confidence in (None, "low", "medium", "high") and r.confidence != "high" for r in out.values())


# The song adapter


def chain(i, kind="instrument", parent=None, output=None, devices=()):
    return TrackChain(
        ref(i),
        kind,
        None if parent is None else ref(parent),
        output,
        tuple(Device({"id": f"{i}-{d}"}, d, "native", (), ()) for d in devices),
    )


def test_members_read_groups_routing_devices_and_register_from_a_song():
    low = tuple(Note(i, 1, 36, 90) for i in range(4))
    chord = tuple(Note(0, 4, p, 90) for p in (60, 64, 67))
    tracks = (
        Track("bass", "Bass", "instrument", low),
        Track("keys", "Keys", "instrument", chord),
        Track("dm", "Perc", "instrument", low, drums=True),
        Track("audio", "Vox", "audio", ()),
    )
    chains = (
        chain("grp", "group"),
        chain("bass", parent="grp", output={"entry": {"track": ref("grp")}}),
        chain("keys", output={"entry": {"track": ref("grp")}}),
        chain("dm", devices=("Drum Machine",)),
        chain("audio", "audio", output={"name": "Master"}),
        chain("ret", "effect"),
        chain("mst", "master"),
    )
    song = Song(tracks, (), ConstantMeter(4.0), None, 4.0, chains=chains)
    got = {m.id: m for m in classify.members(song)}
    assert set(got) == {"grp", "bass", "keys", "dm", "audio"}
    assert got["grp"].group
    assert got["bass"].parent == "grp"
    assert got["bass"].feeds == "grp"
    assert (got["bass"].median_pitch, got["bass"].polyphony) == (36, 1.0)
    assert got["keys"].polyphony == 3.0
    assert got["keys"].feeds == "grp"
    assert got["dm"].drums
    assert got["dm"].devices == ("Drum Machine",)
    assert got["dm"].median_pitch is None
    assert got["audio"].feeds is None
    assert got["audio"].median_pitch is None
    assert classify.classify(got.values())["dm"] == Role("drums", "medium", "device")

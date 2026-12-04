"""song.view levels 0 and 1: the bar-anchored view, its determinism and its fail-closed reads, over a fake host that
answers the way the native reads do (creation-order clips, native_unavailable for a private read)."""

import asyncio
import random
from copy import deepcopy

import pytest
from fakes import ReadsProject, track_ref

from bitwig_agent.core import views
from bitwig_agent.core.invoke import Error, Result, invoke
from bitwig_agent.errors import BridgeError, bridge_error
from bitwig_agent.protocol import validate_call
from bitwig_agent.song import view
from bitwig_agent.song.text import chord_text, grid_line, key_text, render, song_line

TRIADS = {"F": (53, 57, 60), "Dm": (50, 53, 57), "Bb": (46, 50, 53), "C": (48, 52, 55)}
PROGRESSION = ["F", "Dm", "Bb", "C", "Dm", "Bb", "C", "F"]


def clip(track, name, start, length, kind="instrument"):
    ref = {"kind": "clip", "track": track, "lane": "main", "start": start, "name": name}
    return {
        "ref": ref,
        "name": name,
        "start": start,
        "length": length,
        "kind": kind,
        "loopEnabled": False,
        "playStart": 0,
    }


def chord_notes():
    return [
        {"beat": 4 * bar, "pitch": pitch, "velocity": 90, "duration": 4}
        for bar, chord in enumerate(PROGRESSION)
        for pitch in TRIADS[chord]
    ]


def point(beat, display):
    return {"beat": beat, "value": 0.5, "display": display, "interpolation": "hold"}


def bpm_point(beat, bpm):
    return {"beat": beat, "value": (bpm - 20) / 646, "display": f"{bpm:g} bpm", "interpolation": "hold"}


class SongHost(ReadsProject):
    """An 8-bar project, song bar 1 at beat 4 (a one-bar lead-in): Band group > Pad, Bass, Drums, Lead from bar 5, a
    muted Keys track and a track without clips."""

    def __init__(self, shuffle=None):
        group, pad, bass, drums, lead, keys, fx = (
            track_ref("g", "Band"),
            track_ref("p", "Pad"),
            track_ref("b", "Bass"),
            track_ref("d", "Drums"),
            track_ref("l", "Lead"),
            track_ref("k", "Keys"),
            track_ref("f", "FX"),
        )
        self.calls = []
        self.fails = {}
        self.rows = [
            {"ref": group, "type": "Group", "isGroup": True, "parent": None, "mute": False},
            {"ref": pad, "type": "Instrument", "parent": group, "mute": False},
            {"ref": bass, "type": "Instrument", "parent": group, "mute": False},
            {"ref": drums, "type": "Instrument", "parent": group, "mute": False},
            {"ref": lead, "type": "Instrument", "parent": None, "mute": False},
            {"ref": keys, "type": "Instrument", "parent": None, "mute": True},
            {"ref": fx, "type": "Effect", "parent": None, "mute": False},
        ]
        self.clips = [
            clip(pad, "Pad", 4, 32),
            clip(bass, "Bass", 4, 32),
            clip(drums, "beat", 4, 16),
            clip(lead, "Lead pre", 20, 16),
            clip(keys, "Keys", 4, 32),
        ]
        self.notes = {
            "Pad": chord_notes(),
            "Bass": [
                {"beat": 4 * i, "pitch": TRIADS[c][0] - 12, "velocity": 100, "duration": 4}
                for i, c in enumerate(PROGRESSION)
            ],
            "beat": [{"beat": b, "pitch": 36, "velocity": 100, "duration": 0.25} for b in range(16)],
            "Lead pre": [{"beat": 0, "pitch": 69, "velocity": 100, "duration": 16}],
            "Keys": [{"beat": 0, "pitch": 40, "velocity": 100, "duration": 32}],
        }
        self.lanes = {"tempo": [bpm_point(0, 150)], "timeSignature": [point(0, "4/4")]}
        self.key = {
            "root": {"value": 5, "label": "F"},
            "scale": {"value": 2741, "label": "Major"},
            "scaleName": "major",
        }
        if shuffle is not None:
            rng = random.Random(shuffle)
            rng.shuffle(self.clips)
            for rows in self.notes.values():
                rng.shuffle(rows)

    async def read(self, method, params, timeout_ms=5000):
        self.calls.append(method)
        if method in self.fails:
            raise self.fails[method]
        if method == "tracks.list":
            return {"tracks": self.rows, "window": {"complete": True}, "tree": {"complete": True}}
        if method == "arranger.list":
            return {
                "clips": deepcopy(self.clips),
                "markers": [
                    {"ref": {"kind": "marker", "index": 0, "name": "verse", "beat": 4}, "name": "verse", "beat": 4},
                    {"ref": {"kind": "marker", "index": 1, "name": "pre", "beat": 20}, "name": "pre", "beat": 20},
                ],
                "markersComplete": True,
                "tempo": 150,
                "timeSignature": "4/4",
                "window": {"complete": True},
            }
        if method == "notes.get":
            name = params["target"]["name"]
            if ("notes.get", name) in self.fails:
                raise self.fails["notes.get", name]
            return {"notes": deepcopy(self.notes[name]), "complete": True}
        if method == "devices.list":
            names = {"d": ["Drum Machine"]}.get(params["target"]["id"], ["Polysynth"])
            return {"devices": [{"name": n} for n in names]}
        if method == "automation.points.get":
            return {"points": self.lanes[params["target"]["id"]], "truncated": False}
        if method == "project.key.get":
            return self.key
        raise AssertionError(method)


async def call(args, host=None):
    return await invoke("song.view", args, host or SongHost())  # type: ignore[arg-type]


def run(host=None, **args):
    host = host or SongHost()
    args.setdefault("originBeat", 4)
    result = asyncio.run(view.handle(host, args, 5000))
    return host, result


def test_the_song_map_reads_tempo_meter_keys_sections_and_every_track():
    _, out = run()
    song = out["song"]
    assert (song["bpm"], song["timeSignature"], song["beatsPerBar"], song["originBeat"], song["bars"]) == (
        150,
        "4/4",
        4,
        4,
        8,
    )
    assert song["key"]["declared"] == {"root": "F", "scale": "Major", "scaleName": "major", "spec": "F:ionian"}
    assert song["key"]["estimated"]["metric"] == "project.harmony"
    assert [(s["name"], s["startBar"], s["bars"], s["multipleOf"]) for s in out["sections"]] == [
        ("(start)", 0, 1, 1),
        ("verse", 1, 4, 4),
        ("pre", 5, 4, 4),
    ]
    assert out["sections"][2]["marker"]["name"] == "pre"
    assert [(t["name"], t["type"], t["parent"], t["mute"], t.get("drums")) for t in out["tracks"]] == [
        ("Band", "Group", None, False, None),
        ("Pad", "Instrument", "Band", False, False),
        ("Bass", "Instrument", "Band", False, False),
        ("Drums", "Instrument", "Band", False, True),
        ("Lead", "Instrument", None, False, False),
        ("Keys", "Instrument", None, True, False),
        ("FX", "Effect", None, False, None),
    ]


def test_the_bar_grid_merges_equal_neighbours_with_layers_clip_refs_chords_and_onsets():
    _, out = run()
    ranges = out["bars"]
    assert [(r["from"], r["to"], r["section"], [layer["track"] for layer in r["layers"]]) for r in ranges] == [
        (1, 4, "verse", ["Pad", "Bass", "Drums", "Keys"]),
        (5, 8, "pre", ["Pad", "Bass", "Lead", "Keys"]),
    ]
    first = ranges[0]["layers"][0]
    assert first["ref"] == track_ref("p", "Pad")
    assert [c["name"] for c in first["clips"]] == ["Pad"]
    assert ranges[0]["layers"][3]["mute"] is True
    assert "mute" not in first
    assert [(b["bar"], b["chord"]["bass"]) for b in ranges[0]["perBar"]] == [(1, "F"), (2, "D"), (3, "Bb"), (4, "C")]
    assert (
        ranges[0]["perBar"][0]["onsetsPerBeat"] == 2.0
    )  # a kick on every beat, three chord tones and a bass: 8 over 4
    assert out["barRange"] == {"from": 1, "to": 8, "songBars": [1, 8], "clamped": False}


def test_muted_tracks_are_shown_and_flagged_while_the_metrics_leave_them_out():
    _, out = run()
    assert out["source"]["excluded"] == [{"track": "Keys", "reason": "muted", "from": "metrics"}]
    assert out["bars"][0]["perBar"][0]["onsetsPerBeat"] == 2.0  # the muted Keys note is not counted


def test_bars_and_tracks_page_the_grid_and_a_range_outside_the_song_is_refused():
    _, out = run(bars="6-7", tracks=["Lead"])
    assert [(r["from"], r["to"], [layer["track"] for layer in r["layers"]]) for r in out["bars"]] == [(6, 7, ["Lead"])]
    assert out["barRange"] == {"from": 6, "to": 7, "songBars": [1, 8], "clamped": False}
    assert run(bars={"from": 7, "to": 20})[1]["barRange"]["clamped"] is True
    assert run(bars="8")[1]["barRange"]["from"] == 8
    with pytest.raises(BridgeError, match="bars 9-12 lie outside the song: the song has bars 1-8"):
        run(bars="9-12")
    with pytest.raises(BridgeError, match="No track named"):
        run(tracks=["Nope"])


def test_level_zero_leaves_the_grid_out():
    _, out = run(level=0)
    assert "bars" not in out
    assert "barRange" not in out
    assert out["level"] == 0


def test_the_same_state_gives_the_same_bytes_whatever_order_the_host_lists_its_events():
    first = run()[1]
    for seed in range(4):
        shuffled = run(SongHost(shuffle=seed))[1]
        assert view.canonical(shuffled) == view.canonical(first)
        assert shuffled["source"]["viewHash"] == first["source"]["viewHash"]
    assert run(bars="1-2")[1]["source"]["viewHash"] != first["source"]["viewHash"]


def test_a_changed_project_changes_the_hash():
    host = SongHost()
    host.lanes["tempo"] = [bpm_point(0, 151)]
    assert run(host)[1]["source"]["viewHash"] != run()[1]["source"]["viewHash"]


def test_reads_are_counted_once_each():
    host, out = run()
    assert out["source"]["reads"] == {
        "total": len(host.calls),
        "byMethod": {
            "arranger.list": 1,
            "automation.points.get": 2,
            "devices.list": 5,
            "notes.get": 5,
            "project.key.get": 1,
            "tracks.list": 1,
        },
    }


def test_an_unreadable_declared_key_is_unknown_not_empty():
    host = SongHost()
    host.fails["project.key.get"] = bridge_error("native_unavailable", "no name table", "update the extension")
    _, out = run(host)
    assert out["song"]["key"]["declared"] == {"unknown": "native_unavailable"}
    assert out["source"]["complete"] is False
    assert out["source"]["unknown"] == [
        {
            "element": "declaredKey",
            "method": "project.key.get",
            "reason": "native_unavailable",
            "next": "update the extension",
        }
    ]


def test_an_unreadable_clip_is_an_unknown_layer_and_listed_never_an_empty_one():
    host = SongHost()
    host.fails["notes.get", "Lead pre"] = bridge_error("native_unavailable", "private read", "update the extension")
    _, out = run(host)
    assert out["source"]["complete"] is False
    entry = out["source"]["unknown"][0]
    assert (entry["element"], entry["track"], entry["reason"], entry["next"]) == (
        "clipNotes",
        "Lead",
        "native_unavailable",
        "update the extension",
    )
    assert (entry["startBeat"], entry["endBeat"]) == (20, 36)
    lead = [layer for r in out["bars"] for layer in r["layers"] if layer["track"] == "Lead"]
    assert lead
    assert all(layer["unknown"] == "notes" and layer["clips"] == [] for layer in lead)


@pytest.mark.parametrize("method", ["tracks.list", "arranger.list"])
def test_a_failing_backbone_read_is_the_error_it_answered_with_its_next(method):
    host = SongHost()
    host.fails[method] = bridge_error("native_unavailable", "no arrangement", "update the extension")
    with pytest.raises(BridgeError) as error:
        run(host)
    assert error.value.error["reason"] == "native_unavailable"
    assert error.value.error["next"] == "update the extension"


def test_a_cut_note_list_and_an_unreadable_lane_make_the_source_incomplete():
    host = SongHost()
    host.fails["automation.points.get"] = bridge_error("native_unavailable", "lane", "update the extension")
    out = run(host)[1]
    assert out["source"]["complete"] is False
    assert {u["element"] for u in out["source"]["unknown"]} == {"tempoLane", "timeSignatureLane"}


def test_chords_are_unknown_without_the_analysis_extra(monkeypatch):
    def refuse(heard, args):
        if "harmony" in args["metrics"]:
            raise bridge_error("unsupported_platform", "needs the analysis extra: pip install 'bitwig-agent[analysis]'")
        return real(heard, args)

    real = view.analyze.analyze
    monkeypatch.setattr(view.analyze, "analyze", refuse)
    out = run()[1]
    assert out["song"]["key"]["estimated"] == {"unknown": "unsupported_platform"}
    assert out["bars"][0]["perBar"][0]["chord"] == {"unknown": "unsupported_platform"}
    assert out["source"]["complete"] is False
    assert out["source"]["unknown"][0]["element"] == "chords"
    monkeypatch.setattr(
        view.analyze, "analyze", lambda heard, args: (_ for _ in ()).throw(bridge_error("invalid_params", "x"))
    )
    with pytest.raises(BridgeError):
        run()


def test_a_custom_scale_has_no_spec_and_a_silent_song_has_no_estimated_key():
    host = SongHost()
    host.key = {"root": {"label": "D"}, "scale": {"label": None}, "scaleName": "custom [0, 2]"}
    host.notes = {name: [] for name in host.notes}
    out = run(host)[1]
    assert out["song"]["key"]["declared"] == {"root": "D", "scale": None, "scaleName": "custom [0, 2]"}
    assert out["song"]["key"]["estimated"] is None
    assert [c["chord"] for r in out["bars"] for c in r["perBar"]] == [None] * 8


def test_a_call_goes_through_the_registry_and_the_text_view_is_read_only_and_stable():
    assert validate_call("song.view", {"bars": "5-8", "level": 0})[0] == {"bars": "5-8", "level": 0}
    assert validate_call("song.view", {"bars": {"from": 2, "to": 3}})[0] == {"bars": {"from": 2, "to": 3}}
    for bad, field in (
        ({"bars": "8-5"}, "bars"),
        ({"bars": "x"}, "bars"),
        ({"bars": {"from": 3, "to": 2}}, "bars"),
        ({"level": 3}, "level"),
        ({"tracks": []}, "tracks"),
    ):
        with pytest.raises(ValueError, match=field):
            validate_call("song.view", bad)
    assert "text" in views.formats("song.view")
    result = asyncio.run(call({"originBeat": 4}))
    assert isinstance(result, Result)
    assert result.result["source"]["viewHash"]
    errored = asyncio.run(call({"bars": "99"}))
    assert isinstance(errored, Error)
    assert errored.error["reason"] == "invalid_params"


def test_the_text_view_is_a_stable_read_only_rendering_of_the_records():
    out = run()[1]
    text = render(out)
    assert render(run(SongHost(shuffle=3))[1]) == text
    lines = text.splitlines()
    assert lines[0] == f"# L0  song.view level=1 originBeat=4  viewHash {out['source']['viewHash'][:12]}  complete"
    assert lines[1] == "song: 150 bpm  4/4  F:ionian (declared)  F:ionian (estimated)  8 bars"
    assert lines[2] == "sections: (start) 0-0 (1 bars, x1) · verse 1-4 (4 bars, x4) · pre 5-8 (4 bars, x4)"
    assert lines[3] == (
        "tracks: Band Group · Pad Instrument in Band · Bass Instrument in Band · Drums Instrument drums in Band"
        " · Lead Instrument · Keys Instrument muted · FX Effect"
    )
    assert lines[4] == "# L1  bars | section | chords (bar by bar) | layers | onsets/beat"
    assert lines[5].startswith("1-4  verse  F-major triad (I)  D-minor triad (vi)")
    assert "Keys[muted]" in lines[5]
    assert lines[-1].startswith("read-only: write with notes.set")
    assert lines[-1].endswith("never with this text")
    assert render(run(level=0)[1]).count("# L1") == 0


def test_the_text_view_names_what_it_could_not_read():
    host = SongHost()
    host.fails["project.key.get"] = bridge_error("native_unavailable", "x", "update the extension")
    host.fails["notes.get", "Lead pre"] = bridge_error("native_unavailable", "x")
    host.lanes["tempo"] = [bpm_point(0, 100), bpm_point(16, 120)]
    text = render(run(host)[1])
    assert "tempo 0@100 16@120" in text
    assert "unknown (native_unavailable)" in text
    assert "incomplete" in text
    assert "Lead[unknown]" in text
    assert "unknown: declaredKey (project.key.get): native_unavailable; next: update the extension" in text
    assert "unknown: Lead (notes.get): native_unavailable\n" in text


def test_the_text_view_has_a_form_for_every_absent_or_unknown_piece():
    host = SongHost()
    host.notes = {name: [] for name in host.notes}
    host.clips = []
    out = run(host)[1]
    text = render(out)
    assert "(silent)" in text
    assert [layer for r in out["bars"] for layer in r["layers"]] == []
    assert "(no whole bar)" in render({**out, "bars": []})
    silent = {"bar": 1, "chord": None, "onsetsPerBeat": 0.0}
    unread = {"bar": 2, "chord": {"unknown": "unsupported_platform"}, "onsetsPerBeat": 0.0}
    row: dict = {"from": 1, "to": 2, "section": None, "layers": [], "perBar": [silent, unread]}
    assert grid_line(row) == "1-2  -  -  ?  (silent)  0.00"
    assert grid_line({**row, "to": 1, "perBar": [silent]}).startswith("1  -  -  (silent)")
    named = {"name": "x", "bass": "C", "tones": ["C"]}
    assert chord_text(named) == "x"
    song = {
        "bpm": None,
        "timeSignature": None,
        "bars": 2,
        "key": {"declared": {"root": "D", "scale": None}, "estimated": None},
    }
    assert song_line(song) == "song: tempo ?  ?/?  D None (declared)  estimated none  2 bars"
    assert key_text("estimated", {"unknown": "no"}) == "estimated unknown (no)"


def looped_drums():
    """Drums as a 4-beat pattern looped over bars 1-4, with a chance note, a spread note and one off the 1/64 grid."""
    host = SongHost()
    drums = next(c for c in host.clips if c["name"] == "beat")
    drums |= {"loopEnabled": True, "loop": {"start": 0, "length": 4}}
    host.notes["beat"] = [
        {"beat": 0, "pitch": 36, "velocity": 100, "duration": 0.25},
        {"beat": 1, "pitch": 42, "velocity": 80, "duration": 0.25, "chance": 0.5},
        {"beat": 2, "pitch": 38, "velocity": 100, "duration": 0.25, "velocitySpread": 0.2},
        {"beat": 3.0234375, "pitch": 42, "velocity": 100, "duration": 0.25},
    ]
    return host


def test_level_two_lists_each_tracks_notes_by_bar_with_clip_content_beat_and_pass():
    out = run(level=2, tracks=["Lead", "Keys"])[1]
    lead, keys = out["notes"]
    assert lead["track"] == "Lead"
    assert lead["ref"] == track_ref("l", "Lead")
    assert "mute" not in lead
    assert keys["mute"] is True
    assert [(e["bar"], len(e["notes"])) for e in lead["bars"]] == [(5, 1)]
    note = lead["bars"][0]["notes"][0]
    assert (note["beat"], note["pitch"], note["duration"], note["velocity"], note["channel"]) == (0, 69, 16, 100, 0)
    assert (note["clip"]["name"], note["contentBeat"], note["pass"], note["alias"]) == ("Lead pre", 0, 0, None)
    assert out["bars"]
    assert out["source"]["viewHash"]
    assert out["offGrid"] == []
    assert "truncated" not in out


def test_a_looped_clip_names_the_pass_each_note_plays_in_and_operators_and_off_grid_notes_show():
    _, out = run(looped_drums(), level=2, tracks=["Drums"])
    drums = out["notes"][0]
    assert [e["bar"] for e in drums["bars"]] == [1, 2, 3, 4]
    assert [{n["pass"] for n in e["notes"]} for e in drums["bars"]] == [{0}, {1}, {2}, {3}]
    first = drums["bars"][0]["notes"]
    assert [(n["beat"], n["pitch"]) for n in first] == [(0, 36), (1, 42), (2, 38), (3.0234375, 42)]
    assert first[1]["chance"] == 0.5
    assert first[2]["velocitySpread"] == 0.2
    assert "chance" not in first[0]
    assert {n["contentBeat"] for e in drums["bars"] for n in e["notes"]} == {0, 1, 2, 3.0234375}
    assert [(g["bar"], g["beat"]) for g in out["offGrid"]] == [(b, 3.0234375) for b in (1, 2, 3, 4)]


def test_notes_are_cut_at_a_bar_line_past_max_notes_and_say_which_bars_were_left_out():
    out = run(level=2, tracks=["Pad"], maxNotes=7)[1]
    assert [e["bar"] for e in out["notes"][0]["bars"]] == [1, 2]
    assert out["truncated"] == {"shown": 6, "total": 24, "nextBars": "3-8"}
    one = run(level=2, tracks=["Pad"], maxNotes=1)[1]
    assert one["truncated"]["shown"] == 3
    assert one["truncated"]["nextBars"] == "2-8"
    last = run(level=2, tracks=["Pad"], bars="7-8", maxNotes=3)[1]
    assert last["truncated"] == {"shown": 3, "total": 6, "nextBars": "8"}


def test_an_unreadable_clip_is_listed_on_its_track_at_level_two_never_as_no_notes():
    host = SongHost()
    host.fails["notes.get", "Lead pre"] = bridge_error("native_unavailable", "private read", "update the extension")
    out = run(host, level=2, tracks=["Lead"])[1]
    lead = out["notes"][0]
    assert lead["bars"] == []
    assert lead["unknown"] == [
        {"clip": lead["unknown"][0]["clip"], "startBeat": 20, "endBeat": 36, "reason": "native_unavailable"}
    ]
    assert run(host, level=2, tracks=["Lead"], bars="1-2")[1]["notes"] == []


def test_level_two_is_deterministic_under_shuffled_events():
    first = run(looped_drums(), level=2)[1]
    for seed in range(3):
        host = looped_drums()
        rng = random.Random(seed)
        rng.shuffle(host.clips)
        rng.shuffle(host.notes["beat"])
        assert run(host, level=2)[1]["source"]["viewHash"] == first["source"]["viewHash"]


def test_the_text_view_lists_notes_with_names_operators_passes_and_off_grid_onsets():
    out = run(looped_drums(), level=2, tracks=["Drums", "Lead"], maxNotes=9)[1]
    text = render(out)
    assert 'clip "beat" at 4' in text
    assert "60 = C4" in text
    assert "|1| C2@1:0.25 F#2@2:0.25!80?0.5 D2@3:0.25~0.2 F#2@4.0234375:0.25" in text
    assert "|2 pass 1| C2@1:0.25" in text
    assert "off-grid: Drums bar 1 F#2 at beat 4.0234375 (song beat 7.0234375)" in text
    assert "truncated: 8 of 17 notes shown; next bars 3-5" in text
    assert "#L2" not in text
    assert text.index("# L1") < text.index("# L2")
    assert "pass" not in render(run(level=2, tracks=["Lead"])[1])


def test_level_two_arguments_validate():
    assert validate_call("song.view", {"level": 2, "maxNotes": 10})[0] == {"level": 2, "maxNotes": 10}
    with pytest.raises(ValueError, match="maxNotes"):
        validate_call("song.view", {"maxNotes": 0})


class EndMarkerHost(SongHost):
    """The 8-bar song with an End marker at its end beat and a Count-in marker before its first note."""

    async def read(self, method, params, timeout_ms=5000):
        out = await super().read(method, params, timeout_ms)
        if method == "arranger.list":
            extra = [("Count-in", 0), ("End", 36)]
            out["markers"] += [
                {"ref": {"kind": "marker", "index": 2 + i, "name": n, "beat": b}, "name": n, "beat": b}
                for i, (n, b) in enumerate(extra)
            ]
        return out


def test_the_view_lists_every_cue_marker_by_beat_also_those_that_are_no_section():
    out = asyncio.run(view.handle(EndMarkerHost(), {"level": 0, "originBeat": 4}, 5000))
    assert [(m["name"], m["startBeat"], m["marker"]["index"]) for m in out["markers"]] == [
        ("Count-in", 0, 2),
        ("verse", 4, 0),
        ("pre", 20, 1),
        ("End", 36, 3),
    ]
    assert "End" not in [s["name"] for s in out["sections"]]

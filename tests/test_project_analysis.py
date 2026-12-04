"""project.analyze: the neutral song model, its acquisition from the host and from MIDI, and every project metric."""

import asyncio
from dataclasses import replace

import mido
import pytest
from fakes import track_ref, write_midi

from bitwig_agent.analysis.metrics import REGISTRY, Metric
from bitwig_agent.analysis.sections import ConstantTempo
from bitwig_agent.core.invoke import Error, invoke
from bitwig_agent.errors import BridgeError
from bitwig_agent.project_analysis import acquire, analyze
from bitwig_agent.project_analysis.metrics import NAMES, PREFIX, harmony, melody
from bitwig_agent.project_analysis.model import Note, Region, Song, SongSection, Track, crop, sections_from_markers
from bitwig_agent.protocol import validate_call
from bitwig_agent.protocol.analysis import PROJECT_METRICS


def notes(*rows, **extra):
    """Note(start, duration, pitch, velocity) rows."""
    return tuple(Note(s, d, p, v, **extra) for s, d, p, v in rows)


def chords(progression, length=4.0, velocity=90):
    """One whole-bar chord per entry of progression (MIDI pitches)."""
    return tuple(Note(i * length, length, p, velocity) for i, chord in enumerate(progression) for p in chord)


def song(tracks, sections=None, end=None, bpm=120.0):
    tracks = tuple(tracks)
    end = end or 16.0
    sections = sections or (SongSection("(song)", 0.0, end),)
    return Song(tracks, tuple(sections), 4.0, None if bpm is None else ConstantTempo(bpm), end)


def run(name, data, **params):
    metric = REGISTRY[PREFIX + name]
    return analyze.evaluate(metric, {}, [], lambda _section: (data, {}), params)


# The model


def test_markers_make_sections_to_the_next_marker_and_the_song_end():
    assert sections_from_markers([], 16) == (SongSection("(song)", 0, 16),)
    assert sections_from_markers([("drop", 8), ("intro", 0), ("late", 20)], 16) == (
        SongSection("intro", 0, 8),
        SongSection("drop", 8, 16),
    )
    assert sections_from_markers([("a", 4), ("b", 4)], 16) == (SongSection("(start)", 0, 4), SongSection("b", 4, 16))


def test_a_track_sounds_by_its_notes_or_for_audio_by_its_clips():
    instrument = Track("i", "Keys", "instrument", notes((4, 1, 60, 90)), (Region(0, 16),))
    audio = Track("a", "Vox", "audio", (), (Region(8, 12),))
    assert [instrument.sounding(0, 4), instrument.sounding(4, 5), instrument.sounding(4.5, 8)] == [False, True, True]
    assert [audio.sounding(0, 8), audio.sounding(11, 20)] == [False, True]
    assert not Track("d", "Drums", "instrument", notes((0, 1, 36, 100)), drums=True).pitched


def test_crop_keeps_notes_starting_inside_cut_at_the_end_and_clips_regions_and_sections():
    lead = Track("l", "Lead", "instrument", notes((0, 2, 60, 90), (6, 4, 62, 90), (9, 1, 64, 90)))
    pad = Track("p", "Pad", "audio", (), (Region(0, 16),))
    out = crop(song([lead, pad], (SongSection("a", 0, 8), SongSection("b", 8, 16))), 4, 8)
    assert out.tracks[0].notes == notes((6, 2, 62, 90))
    assert out.tracks[1].regions == (Region(4, 8),)
    assert out.sections == (SongSection("a", 4, 8),)
    assert (out.start, out.end, [b.number for b in out.bars()]) == (4, 8, [2])


# Acquisition


def test_an_arranger_clip_places_its_content_from_play_start_and_wraps_at_the_loop_end():
    content = [{"beat": b, "pitch": 60 + i, "velocity": 90, "duration": 1} for i, b in enumerate([0, 1, 2, 3])]
    plain = {"start": 16, "length": 2, "playStart": 1, "loopEnabled": False}
    assert [(n.start, n.pitch) for n in acquire.placed(plain, content)] == [(16, 61), (17, 62)]
    looped = {"start": 8, "length": 6, "playStart": 3, "loopEnabled": True, "loop": {"start": 0, "length": 2}}
    placed = acquire.placed(looped, content)
    # a play start past the loop end: the clip plays the loop from its start (no pre-roll segment)
    assert [(n.start, n.pitch, n.duration) for n in placed] == [
        (8, 60, 1),
        (9, 61, 1),
        (10, 60, 1),
        (11, 61, 1),
        (12, 60, 1),
        (13, 61, 1),
    ]
    into = {"start": 0, "length": 5, "playStart": 1, "loopEnabled": True, "loop": {"start": 0, "length": 3}}
    assert [(n.start, n.pitch) for n in acquire.placed(into, content)] == [(0, 61), (1, 62), (2, 60), (3, 61), (4, 62)]
    long_note = [
        {"beat": 0, "pitch": 60, "velocity": 90, "duration": 8},
        {"beat": 1, "pitch": 61, "velocity": 1, "duration": 1, "muted": True},
    ]
    cut = {"start": 0, "length": 4, "playStart": 0, "loopEnabled": True, "loop": {"start": 0, "length": 2}}
    assert [(n.start, n.duration) for n in acquire.placed(cut, long_note)] == [(0, 2), (2, 2)]


class Host:
    """The read methods project.analyze calls, over a small arrangement."""

    def __init__(self, complete=True):
        keys, drums, vox, muted = (
            track_ref("k", "Keys"),
            track_ref("d", "Drums"),
            track_ref("v", "Vox"),
            track_ref("m", "Muted"),
        )
        self.calls = []
        self.tracks = [
            {"ref": keys, "name": "Keys", "mute": False},
            {"ref": drums, "name": "Drums", "mute": False},
            {"ref": vox, "name": "Vox", "mute": False},
            {"ref": muted, "name": "Muted", "mute": True},
        ]
        clip = {"loopEnabled": False, "playStart": 0}
        self.clips = [
            {
                "ref": {"kind": "clip", "track": keys, "start": 0, "name": "k"},
                "start": 0,
                "length": 8,
                "kind": "instrument",
                **clip,
            },
            {
                "ref": {"kind": "clip", "track": drums, "start": 4, "name": "d"},
                "start": 4,
                "length": 4,
                "kind": "instrument",
                **clip,
            },
            {
                "ref": {"kind": "clip", "track": vox, "start": 8, "name": "v"},
                "start": 8,
                "length": 4,
                "kind": "audio",
                **clip,
            },
            {
                "ref": {"kind": "clip", "track": muted, "start": 0, "name": "m"},
                "start": 0,
                "length": 4,
                "kind": "instrument",
                **clip,
            },
        ]
        for row in self.clips:
            row["name"] = row["ref"]["name"]
        self.complete = complete

    async def call(self, method, params, timeout_ms=5000):
        self.calls.append(method)
        if method == "tracks.list":
            return {"tracks": self.tracks, "window": {"complete": True}}
        if method == "arranger.list":
            return {
                "clips": self.clips,
                "markers": [{"name": "verse", "beat": 4}],
                "markersComplete": True,
                "tempo": 150,
                "timeSignature": "3/4",
                "window": {"complete": True},
            }
        if method == "notes.get":
            name = params["target"]["name"]
            rows = {
                "k": [{"beat": 0, "pitch": 60, "velocity": 90, "duration": 2, "velocitySpread": 0.1}],
                "d": [{"beat": 0, "pitch": 36, "velocity": 100, "duration": 0.25, "chance": 0.5}],
            }
            return {"notes": rows[name], "complete": self.complete or name != "k"}
        if method == "devices.list":
            names = {"k": ["Polysynth"], "d": ["Drum Machine", "EQ+"]}[params["target"]["id"]]
            return {"devices": [{"name": n} for n in names]}
        raise AssertionError(method)


def test_the_host_arrangement_becomes_the_model_without_muted_tracks_or_writes():
    host = Host()
    model = asyncio.run(acquire.from_host(host, 5000))
    assert [(t.name, t.kind, t.drums, len(t.notes), t.regions) for t in model.tracks] == [
        ("Keys", "instrument", False, 1, (Region(0, 8),)),
        ("Drums", "instrument", True, 1, (Region(4, 8),)),
        ("Vox", "audio", False, 0, (Region(8, 12),)),
    ]
    assert model.tracks[1].notes == (Note(4, 0.25, 36, 100, chance=0.5),)
    assert model.tracks[0].notes[0].velocity_spread == 0.1
    assert (model.beats_per_bar, model.tempo, model.end) == (3, ConstantTempo(150), 12)
    assert model.sections == (SongSection("(start)", 0, 4), SongSection("verse", 4, 12))
    assert model.source == {
        "kind": "project",
        "timeSignature": "3/4",
        "markers": 1,
        "complete": True,
        "excluded": [{"track": "Muted", "reason": "muted"}],
    }
    assert set(host.calls) == {"tracks.list", "arranger.list", "notes.get", "devices.list"}


def test_a_cut_note_list_marks_the_source_incomplete():
    model = asyncio.run(acquire.from_host(Host(complete=False), 5000))
    assert model.source["complete"] is False
    assert model.source["partialClips"] == [{"track": "Keys", "clip": "k", "start": 0}]


def note_events(start, end, pitch, velocity=100, channel=0):
    return [(start, "note_on", channel, pitch, velocity), (end, "note_off", channel, pitch, 0)]


def test_a_midi_file_gives_tracks_markers_drums_and_tempo(tmp_path):
    path = write_midi(
        tmp_path / "s.mid",
        [
            {"name": "Lead", "events": note_events(0, 480, 72) + note_events(1920, 2400, 74)},
            {"events": note_events(0, 120, 36, channel=9)},
            {"name": "Empty", "events": []},
        ],
        tempos=[(0, 140), (1920, 70)],
        meter=(4, 4),
    )
    midi = mido.MidiFile(path)
    midi.tracks[0].insert(0, mido.MetaMessage("marker", text="drop", time=0))
    midi.save(path)
    model = acquire.from_midi(path)
    assert [(t.name, t.drums) for t in model.tracks] == [("Lead", False), ("track 2", True)]
    assert model.sections == (SongSection("drop", 0, 8),)
    assert (round(model.tempo.bpm, 3), model.source["tempoChanges"]) == (140, 2)


def test_a_midi_file_without_notes_is_refused(tmp_path):
    path = write_midi(tmp_path / "e.mid", [{"name": "x", "events": []}])
    with pytest.raises(BridgeError, match="no notes"):
        acquire.from_midi(path)


# Metrics


def test_every_project_metric_is_registered_whole_scope_and_named_in_the_protocol():
    assert NAMES == PROJECT_METRICS
    for name in NAMES:
        metric: Metric = REGISTRY[PREFIX + name]
        assert (metric.scope, metric.inputs) == ("whole", ("project",))
        assert metric.method
    assert REGISTRY[PREFIX + "harmony"].requires == "analysis"


KEYS = Track("k", "Keys", "instrument", chords([(60, 64, 67)] * 4, velocity=90))
BASS = Track("b", "Bass", "instrument", notes((8, 8, 36, 100)))
FX = Track("f", "FX", "audio", (), (Region(12, 16),))
TWO = (SongSection("A", 0, 8), SongSection("B", 8, 16))


def test_density_counts_active_tracks_and_onsets_and_the_layers_each_section_adds_or_removes():
    out = run("density", song([KEYS, BASS, FX], TWO))
    assert [(b["bar"], b["activeTracks"], b["onsets"]) for b in out["bars"]] == [
        (1, 1, 3),
        (2, 1, 3),
        (3, 2, 4),
        (4, 3, 3),
    ]
    a, b = out["sections"]
    assert (a["layers"], "added" in a) == (["Keys"], False)
    assert (b["layers"], b["added"], b["removed"], b["activeTracksMean"], b["onsetsPerBeat"]) == (
        ["Keys", "Bass", "FX"],
        ["Bass", "FX"],
        [],
        2.5,
        0.875,
    )
    assert (out["activeTracksMax"], out["activeTracksMean"], out["onsetsPerBeatMax"]) == (3, 1.75, 1)
    assert out["provenance"]["metric"] == "project.density"
    later = run(
        "density", song([KEYS], (SongSection("A", 0, 8), SongSection("B", 8, 16), SongSection("C", 16, 20)), end=20)
    )
    assert later["sections"][2]["removed"] == ["Keys"]
    assert later["sections"][2]["activeTracksMean"] == 0
    assert run("density", song([], end=4))["activeTracksMax"] == 0


def test_phrases_give_length_in_bars_and_the_largest_power_of_two_dividing_it():
    sections = (
        SongSection("a", 0, 64),
        SongSection("b", 64, 112),
        SongSection("c", 112, 118),
        SongSection("d", 118, 130),
    )
    out = run("phrases", song([KEYS], sections, end=130))
    assert [(s["bars"], s["multipleOf"], s["startsOnBarLine"], s["startBar"]) for s in out["sections"]] == [
        (16, 16, True, 1),
        (12, 4, True, 17),
        (1.5, None, True, 29),
        (3, 1, False, 30.5),
    ]
    assert out["lengthsInBars"] == {"1.5": 1, "3.0": 1, "12.0": 1, "16.0": 1}
    assert out["sectionsByMultipleOf"] == {"None": 1, "1": 1, "4": 1, "16": 1}


def test_peak_finds_the_first_fullest_bar_and_section_in_beats_and_seconds():
    out = run("peak", song([KEYS, BASS, FX], TWO, bpm=120))
    assert out["firstSoundBeat"] == 0
    assert out["firstMaxActiveTracks"] == {"value": 3, "bar": 4, "beat": 12, "seconds": 6, "section": "B"}
    assert out["firstMaxOnsetsPerBeat"]["bar"] == 3
    assert out["firstDensestSection"] == {"name": "B", "startBeat": 8, "startSeconds": 4, "activeTracksMean": 2.5}
    unknown = run("peak", song([KEYS], bpm=None))
    assert unknown["firstMaxActiveTracks"]["seconds"] is None
    assert unknown["firstDensestSection"]["startSeconds"] is None


I_IV_V_I = [(48, 60, 64, 67), (53, 60, 65, 69), (55, 62, 67, 71), (48, 60, 64, 67)]


def test_harmony_finds_the_key_and_a_chord_and_roman_numeral_per_bar_without_drums():
    keys = Track("k", "Keys", "instrument", chords(I_IV_V_I * 2))
    kick = Track("d", "Drums", "instrument", tuple(Note(b, 0.25, 37, 100) for b in range(32)), drums=True)
    out = run("harmony", song([keys, kick], (SongSection("A", 0, 16), SongSection("B", 16, 32)), end=32))
    assert out["key"]["name"] == "C major"
    assert out["pitchedTracks"] == ["Keys"]
    assert [b["degree"] for b in out["bars"]] == ["I", "IV", "V", "I"] * 2
    assert out["bars"][1] == {
        "bar": 2,
        "startBeat": 4,
        "endBeat": 8,
        "pitchClasses": {"F": 0.5, "C": 0.25, "A": 0.25},
        "bass": "F",
        "chord": "F-major triad",
        "roman": "IV",
        "degree": "IV",
    }
    assert out["sections"][0]["progression"] == [{"label": d, "bars": 1} for d in ["I", "IV", "V", "I"]]
    assert out["sections"][1]["key"]["name"] == "C major"
    assert out["degrees"] == {"I": 4, "IV": 2, "V": 2}


def test_harmony_reports_silence_and_merges_repeated_chords():
    held = Track("k", "Keys", "instrument", chords([(57, 60, 64)] * 2))
    out = run("harmony", song([held], end=12))
    assert out["sections"][0]["progression"][0]["bars"] == 2
    assert out["bars"][2]["chord"] is None
    assert run("harmony", song([], end=4))["key"] is None
    assert harmony.degree("viio65") == "viio"
    assert harmony.degree("?") == "?"


def test_melody_reads_each_pitched_tracks_top_line():
    lead = Track(
        "l",
        "Lead",
        "instrument",
        notes((0, 1, 60, 90), (0, 1, 48, 90), (1, 1, 62, 90), (2, 1, 62, 90), (3, 1, 69, 90), (4, 4, 65, 90)),
    )
    out = run("melody", song([lead, BASS, FX], TWO), melodyTracks=["Lead"])
    (line,) = out["tracks"]
    assert line["track"] == "Lead"
    assert line["range"] == {"low": "C4", "high": "A4", "semitones": 9}
    assert line["intervals"] == {
        "steps": 1,
        "leaps": 2,
        "repeats": 1,
        "stepShare": 0.333,
        "meanAbsSemitones": 3.25,
        "largestLeap": 7,
    }
    assert line["contour"] == {"up": 2, "down": 1, "same": 1}
    assert line["climax"] == {"pitch": "A4", "beat": 3, "bar": 1.75, "position": 0.375}
    assert line["sections"] == [
        {"name": "A", "startBeat": 0, "endBeat": 8, "notes": 5, "low": "C4", "high": "A4", "meanPitch": 63.6}
    ]
    every = run("melody", song([lead, BASS]))
    assert [t["track"] for t in every["tracks"]] == ["Lead", "Bass"]
    assert every["tracks"][1]["intervals"]["stepShare"] is None
    assert every["tracks"][1]["climax"]["position"] == 0
    assert melody.name(61) == "C#4"


def test_velocity_stats_per_song_track_and_section_with_randomized_shares():
    keys = Track("k", "Keys", "instrument", notes((0, 1, 60, 80), (1, 1, 62, 100), velocity_spread=0.2))
    hats = Track("h", "Hats", "instrument", notes((8, 1, 42, 90), (9, 1, 42, 90), chance=0.5))
    out = run("velocity", song([keys, hats, FX], TWO))
    assert {k: out[k] for k in ("notes", "mean", "stdev", "min", "max", "distinct", "spreadShare", "chanceShare")} == {
        "notes": 4,
        "mean": 90,
        "stdev": 7.07,
        "min": 80,
        "max": 100,
        "distinct": 3,
        "spreadShare": 0.5,
        "chanceShare": 0.5,
    }
    assert [t["track"] for t in out["tracks"]] == ["Keys", "Hats"]
    assert [(s["name"], s["stdev"]) for s in out["sections"]] == [("A", 10), ("B", 0)]
    assert run("velocity", song([FX]))["notes"] == 0


# The call


def test_view_applies_offset_tracks_sections_and_span():
    model = song([KEYS, BASS, FX], TWO)
    assert analyze.view(model, {"offsetBeats": 4}).seconds(4) == 0
    assert [t.name for t in analyze.view(model, {"tracks": ["Bass"]}).tracks] == ["Bass"]
    with pytest.raises(BridgeError, match="No track"):
        analyze.view(model, {"tracks": ["Nope"]})
    given = analyze.view(model, {"sections": [{"name": "x", "startBeat": 2, "endSeconds": 5}]})
    assert given.sections == (SongSection("x", 2, 10),)
    assert analyze.view(model, {"startBeat": 8}).start == 8
    assert analyze.view(model, {"endBeat": 8}).end == 8
    with pytest.raises(BridgeError, match="needs a tempo"):
        analyze.view(replace(model, tempo=None), {"startSeconds": 1})


async def run_call(args, client=None):
    return await invoke("project.analyze", args, client)


@pytest.mark.anyio
async def test_project_analyze_runs_every_metric_on_a_midi_file_offline(tmp_path):
    path = write_midi(
        tmp_path / "s.mid",
        [
            {
                "name": "Keys",
                "events": sorted(
                    e for i, c in enumerate(I_IV_V_I) for p in c for e in note_events(i * 1920, i * 1920 + 1900, p)
                ),
            }
        ],
        tempos=[(0, 120)],
    )
    envelope = await run_call({"midiPath": path, "offsetBeats": 0})
    result = envelope.result
    assert list(result["metrics"]) == list(NAMES)
    assert result["song"]["tracks"] == [{"name": "Keys", "kind": "instrument", "notes": 16, "clips": 0, "drums": False}]
    assert (result["song"]["bpm"], result["song"]["bars"], result["song"]["endSeconds"]) == (120, 4, 8)
    assert result["metrics"]["harmony"]["key"]["name"] == "C major"
    assert "skipped" not in result


@pytest.mark.anyio
async def test_project_analyze_reads_the_host_when_no_file_is_given():
    host = Host()
    envelope = await run_call({"metrics": ["density"]}, host)
    assert list(envelope.result["metrics"]) == ["density"]
    assert envelope.result["song"]["sections"][1] == {"name": "verse", "startBeat": 4, "endBeat": 12}


@pytest.mark.anyio
async def test_harmony_without_the_analysis_extra_is_skipped_or_refused_when_named(monkeypatch, tmp_path):
    path = write_midi(tmp_path / "s.mid", [{"name": "Keys", "events": note_events(0, 480, 60)}])
    monkeypatch.setattr(Metric, "missing", lambda self: ["music21"] if self.requires == "analysis" else [])
    skipped = (await run_call({"midiPath": path})).result
    assert "harmony" not in skipped["metrics"]
    assert skipped["skipped"][0]["metric"] == "project.harmony"
    assert "bitwig-agent[analysis]" in skipped["skipped"][0]["reason"]
    refused = await run_call({"midiPath": path, "metrics": ["harmony"]})
    assert isinstance(refused, Error)
    assert refused.error["reason"] == "unsupported_platform"


@pytest.mark.parametrize(
    ("args", "message"),
    [
        ({"midiPath": "relative.mid"}, "absolute"),
        ({"midiPath": "/tmp/a.wav"}, ".mid"),
        ({"metrics": ["taste"]}, "metrics"),
        ({"tracks": []}, "tracks"),
        ({"sections": [{"name": "a", "startBeat": 4}]}, "needs a start"),
    ],
)
def test_bad_arguments_are_refused_before_anything_is_read(args, message):
    with pytest.raises(ValueError, match=message):
        validate_call("project.analyze", args)

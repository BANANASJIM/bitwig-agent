"""project.analyze: the neutral song model, its acquisition from the host and from MIDI, and every project metric."""

import asyncio
from dataclasses import dataclass, replace

import mido
import pytest
from fakes import ReadsProject, track_ref, write_midi

from bitwig_agent.analysis.metrics import REGISTRY, Metric
from bitwig_agent.analysis.sections import ConstantMeter, ConstantTempo, PiecewiseTempo, Section
from bitwig_agent.core.invoke import Error, invoke
from bitwig_agent.errors import BridgeError, bridge_error
from bitwig_agent.project_analysis import acquire, analyze
from bitwig_agent.project_analysis.metrics import NAMES, PREFIX, harmony, melody
from bitwig_agent.project_analysis.metrics import automation as automation_module
from bitwig_agent.project_analysis.metrics import density as density_module
from bitwig_agent.project_analysis.metrics import devices as devices_module
from bitwig_agent.project_analysis.metrics import mixer as mixer_module
from bitwig_agent.project_analysis.metrics import peak as peak_module
from bitwig_agent.project_analysis.model import (
    Channel,
    Control,
    Lane,
    Note,
    Point,
    Region,
    Send,
    Song,
    Track,
    beat_section,
    crop,
    marker_sections,
)
from bitwig_agent.protocol import TOOLS, validate_call
from bitwig_agent.protocol.analysis import PROJECT_METRICS


def notes(*rows, **extra):
    """Note(start, duration, pitch, velocity) rows."""
    return tuple(Note(s, d, p, v, **extra) for s, d, p, v in rows)


def chords(progression, length=4.0, velocity=90):
    """One whole-bar chord per entry of progression (MIDI pitches)."""
    return tuple(Note(i * length, length, p, velocity) for i, chord in enumerate(progression) for p in chord)


SongSection = beat_section


@dataclass
class Case:
    song: Song
    sections: list[Section]


def model(tracks, end=16.0, bpm=120.0, markers=()):
    return Song(tuple(tracks), tuple(markers), ConstantMeter(4.0), None if bpm is None else ConstantTempo(bpm), end)


def song(tracks, sections=None, end=None, bpm=120.0):
    built = model(tracks, end or 16.0, bpm)
    return Case(built, list(sections) if sections else marker_sections(built))


def run(name, case, **params):
    metric = REGISTRY[PREFIX + name]
    return analyze.evaluate(metric, {}, case.sections, lambda _section: (case.song, {}), params)


# The model


def test_markers_make_sections_to_the_next_marker_and_the_end_of_the_analyzed_stretch():
    assert marker_sections(model([])) == [SongSection("(song)", 0, 16)]
    assert marker_sections(model([], markers=[("drop", 8), ("intro", 0), ("late", 20)])) == [
        SongSection("intro", 0, 8),
        SongSection("drop", 8, 16),
    ]
    assert marker_sections(model([], markers=[("a", 4), ("b", 4)])) == [
        SongSection("(start)", 0, 4),
        SongSection("b", 4, 16),
    ]
    cropped = crop(model([], markers=[("intro", 0), ("drop", 8)]), 6, 12)
    assert marker_sections(cropped) == [SongSection("intro", 6, 8), SongSection("drop", 8, 12)]
    with pytest.raises(ValueError, match="not resolved to beats"):
        analyze.beats(Section("x"))


def test_a_track_sounds_by_its_notes_or_for_audio_by_its_clips():
    instrument = Track("i", "Keys", "instrument", notes((4, 1, 60, 90)), (Region(0, 16),))
    audio = Track("a", "Vox", "audio", (), (Region(8, 12),))
    assert [instrument.sounding(0, 4), instrument.sounding(4, 5), instrument.sounding(4.5, 8)] == [False, True, True]
    assert [audio.sounding(0, 8), audio.sounding(11, 20)] == [False, True]
    assert not Track("d", "Drums", "instrument", notes((0, 1, 36, 100)), drums=True).pitched


def test_crop_keeps_notes_starting_inside_cut_at_the_end_and_clips_regions():
    lead = Track("l", "Lead", "instrument", notes((0, 2, 60, 90), (6, 4, 62, 90), (9, 1, 64, 90)))
    pad = Track("p", "Pad", "audio", (), (Region(0, 16),))
    out = crop(model([lead, pad]), 4, 8)
    assert out.tracks[0].notes == notes((6, 2, 62, 90))
    assert out.tracks[1].regions == (Region(4, 8),)
    assert (out.start, out.end, [b.number for b in out.bars()]) == (4, 8, [2])


# Acquisition

CLIP = {"kind": "clip", "name": "c"}


def test_an_arranger_clip_places_its_content_from_play_start_and_wraps_at_the_loop_end():
    content = [{"beat": b, "pitch": 60 + i, "velocity": 90, "duration": 1} for i, b in enumerate([0, 1, 2, 3])]
    plain = {"ref": CLIP, "start": 16, "length": 2, "playStart": 1, "loopEnabled": False}
    assert [(n.start, n.pitch) for n in acquire.placed(plain, content)] == [(16, 61), (17, 62)]
    looped = {
        "ref": CLIP,
        "start": 8,
        "length": 6,
        "playStart": 3,
        "loopEnabled": True,
        "loop": {"start": 0, "length": 2},
    }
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
    into = {
        "ref": CLIP,
        "start": 0,
        "length": 5,
        "playStart": 1,
        "loopEnabled": True,
        "loop": {"start": 0, "length": 3},
    }
    assert [(n.start, n.pitch) for n in acquire.placed(into, content)] == [(0, 61), (1, 62), (2, 60), (3, 61), (4, 62)]
    long_note = [
        {"beat": 0, "pitch": 60, "velocity": 90, "duration": 8},
        {"beat": 1, "pitch": 61, "velocity": 1, "duration": 1, "muted": True},
    ]
    cut = {"ref": CLIP, "start": 0, "length": 4, "playStart": 0, "loopEnabled": True, "loop": {"start": 0, "length": 2}}
    assert [(n.start, n.duration) for n in acquire.placed(cut, long_note)] == [(0, 2), (2, 2)]


def arranger_clip(track, name, start, length, kind="instrument"):
    ref = {"kind": "clip", "track": track, "start": start, "name": name}
    return {
        "ref": ref,
        "name": name,
        "start": start,
        "length": length,
        "kind": kind,
        "loopEnabled": False,
        "playStart": 0,
    }


def bpm_point(beat, bpm, interpolation="hold", display=None):
    """A tempo lane point as native reads it: the value normalized over 20-666 bpm and the display text."""
    shown = display if display is not None else f"{bpm:g} bpm"
    return {"beat": beat, "value": (bpm - 20) / 646, "display": shown, "interpolation": interpolation}


def point(beat, display, interpolation="hold"):
    """A time-signature lane point: stepped, its display is the signature."""
    return {"beat": beat, "value": 0.5, "display": display, "interpolation": interpolation}


class Host(ReadsProject):
    """The read methods project.analyze calls, over a small arrangement."""

    def __init__(self, complete=True, lanes=None):
        self.lanes = lanes if lanes is not None else {"tempo": [bpm_point(0, 150)], "timeSignature": [point(0, "3/4")]}
        keys, drums, vox, muted = (
            track_ref("k", "Keys"),
            track_ref("d", "Drums"),
            track_ref("v", "Vox"),
            track_ref("m", "Muted"),
        )
        self.calls = []
        self.tracks = [
            {"ref": keys, "name": "Keys", "mute": False, "type": "Instrument", "parent": track_ref("g", "Bus")},
            {"ref": drums, "name": "Drums", "mute": False},
            {"ref": vox, "name": "Vox", "mute": False},
            {"ref": muted, "name": "Muted", "mute": True},
        ]
        self.clips = [
            arranger_clip(keys, "k", 0, 8),
            arranger_clip(drums, "d", 4, 4),
            arranger_clip(vox, "v", 8, 4, "audio"),
            arranger_clip(muted, "m", 0, 4),
        ]
        self.complete = complete

    async def read(self, method, params, timeout_ms=5000):
        self.calls.append(method)
        return getattr(self, method.replace(".", "_"))(params)

    def tracks_list(self, params):
        return {"tracks": self.tracks, "window": {"complete": True}}

    def arranger_list(self, params):
        return {
            "clips": self.clips,
            "markers": [
                {"ref": {"kind": "marker", "index": 0, "name": "verse", "beat": 4}, "name": "verse", "beat": 4}
            ],
            "markersComplete": True,
            "tempo": 150,
            "timeSignature": "3/4",
            "window": {"complete": True},
        }

    def notes_get(self, params):
        name = params["target"]["name"]
        rows = {
            "k": [{"beat": 0, "pitch": 60, "velocity": 90, "duration": 2, "velocitySpread": 0.1}],
            "d": [{"beat": 0, "pitch": 36, "velocity": 100, "duration": 0.25, "chance": 0.5}],
            "m": [{"beat": 0, "pitch": 48, "velocity": 80, "duration": 1}],
        }
        return {"notes": rows[name], "complete": self.complete or name != "k"}

    def devices_list(self, params):
        names = {"k": ["Polysynth"], "d": ["Drum Machine", "EQ+"], "v": [], "m": []}[params["target"]["id"]]
        tid = params["target"]["id"]
        return {
            "devices": [
                {"ref": {"kind": "device", "track": tid, "index": i}, "name": n, "type": "x"}
                for i, n in enumerate(names)
            ]
        }

    def automation_lanes_list(self, params):
        tid = params["target"]["id"]
        if tid == "v":
            raise bridge_error("native_unavailable", "no lane binding")
        if tid != "k":
            return {"ref": params["target"], "lanes": []}
        volume = {"kind": "parameter", "owner": track_ref("k", "Keys"), "id": "volume"}
        return {
            "ref": params["target"],
            "lanes": [
                {"target": volume, "name": "Volume", "count": 2, "pointsHash": "h", "automationClips": 0},
                {
                    "target": {"kind": "parameter", "id": "gone"},
                    "name": "Cutoff",
                    "count": 1,
                    "pointsHash": "g",
                    "automationClips": 0,
                },
                {
                    "target": {"kind": "parameter", "id": "edited"},
                    "name": "Width",
                    "count": 2,
                    "pointsHash": "before",
                    "automationClips": 0,
                },
                {
                    "target": None,
                    "name": "Nested",
                    "count": 1,
                    "pointsHash": "n",
                    "automationClips": 0,
                    "reason": "inside a chain",
                },
            ],
        }

    def automation_points_get(self, params):
        if params["target"]["id"] in self.lanes:  # the transport's tempo and time-signature lanes
            lane = self.lanes[params["target"]["id"]]
            if isinstance(lane, BridgeError):
                raise lane
            return {"points": [], "truncated": True} if lane == "cut" else {"points": lane, "truncated": False}
        if params["target"]["id"] == "gone":
            raise bridge_error("target_not_found", "lane parameter is gone")
        return {
            "lane": {"pointsHash": "after" if params["target"]["id"] == "edited" else "h"},
            "points": [
                {"beat": 0, "value": 0.2, "interpolation": "linear"},
                {"beat": 8, "value": 0.6, "interpolation": "hold"},
            ],
        }

    def tracks_routing_get(self, params):
        if params["target"]["id"] == "v":
            raise bridge_error("native_unavailable", "no routing binding")
        return {"output": {"entry": {"kind": "track_audio_input", "track": track_ref("g", "Bus")}, "name": "Bus"}}

    def modulators_list(self, params):
        ref = params["target"]
        mapping = {"target": {"kind": "parameter", "id": "CUTOFF"}, "amount": 0.2, "depth": 0.4, "enabled": True}
        if ref["index"] == 0 and ref["track"] == "k":
            return {
                "modulators": [
                    {
                        "ref": {"kind": "modulator", "id": "lfo"},
                        "name": "LFO",
                        "typeId": "lfo",
                        "outputs": [{"mappings": [mapping]}],
                    },
                    {"ref": {"kind": "modulator", "id": "idle"}, "name": "Idle", "typeId": "x", "outputs": []},
                ]
            }
        return {"modulators": []}

    def devices_sidechain_get(self, params):
        if params["target"]["track"] == "d" and params["target"]["index"] == 1:
            raise bridge_error("native_unavailable", "no sidechain binding")
        source = (
            {"kind": "post_fader", "track": track_ref("d", "Drums")}
            if params["target"]["track"] == "k"
            else {"kind": "none"}
        )
        return {
            "components": [
                {
                    "ref": {"kind": "sidechain", "id": 0},
                    "label": "Sidechain",
                    "kind": "audio",
                    "source": source,
                    "sourceName": "Drums",
                }
            ]
        }

    def tracks_get(self, params):
        tid = params["target"]["id"]
        return {
            "ref": params["target"],
            "volume": {
                "value": 0.7,
                "display": "-3.0 dB",
                "ref": {"kind": "parameter", "owner": tid, "id": "volume"},
            },
            "pan": {"value": 0.25, "display": "-50.0 %", "ref": {"kind": "parameter", "owner": tid, "id": "pan"}},
            "mute": tid == "m",
            "solo": False,
            "sends": [
                {
                    "ref": {"kind": "send", "track": tid, "index": 0, "name": "Verb"},
                    "value": {"value": 0.5, "display": "-12.0 dB"},
                    "enabled": True,
                    "preFader": False,
                    "effectTrack": track_ref("fx", "Verb"),
                }
            ],
        }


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
    assert (model.meter, model.tempo, model.end) == (ConstantMeter(3), ConstantTempo(150), 12)
    assert marker_sections(model) == [SongSection("(start)", 0, 4), SongSection("verse", 4, 12)]
    assert model.source == {
        "kind": "project",
        "timeSignature": "3/4",
        "markers": 1,
        "complete": True,
        "excluded": [{"track": "Muted", "reason": "muted"}],
    }
    assert set(host.calls) == {"tracks.list", "arranger.list", "notes.get", "devices.list", "automation.points.get"}


def read_lanes(**lanes):
    return asyncio.run(acquire.from_host(Host(lanes={"tempo": [], "timeSignature": [], **lanes}), 5000))


def test_the_tempo_lane_makes_a_piecewise_tempo_and_a_step_is_two_points_at_one_beat():
    song = read_lanes(tempo=[bpm_point(0, 120), bpm_point(8, 120), bpm_point(16, 90), bpm_point(16, 140.5)])
    assert song.tempo == PiecewiseTempo(((0.0, 120.0), (16.0, 140.5)))
    assert "unknown" not in song.source
    assert song.source["complete"] is True
    assert read_lanes(tempo=[bpm_point(0, 100)]).tempo == ConstantTempo(100)


def test_the_bpm_is_the_normalized_value_so_a_display_rounded_to_whole_bpm_loses_nothing():
    song = read_lanes(tempo=[bpm_point(0, 128.4, display="128 bpm")])
    assert song.tempo == ConstantTempo(128.4)


def test_a_tempo_the_display_does_not_confirm_is_unknown_and_the_arranger_tempo_stays():
    song = read_lanes(tempo=[bpm_point(0, 130, display="128 bpm")])
    assert song.tempo == ConstantTempo(150)
    assert song.source["complete"] is False
    assert song.source["unknown"] == [
        {
            "element": "tempoLane",
            "method": "automation.points.get",
            "reason": "unreadable_bpm",
            "beat": 0.0,
            "value": pytest.approx((130 - 20) / 646),
            "display": "128 bpm",
        }
    ]
    assert read_lanes(tempo=[bpm_point(0, 120, display="fast")]).source["unknown"][0]["reason"] == "unreadable_bpm"


def test_an_interpolation_other_than_linear_or_hold_is_unknown_not_guessed():
    song = read_lanes(tempo=[bpm_point(0, 100), bpm_point(8, 120, interpolation="bezier")])
    assert song.tempo == ConstantTempo(150)
    assert song.source["unknown"][0]["reason"] == "unknown_interpolation"
    assert song.source["unknown"][0]["interpolation"] == "bezier"


def test_a_lane_that_starts_after_beat_zero_holds_the_current_tempo_before_its_first_point():
    song = read_lanes(tempo=[bpm_point(8, 120)])
    assert song.tempo == PiecewiseTempo(((0.0, 150.0), (8.0, 120.0)))
    gaps: list = []
    assert acquire.tempo_of([bpm_point(8, 120)], None, gaps) is None
    assert gaps == [
        {"element": "tempoLane", "method": "automation.points.get", "reason": "no_tempo_at_start", "firstBeat": 8.0}
    ]


def test_a_tempo_ramp_is_held_at_its_start_value_and_listed():
    song = read_lanes(tempo=[bpm_point(0, 100, "linear"), bpm_point(8, 120)])
    assert song.tempo == PiecewiseTempo(((0.0, 100.0), (8.0, 120.0)))
    assert song.source["unknown"] == [
        {
            "element": "tempoLane",
            "method": "automation.points.get",
            "reason": "ramps_not_followed",
            "ramps": [{"beat": 0.0, "endBeat": 8.0, "from": 100.0, "to": 120.0}],
        }
    ]
    assert song.source["complete"] is False


def test_the_first_time_signature_is_the_meter_and_later_changes_are_listed_not_followed():
    song = read_lanes(timeSignature=[point(0, "7/8"), point(16, "7/8"), point(32, "4/4")])
    assert song.meter == ConstantMeter(3.5)
    assert song.source["timeSignature"] == "7/8"
    assert song.source["unknown"][0]["reason"] == "meter_changes_not_followed"
    assert song.source["unknown"][0]["changes"] == [{"beat": 32.0, "timeSignature": "4/4"}]
    assert acquire.meter_of("3+3+2/8") == ConstantMeter(4)


def test_an_unobserved_or_empty_lane_keeps_the_arranger_values():
    empty = read_lanes()
    assert (empty.tempo, empty.meter, "unknown" in empty.source) == (ConstantTempo(150), ConstantMeter(3), False)


def test_an_unreadable_lane_is_unknown_with_the_reads_reason_never_assumed():
    gone = bridge_error("native_unavailable", "no name table", "update the extension")
    song = read_lanes(tempo=gone, timeSignature="cut")
    assert (song.tempo, song.meter, song.source["complete"]) == (ConstantTempo(150), ConstantMeter(3), False)
    assert song.source["unknown"] == [
        {
            "element": "tempoLane",
            "method": "automation.points.get",
            "reason": "native_unavailable",
            "next": "update the extension",
        },
        {"element": "timeSignatureLane", "method": "automation.points.get", "reason": "truncated"},
    ]


def test_every_track_clip_marker_and_note_keeps_its_ref_and_content_position():
    model = asyncio.run(acquire.from_host(Host(), 5000))
    keys = model.tracks[0]
    assert keys.ref == track_ref("k", "Keys")
    assert keys.regions[0].ref is not None
    assert keys.regions[0].ref["name"] == "k"
    assert model.marker_refs == ({"kind": "marker", "index": 0, "name": "verse", "beat": 4},)
    origin = keys.notes[0].origin
    assert origin is not None
    assert (origin.clip["name"], origin.content_beat, origin.loop_pass, origin.alias) == ("k", 0.0, 0, None)


def test_a_looped_note_names_the_content_beat_and_the_pass_it_plays_in():
    clip = {"ref": {"name": "loop"}, "start": 8, "length": 7, "playStart": 1, "loopEnabled": True}
    clip["loop"] = {"start": 0, "length": 3}
    content = [
        {"beat": 0, "pitch": 60, "velocity": 90, "duration": 1},
        {"beat": 2, "pitch": 62, "velocity": 90, "duration": 1},
    ]
    notes = acquire.placed(clip, content)
    assert all(n.origin for n in notes)
    assert [(n.start, n.origin.content_beat, n.origin.loop_pass) for n in notes if n.origin] == [
        (9, 2.0, 0),
        (10, 0.0, 1),
        (12, 2.0, 1),
        (13, 0.0, 2),
    ]


def test_muted_tracks_are_kept_and_flagged_only_when_asked_for():
    model = asyncio.run(acquire.from_host(Host(), 5000, include_muted=True))
    assert [(t.name, t.mute) for t in model.tracks] == [
        ("Keys", False),
        ("Drums", False),
        ("Vox", False),
        ("Muted", True),
    ]
    assert "excluded" not in model.source


def test_a_cut_note_list_marks_the_source_incomplete():
    model = asyncio.run(acquire.from_host(Host(complete=False), 5000))
    assert model.source["complete"] is False
    (part,) = model.source["partialClips"]
    assert (part["track"], part["clip"], part["start"], part["ref"]["track"]["id"]) == ("Keys", "k", 0, "k")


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
    midi.tracks[0].append(mido.MetaMessage("time_signature", numerator=3, denominator=4, time=0))  # at the 1920 tempo
    midi.save(path)
    model = acquire.from_midi(path)
    assert [(t.name, t.drums) for t in model.tracks] == [("Lead", False), ("track 2", True)]
    assert marker_sections(model) == [SongSection("drop", 0, 8)]
    assert isinstance(model.tempo, PiecewiseTempo)
    assert [(b, round(bpm, 3)) for b, bpm in model.tempo.changes] == [(0, 140), (4, 70)]
    assert model.seconds(8) == pytest.approx(4 * 60 / 140 + 4 * 60 / 70, rel=1e-4)
    assert model.source["tempoChanges"] == 2
    assert model.source["meterChangesIgnored"] == {"beats": [4.0], "note": "bars follow 4/4 throughout"}
    shifted = analyze.analyze(model, {"offsetBeats": 4, "metrics": ["phrases"]})["song"]
    assert shifted["endSeconds"] == pytest.approx(4 * 60 / 70, abs=0.01)
    assert (shifted["bpm"], len(shifted["tempoChanges"]), shifted["beatsPerBar"]) == (None, 2, 4)


@pytest.mark.parametrize(
    ("tempos", "changes", "beat4_seconds"),
    [
        ([(1920, 60)], [(0, 120), (4, 60)], 2.0),
        ([(1920, 60), (3840, 120)], [(0, 120), (4, 60), (8, 120)], 2.0),
        ([], None, 2.0),
    ],
)
def test_the_midi_default_tempo_holds_until_the_first_tempo_event(tmp_path, tempos, changes, beat4_seconds):
    path = write_midi(tmp_path / "t.mid", [{"name": "Lead", "events": note_events(0, 480, 72)}], tempos=tempos)
    model = acquire.from_midi(path)
    if changes is None:
        assert model.tempo == ConstantTempo(120)
    else:
        assert isinstance(model.tempo, PiecewiseTempo)
        assert [(b, round(bpm, 3)) for b, bpm in model.tempo.changes] == changes
    assert model.seconds(4) == pytest.approx(beat4_seconds, rel=1e-4)


def test_a_midi_file_without_notes_is_refused(tmp_path):
    path = write_midi(tmp_path / "e.mid", [{"name": "x", "events": []}])
    with pytest.raises(BridgeError, match="no notes"):
        acquire.from_midi(path)


# Metrics


def test_every_project_metric_is_registered_whole_scope_and_named_in_the_protocol():
    assert NAMES == PROJECT_METRICS
    for name in NAMES:
        metric: Metric = REGISTRY[PREFIX + name]
        assert (metric.scope, metric.inputs[0]) == ("whole", "project")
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


@pytest.mark.usefixtures("music21")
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
        "bassDegree": "4",
    }
    assert out["sections"][0]["progression"] == [{"label": d, "bars": 1} for d in ["I", "IV", "V", "I"]]
    assert out["sections"][0]["bassProgression"] == [{"label": d, "bars": 1} for d in ["1", "4", "5", "1"]]
    gap = Track("k", "Keys", "instrument", chords([(48, 60, 64, 67)]))
    silent = run("harmony", song([gap], end=12))
    assert [b.get("bassDegree") for b in silent["bars"]] == ["1", None, None]
    assert silent["sections"][0]["bassProgression"] == [{"label": "1", "bars": 1}, {"label": None, "bars": 2}]
    flat_seven = Track("k", "Keys", "instrument", chords([*I_IV_V_I * 2, (46, 58, 62, 65)]))
    assert run("harmony", song([flat_seven], end=36))["bars"][-1]["bassDegree"] == "b7"
    assert out["sections"][1]["key"]["name"] == "C major"
    assert out["degrees"] == {"I": 4, "IV": 2, "V": 2}


@pytest.mark.usefixtures("music21")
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
    assert melody.name(61) == "Db4"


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
    base = model([KEYS, BASS, FX], markers=[("A", 0), ("B", 8)])
    shifted, _, _ = analyze.view(base, {"offsetBeats": 4})
    assert shifted.seconds(4) == 0
    assert [t.name for t in analyze.view(base, {"tracks": ["Bass"]})[0].tracks] == ["Bass"]
    with pytest.raises(BridgeError, match="No track"):
        analyze.view(base, {"tracks": ["Nope"]})
    _, given, _ = analyze.view(base, {"sections": [{"name": "x", "startBeat": 2, "endSeconds": 5}]})
    assert given == [SongSection("x", 2, 10)]
    cropped, inside, _ = analyze.view(base, {"startBeat": 6})
    assert (cropped.start, inside) == (6, [SongSection("A", 6, 8), SongSection("B", 8, 16)])
    assert analyze.view(base, {"endBeat": 8})[0].end == 8
    with pytest.raises(BridgeError, match="needs a tempo"):
        analyze.view(replace(base, tempo=None), {"startSeconds": 1})
    with pytest.raises(BridgeError, match="offsetBeats needs the project tempo"):
        analyze.view(replace(base, tempo=None), {"offsetBeats": 4})


@pytest.mark.parametrize(
    "args",
    [
        {"startBeat": 16},
        {"startBeat": 20},
        {"sections": [{"name": "late", "startBeat": 8, "endSeconds": 2}]},
        {"startSeconds": 3, "endBeat": 6},
    ],
)
def test_an_empty_span_or_section_is_refused_before_any_metric_runs(args):
    with pytest.raises(BridgeError, match=r"is empty|lies outside") as error:
        analyze.analyze(model([KEYS]), args)
    assert error.value.error["code"] == "invalid_params"


def test_an_unknown_metric_name_is_invalid_params():
    with pytest.raises(BridgeError, match="Unknown project metrics") as error:
        analyze.analyze(model([KEYS]), {"metrics": ["density", "taste"]})
    assert error.value.error["code"] == "invalid_params"


def test_a_span_without_a_whole_bar_gives_null_fields_with_a_reason():
    result = analyze.analyze(model([KEYS, FX], markers=[("A", 0)]), {"startBeat": 0, "endBeat": 2})
    peak, density = result["metrics"]["peak"], result["metrics"]["density"]
    assert peak["firstMaxActiveTracks"] == {"value": None, "reason": peak_module.NO_BARS}
    assert peak["firstDensestSection"] == {"name": None, "reason": peak_module.NO_BARS}
    assert (density["bars"], density["activeTracksMax"], density["reason"]) == (
        [],
        None,
        density_module.NO_BARS_IN_SPAN,
    )
    (section,) = density["sections"]
    assert (section["activeTracksMean"], section["activeTracksMax"], section["reason"]) == (
        None,
        None,
        density_module.NO_BARS,
    )
    assert result["song"]["span"] == {"startBeat": 0, "endBeat": 2}
    empty = run("peak", Case(model([KEYS]), []))
    assert empty["firstDensestSection"] == {"name": None, "reason": peak_module.NO_SECTIONS}


@pytest.mark.parametrize(
    "args",
    [
        {"startBeat": 20, "endBeat": 30},
        {"startBeat": -8, "endBeat": 0},
        {"sections": [{"name": "late", "startBeat": 16, "endBeat": 24}]},
    ],
)
def test_a_span_or_section_outside_the_song_is_refused(args):
    with pytest.raises(BridgeError, match="lies outside the input") as error:
        analyze.analyze(model([KEYS]), args)
    assert error.value.error["code"] == "invalid_params"


def test_spans_and_sections_past_the_song_are_clamped_and_say_so():
    song_ = model([KEYS])
    cropped = analyze.analyze(song_, {"startBeat": 8, "endBeat": 40, "metrics": ["phrases"]})["song"]
    assert cropped["span"] == {"startBeat": 8, "endBeat": 16, "endClamped": True}
    sections = [{"name": "a", "startBeat": -4, "endBeat": 8}, {"name": "b", "startBeat": 8, "endBeat": 30}]
    result = analyze.analyze(song_, {"sections": sections, "metrics": ["phrases"]})
    assert [r.get("endClamped") for r in result["metrics"]["phrases"]["sections"]] == [None, True]
    given = result["song"]["sections"]
    assert given == [
        {"name": "a", "startBeat": 0, "endBeat": 8, "startClamped": True},
        {"name": "b", "startBeat": 8, "endBeat": 16, "endClamped": True},
    ]


def test_origin_beat_numbers_song_bars_from_it():
    result = analyze.analyze(
        model([KEYS], markers=[("intro", 4)]), {"originBeat": 4, "metrics": ["density", "phrases"]}
    )
    assert (result["song"]["originBeat"], result["song"]["bars"]) == (4, 4)
    assert [b["bar"] for b in result["metrics"]["density"]["bars"]] == [0, 1, 2, 3]
    assert [(s["name"], s["startBar"]) for s in result["metrics"]["phrases"]["sections"]] == [
        ("(start)", 0),
        ("intro", 1),
    ]


def test_a_new_origin_recomputes_the_song_extent_on_its_grid():
    late = Track("l", "Lead", "instrument", notes((7, 1, 60, 90)))
    result = analyze.analyze(model([late], end=8), {"originBeat": 2, "metrics": ["density", "peak"]})
    assert (result["song"]["endBeat"], result["song"]["bars"]) == (10, 2.5)
    assert [(b["bar"], b["startBeat"], b["onsets"]) for b in result["metrics"]["density"]["bars"]] == [
        (1, 2, 0),
        (2, 6, 1),
    ]
    assert result["metrics"]["peak"]["firstMaxOnsetsPerBeat"]["bar"] == 2


@pytest.mark.usefixtures("music21")
def test_the_key_of_a_cropped_span_names_the_beats_it_covers():
    keys = Track("k", "Keys", "instrument", chords(I_IV_V_I * 2))
    result = analyze.analyze(model([keys], end=32), {"startBeat": 16, "metrics": ["harmony"]})
    key = result["metrics"]["harmony"]["key"]
    assert (key["name"], key["startBeat"], key["endBeat"]) == ("C major", 16, 32)


async def run_call(args, client=None):
    return await invoke("project.analyze", args, client)


@pytest.mark.anyio
@pytest.mark.usefixtures("music21")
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
    assert "tracks.get" not in host.calls  # only the mixer reads strips
    assert [t["name"] for t in envelope.result["song"]["tracks"]] == ["Keys", "Drums", "Vox"]  # muted Muted stays out
    assert envelope.result["song"]["source"]["excluded"] == [{"track": "Muted", "reason": "muted"}]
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


@pytest.mark.anyio
async def test_the_mixer_reads_every_strip_with_its_refs_from_the_host():
    host = Host()
    mixer = (await run_call({"metrics": ["mixer"]}, host)).result["metrics"]["mixer"]
    assert host.calls.count("tracks.get") == 4
    keys = mixer["channels"][0]
    assert keys["volume"] == {
        "ref": {"kind": "parameter", "owner": "k", "id": "volume"},
        "value": 0.7,
        "display": "-3.0 dB",
        "db": -3.0,
    }
    assert (keys["pan"]["position"], keys["pathDb"]) == (-0.5, -3.0)
    assert keys["sends"][0] == {
        "ref": {"kind": "send", "track": "k", "index": 0, "name": "Verb"},
        "value": 0.5,
        "display": "-12.0 dB",
        "db": -12.0,
        "name": "Verb",
        "enabled": True,
        "preFader": False,
        "effectTrack": track_ref("fx", "Verb"),
    }
    assert mixer["muted"] == [track_ref("m", "Muted")]
    (verb,) = mixer["sends"]
    assert verb["effectTrack"] == track_ref("fx", "Verb")
    assert [row["track"]["name"] for row in verb["from"]] == ["Keys", "Drums", "Vox", "Muted"]


def strip(tid, name, kind, volume, **opts):
    """A mixer strip; opts: pan (0.5), parent, sends, mute, solo."""
    return Channel(
        track_ref(tid, name),
        kind,
        opts.get("parent"),
        Control({"id": "volume"}, None, volume),
        Control({"id": "pan"}, opts.get("pan", 0.5), None),
        opts.get("mute", False),
        opts.get("solo", False),
        tuple(opts.get("sends", ())),
    )


VERB = track_ref("fx", "Verb")


def test_mixer_gain_path_unity_silence_sends_and_placement_per_section():
    group = strip("g", "Music", "Group", "-2.0 dB")
    channels = (
        strip("k", "Keys", "Instrument", "-3.0 dB", pan=0.25, parent=track_ref("g", "Music")),
        strip("n", "Near", "Instrument", "0.2 dB", pan=0.502),
        strip(
            "b", "Bass", "Instrument", "0.0 dB", sends=[Send(Control(None, 0, "-Inf dB"), "Verb", True, False, VERB)]
        ),
        group,
        strip(
            "f",
            "FX",
            "Audio",
            "-Inf dB",
            pan=0.75,
            mute=True,
            solo=True,
            sends=[
                Send(Control({"id": "s0"}, 0.5, "-6.0 dB"), "Verb", True, True, VERB),
                Send(Control(None, 0.5, "-6.0 dB"), "Dly", False, False, track_ref("dly", "Dly")),
                Send(Control({"id": "s2"}, 0.5, "-9.0 dB"), "Verb", True, False, track_ref("v2", "Verb")),
            ],
        ),
        strip("m", "Master", "Master", "1.5 dB"),
    )
    near = Track("n", "Near", "instrument", notes((8, 1, 60, 90)))
    case = song([KEYS, BASS, FX, near], TWO)
    case = Case(replace(case.song, channels=channels), case.sections)
    out = run("mixer", case)
    rows = {r["track"]["name"]: r for r in out["channels"]}
    assert (rows["Keys"]["pathDb"], rows["Bass"]["pathDb"], rows["FX"]["pathDb"]) == (-5.0, 0.0, None)
    assert out["faderDb"] == {"min": -3.0, "max": 0.2, "spread": 3.2}
    fx = track_ref("f", "FX")
    assert (out["atUnity"], out["silentFaders"], out["muted"], out["soloed"]) == (
        [track_ref("b", "Bass")],
        [fx],
        [fx],
        [fx],
    )
    assert out["sends"] == [
        {"effectTrack": VERB, "from": [{"track": fx, "send": {"id": "s0"}, "db": -6.0, "preFader": True}]},
        {
            "effectTrack": track_ref("v2", "Verb"),
            "from": [{"track": fx, "send": {"id": "s2"}, "db": -9.0, "preFader": False}],
        },
    ]
    a, b = out["sections"]
    assert (a["pan"], a["left"], a["meanAbsPan"]) == ([{"track": track_ref("k", "Keys"), "position": -0.5}], 1, 0.5)
    assert [(row["track"]["name"], row["position"]) for row in b["pan"]] == [
        ("Keys", -0.5),
        ("Bass", 0.0),
        ("FX", 0.5),
        ("Near", 0.004),
    ]
    assert (b["left"], b["centre"], b["right"]) == (1, 2, 1)
    assert (
        run("mixer", Case(replace(case.song, channels=(strip("x", "X", "Instrument", "odd"),)), case.sections))[
            "faderDb"
        ]
        is None
    )
    assert mixer_module.position(Control(None, None, None)) is None


def test_the_mixer_of_a_midi_file_is_null_with_a_reason():
    assert run("mixer", song([KEYS])) == {
        **run("mixer", song([KEYS])),
        "channels": None,
        "reason": mixer_module.NO_MIXER,
    }


@pytest.mark.anyio
async def test_devices_and_routing_with_refs_and_unread_reads_from_the_host():
    host = Host()
    result = (await run_call({"metrics": ["devices"]}, host)).result["metrics"]["devices"]
    assert "tracks.get" not in host.calls
    keys = result["tracks"][0]
    assert (keys["type"], keys["parent"], keys["output"]["name"]) == ("Instrument", track_ref("g", "Bus"), "Bus")
    synth = keys["devices"][0]
    assert synth["device"] == {"kind": "device", "track": "k", "index": 0}
    assert synth["modulators"][0] == {
        "modulator": {"kind": "modulator", "id": "lfo"},
        "name": "LFO",
        "typeId": "lfo",
        "mappings": [{"target": {"kind": "parameter", "id": "CUTOFF"}, "depth": 0.4, "enabled": True}],
    }
    eq = result["tracks"][1]["devices"][1]
    assert (eq["sidechains"], eq["unread"][0]["reason"]) == (None, "native_unavailable")
    vox = result["tracks"][2]
    assert (vox["output"], vox["unread"][0]["method"], vox["devices"]) == (None, "tracks.routing.get", [])
    assert result["groups"] == [{"group": track_ref("g", "Bus"), "children": [track_ref("k", "Keys")]}]
    (feed,) = result["feeds"]
    assert (feed["output"]["track"], feed["name"]) == (track_ref("g", "Bus"), "Bus")
    assert [t["name"] for t in feed["tracks"]] == ["Keys", "Drums", "Muted"]
    assert result["deviceNames"] == {"Polysynth": 1, "Drum Machine": 1, "EQ+": 1}
    assert [s["track"]["name"] for s in result["sidechainSources"]] == ["Keys"]
    assert result["sidechainSources"][0]["source"] == {"kind": "post_fader", "track": track_ref("d", "Drums")}
    assert [(m["name"], m["mappings"]) for m in result["modulation"]] == [("LFO", 1)]
    assert result["unread"] == 2


def test_devices_and_mixer_of_a_midi_file_are_null_with_a_reason():
    assert run("devices", song([KEYS]))["reason"] == devices_module.NO_DEVICES


def test_roles_give_register_and_polyphony_per_track_and_section_without_labels():
    kick = Track("d", "Drums", "instrument", tuple(Note(b, 0.25, 36, 100) for b in range(4)), drums=True)
    pad = Track("p", "Pad", "instrument", notes((8, 4, 60, 80), (9, 4, 64, 80), (10, 1, 67, 80)))
    out = run("roles", song([KEYS, BASS, kick, pad, FX], TWO))
    rows = {row["track"]["name"]: row for row in out["tracks"]}
    assert rows["Keys"] == {
        "track": {"kind": "track", "id": "k", "name": "Keys"},
        "drums": False,
        "notes": 12,
        "low": "C4",
        "median": "E4",
        "high": "G4",
        "medianPitch": 64,
        "polyphony": 3,
    }
    assert (rows["Drums"]["drums"], rows["Bass"]["polyphony"]) == (True, 1)
    assert rows["Pad"]["polyphony"] == 2  # onsets at 8, 9, 10 hear 1, 2 and 3 notes
    a, b = out["sections"]
    assert [row["track"]["name"] for row in a["tracks"]] == ["Keys", "Drums"]
    assert [(row["track"]["name"], row["notes"]) for row in b["tracks"]] == [("Keys", 6), ("Bass", 1), ("Pad", 3)]


@pytest.mark.anyio
async def test_automation_lanes_with_refs_and_movement_per_section_from_the_host():
    host = Host()
    result = (await run_call({"metrics": ["automation"]}, host)).result["metrics"]["automation"]
    lanes = result["lanes"]
    assert [(lane["name"], lane["target"] is not None, lane.get("reason")) for lane in lanes] == [
        ("Volume", True, None),
        ("Cutoff", True, "lane parameter is gone"),
        ("Width", True, acquire.CHANGED_BETWEEN),
        ("Nested", False, "inside a chain"),
    ]
    assert result["tracks"][2] == {
        "track": track_ref("v", "Vox"),
        "lanes": None,
        "method": "automation.lanes.list",
        "reason": "native_unavailable",
        "message": "no lane binding",
    }
    assert [row["lanes"] for row in result["tracks"]] == [4, 0, None, 0]
    start, verse = result["sections"]  # (start) 0-4 and verse 4-12 in 3/4
    assert start["lanes"] == [
        {
            "track": track_ref("k", "Keys"),
            "target": lanes[0]["target"],
            "start": 0.2,
            "end": 0.4,
            "min": 0.2,
            "max": 0.4,
            "travel": 0.2,
            "direction": "up",
            "travelPerBar": round(0.2 / (4 / 3), 4),
            "rampIntoEnd": round(0.4 - (0.2 + 0.4 * 1 / 8), 4),
        }
    ]
    assert (verse["lanes"][0]["end"], verse["lanes"][0]["max"], verse["lanes"][0]["direction"]) == (0.6, 0.6, "up")


def test_a_lane_value_holds_ramps_and_extends_past_its_points():
    lane = Lane(
        track_ref("k"), None, None, 3, None, 0, (Point(4, 0.0, True), Point(8, 1.0, False), Point(12, 0.5, False))
    )
    assert [lane.value(b) for b in (0, 6, 8, 10, 20)] == [0.0, 0.0, 1.0, 0.75, 0.5]
    assert [lane.value(b, left=True) for b in (4, 8, 12)] == [0.0, 0.0, 0.5]
    falling = Lane(track_ref("k"), None, None, 2, None, 0, (Point(0, 1.0, False), Point(16, 0.0, False)))
    rows = automation_module.section_rows(song([]).song, [falling], 0, 16)
    assert (rows[0]["direction"], rows[0]["rampIntoEnd"]) == ("down", -0.25)
    flat = Lane(track_ref("k"), None, None, 1, None, 0, (Point(0, 0.5, False),))
    assert automation_module.section_rows(song([]).song, [flat], 0, 4)[0]["direction"] == "flat"


def test_a_step_exactly_at_a_section_end_belongs_to_the_next_section():
    held = Lane(track_ref("k"), None, None, 2, None, 0, (Point(0, 0.2, True), Point(8, 0.9, True)))
    stepped = Lane(
        track_ref("k"), None, None, 3, None, 0, (Point(0, 0.0, False), Point(8, 0.5, False), Point(8, 1.0, False))
    )
    model_ = song([]).song
    for lane, arriving, after in ((held, 0.2, 0.9), (stepped, 0.5, 1.0)):
        (a,) = automation_module.section_rows(model_, [lane], 0, 8)
        (b,) = automation_module.section_rows(model_, [lane], 8, 16)
        assert (a["end"], a["max"]) == (arriving, arriving)
        assert b["start"] == after


def test_the_automation_of_a_midi_file_is_null_with_a_reason():
    assert run("automation", song([KEYS]))["reason"] == automation_module.NO_AUTOMATION


@pytest.mark.parametrize("include_muted", [False, True])
@pytest.mark.parametrize("keep_unreadable", [False, True])
@pytest.mark.parametrize("inputs", [frozenset(), frozenset({"mixer", "devices", "automation"})])
def test_the_one_job_read_gives_the_song_of_the_individual_reads(inputs, keep_unreadable, include_muted):
    """The old path (each read a call) and the new (one project.read job, replayed) acquire the same song, the
    unreadable elements included: Host fails routing, sidechain, lanes and a lane's points for some of its tracks."""
    kept = {"include_muted": include_muted, "keep_unreadable": keep_unreadable, "inputs": inputs}
    individually = asyncio.run(acquire.acquire(Host(), 5000, **kept))
    one_job = asyncio.run(acquire.from_host(Host(), 5000, **kept))
    assert one_job == individually
    assert one_job.source.get("unknown") == individually.source.get("unknown")


def test_the_job_is_read_page_by_page_and_the_first_answer_of_a_read_stands():
    pages = [
        {
            "reads": [
                {"method": "tracks.list", "result": {"n": 1}},
                {"method": "tracks.get", "target": 1, "result": 1},
            ],
            "truncated": {"shown": 1, "total": 2, "nextOffset": 1},
        },
        {
            "reads": [
                {"method": "tracks.list", "result": {"n": 2}},
                {"method": "tracks.get", "target": 2, "result": 2},
            ],
        },
    ]
    asked = []

    class Client:
        async def call(self, method, params, timeout_ms):
            asked.append((method, params, timeout_ms))
            return pages[len(asked) - 1]

    replay = asyncio.run(acquire.read_project(Client(), True, frozenset({"mixer", "automation", "notes"})))
    assert asked == [
        ("project.read", {"include": ["automation", "mixer"], "offset": 0, "includeMuted": True}, 60000),
        ("project.read", {"include": ["automation", "mixer"], "offset": 1, "includeMuted": True}, 60000),
    ]
    assert asyncio.run(replay.call("tracks.list", {}, 5000)) == {"n": 1}
    assert [asyncio.run(replay.call("tracks.get", {"target": t}, 5000)) for t in (1, 2)] == [1, 2]
    assert replay.served == {"tracks.list": 1, "tracks.get": 2}


def test_an_error_entry_is_raised_as_the_error_of_the_call_it_stands_for():
    refusal = bridge_error("native_unavailable", "no binding", "read X").error
    replay = acquire.Replay([{"method": "tracks.routing.get", "target": {"id": "t"}, "error": refusal}])
    with pytest.raises(BridgeError) as raised:
        asyncio.run(replay.call("tracks.routing.get", {"target": {"id": "t"}}, 5000))
    assert raised.value.error == refusal


def test_a_later_page_without_its_backbone_is_the_error_it_answered():
    busy = bridge_error("busy", "Another native arranger operation is pending.", "wait").error
    pages = [
        {
            "reads": [{"method": "tracks.list", "result": {}}, {"method": "arranger.list", "result": {}}],
            "truncated": {"shown": 1, "total": 2, "nextOffset": 1},
        },
        {"reads": [{"method": "tracks.list", "result": {}}, {"method": "arranger.list", "error": busy}]},
    ]

    class Client:
        async def call(self, method, params, timeout_ms):
            return pages.pop(0)

    with pytest.raises(BridgeError) as raised:
        asyncio.run(acquire.read_project(Client(), False, frozenset()))
    assert raised.value.error == busy


def test_a_result_left_out_for_the_size_of_the_response_is_read_by_itself():
    left_out = bridge_error("limit_reached", "too large", "read it").error
    asked = []

    class Client:
        async def call(self, method, params, timeout_ms):
            asked.append((method, params, timeout_ms))
            return (
                {"reads": [{"method": "notes.get", "target": {"id": "c"}, "error": left_out}]}
                if method == "project.read"
                else {"notes": []}
            )

    replay = asyncio.run(acquire.read_project(Client(), False, frozenset()))
    assert asyncio.run(replay.call("notes.get", {"target": {"id": "c"}}, 60000)) == {"notes": []}
    assert asked[-1] == (
        "notes.get",
        {"target": {"id": "c"}},
        TOOLS["notes.get"].max_timeout_ms,
    )  # not the call's 60000


def test_a_backbone_read_left_out_for_size_is_read_by_itself():
    left_out = bridge_error("limit_reached", "too large", "read it").error

    class Client:
        async def call(self, method, params, timeout_ms):
            if method == "project.read":
                return {"reads": [{"method": "tracks.list", "error": left_out}]}
            return {"tracks": []}

    replay = asyncio.run(acquire.read_project(Client(), False, frozenset()))
    assert asyncio.run(replay.call("tracks.list", {}, 5000)) == {"tracks": []}


def test_folded_group_rows_and_child_tracks_acquire_cleanly_through_project_read():
    bus = track_ref("g", "Bus")

    class FoldedHost(Host):
        def __init__(self):
            super().__init__()
            self.tracks.insert(
                0,
                {
                    "ref": bus,
                    "name": "Bus",
                    "type": "Group",
                    "isGroup": True,
                    "groupExpanded": False,
                    "parent": None,
                    "depth": 0,
                    "parentResolved": True,
                    "mute": False,
                },
            )
            self.tracks[1]["depth"] = 1
            self.tracks[1]["parentResolved"] = True

        def tracks_list(self, params):
            return {
                "tracks": self.tracks,
                "tree": {"complete": True, "groupsPresent": True, "collapsedGroups": 1},
                "window": {"complete": True},
            }

        def devices_list(self, params):
            if params["target"]["id"] == "g":
                return {"devices": []}
            return super().devices_list(params)

    model = asyncio.run(acquire.from_host(FoldedHost(), 5000, inputs=frozenset({"mixer", "devices"})))
    assert model.source["complete"] is True
    assert [(t.name, len(t.notes), t.regions) for t in model.tracks] == [
        ("Keys", 1, (Region(0, 8),)),
        ("Drums", 1, (Region(4, 8),)),
        ("Vox", 0, (Region(8, 12),)),
    ]
    assert model.track_rows[0]["ref"] == bus
    assert model.track_rows[0]["groupExpanded"] is False
    assert model.track_rows[1]["parent"] == bus


@pytest.mark.usefixtures("music21")
def test_harmony_normalizes_single_note_flat_spelling_without_touching_triads():
    track = Track("k", "Keys", "instrument", chords([(63,), (70,), (64, 68, 71)]))
    out = run("harmony", song([track], end=12))
    assert [bar["chord"] for bar in out["bars"]] == ["Eb", "Bb", "E-major triad"]


@pytest.mark.parametrize(
    "bad_truncated", [{"nextOffset": 0}, {"nextOffset": -1}, {"nextOffset": True}, {"nextOffset": "5"}, "bad"]
)
def test_read_project_rejects_non_advancing_offset(bad_truncated):
    class StalledClient:
        async def call(self, method, params, timeout_ms):
            return {"reads": [], "truncated": bad_truncated}

    with pytest.raises(BridgeError) as raised:
        asyncio.run(acquire.read_project(StalledClient(), False, frozenset()))
    assert raised.value.error["reason"] == "internal"


def test_replay_falls_back_to_live_client_and_keeps_key_error_offline():
    calls = []

    class LiveClient:
        async def call(self, method, params, timeout_ms):
            calls.append((method, params, timeout_ms))
            return {"tracks": []}

    live_replay = acquire.Replay([], LiveClient())
    assert asyncio.run(live_replay.call("tracks.list", {}, 5000)) == {"tracks": []}
    assert calls == [("tracks.list", {}, 5000)]

    for offline_client in (acquire._NoHost(), None):
        offline_replay = acquire.Replay([], offline_client)
        with pytest.raises(KeyError):
            asyncio.run(offline_replay.call("tracks.list", {}, 5000))

    left_out = bridge_error("limit_reached", "too large", "read it").error
    unbacked = acquire.Replay([{"method": "notes.get", "target": {"id": "c"}, "error": left_out}], None)
    with pytest.raises(BridgeError) as raised:
        asyncio.run(unbacked.call("notes.get", {"target": {"id": "c"}}, 5000))
    assert raised.value.error == left_out


def test_mixer_guards_parent_cycles_and_missing_send_effect_tracks():
    a = strip("a", "A", "Group", "-2.0 dB", parent=track_ref("b", "B"))
    b = strip(
        "b",
        "B",
        "Group",
        "-3.0 dB",
        parent=track_ref("a", "A"),
        sends=[Send(Control({"id": "s0"}, 0.5, "-6.0 dB"), "Verb", True, False, None)],
    )
    case = song([KEYS], TWO)
    out = run("mixer", Case(replace(case.song, channels=(a, b)), case.sections))
    assert [row["pathDb"] for row in out["channels"]] == [None, None]
    assert out["sends"] == []


def test_meter_of_strips_tick_suffix_and_signature_of_guards_unparseable_displays():
    assert acquire.meter_of("3/4,16") == ConstantMeter(3)
    assert acquire.meter_of("4/4,16") == ConstantMeter(4)
    assert acquire.meter_of("3+3+2/8,16") == ConstantMeter(4)
    for bad in ("0/4", "4/0", "-3/4", "3/-4", "not a signature"):
        with pytest.raises(ValueError, match=r"invalid time signature|not enough values to unpack"):
            acquire.meter_of(bad)
    ticked = read_lanes(timeSignature=[point(0, "3/4,16"), point(12, "4/4,16")])
    assert ticked.meter == ConstantMeter(3)
    assert ticked.source["timeSignature"] == "3/4,16"
    for bad_display in ("not a signature", ""):
        fallback = read_lanes(timeSignature=[point(0, bad_display)])
        assert fallback.meter == ConstantMeter(3)
        assert fallback.source["timeSignature"] == "3/4"
        assert fallback.source["complete"] is False
        assert fallback.source["unknown"] == [
            {
                "element": "timeSignatureLane",
                "method": "automation.points.get",
                "reason": "unreadable_time_signature",
                "beat": 0.0,
                "display": bad_display,
            }
        ]


def test_from_midi_supersedes_same_beat_tempo_events(tmp_path):
    same_start = write_midi(
        tmp_path / "same_start.mid",
        [{"name": "Lead", "events": note_events(0, 480, 72)}],
        tempos=[(0, 120), (0, 140)],
    )
    model_start = acquire.from_midi(same_start)
    assert isinstance(model_start.tempo, ConstantTempo)
    assert model_start.tempo.bpm == pytest.approx(140.0, rel=1e-4)
    assert "tempoChanges" not in model_start.source

    cancelled = write_midi(
        tmp_path / "cancelled.mid",
        [{"name": "Lead", "events": note_events(0, 2400, 72)}],
        tempos=[(0, 120), (1920, 90), (1920, 120)],
    )
    model_cancelled = acquire.from_midi(cancelled)
    assert isinstance(model_cancelled.tempo, ConstantTempo)
    assert model_cancelled.tempo.bpm == pytest.approx(120.0, rel=1e-4)

    stepped = write_midi(
        tmp_path / "stepped.mid",
        [{"name": "Lead", "events": note_events(0, 2400, 72)}],
        tempos=[(0, 120), (1920, 90), (1920, 140)],
    )
    model_stepped = acquire.from_midi(stepped)
    assert isinstance(model_stepped.tempo, PiecewiseTempo)
    assert [(b, round(bpm, 3)) for b, bpm in model_stepped.tempo.changes] == [(0.0, 120.0), (4.0, 140.0)]
    assert model_stepped.source["tempoChanges"] == 2


def test_automation_movement_captures_interior_vertical_steps():
    sawtooth = Lane(
        track_ref("k"),
        None,
        None,
        4,
        None,
        0,
        (
            Point(0.0, 0.0, False),
            Point(4.0, 1.0, False),
            Point(4.0, 0.0, False),
            Point(8.0, 0.0, False),
        ),
    )
    assert automation_module.movement(sawtooth, 0.0, 8.0) == {
        "start": 0.0,
        "end": 0.0,
        "min": 0.0,
        "max": 1.0,
        "travel": 2.0,
        "direction": "flat",
    }


def test_mixer_silent_faders_excludes_master():
    channels = (
        strip("f", "FX", "Audio", "-Inf dB"),
        strip("m", "Master", "Master", "-Inf dB"),
    )
    case = song([FX], TWO)
    out = run("mixer", Case(replace(case.song, channels=channels), case.sections))
    assert out["silentFaders"] == [track_ref("f", "FX")]


def test_hybrid_density_tracks_notes_and_audio_separately_even_after_crop():
    host = Host()
    keys = host.tracks[0]["ref"]
    host.tracks[0]["type"] = "Hybrid"
    host.clips = [arranger_clip(keys, "k", 0, 6), arranger_clip(keys, "take", 6, 3, "audio")]
    project = asyncio.run(acquire.from_host(host, 5000))
    (track,) = project.tracks
    assert [region.kind for region in track.regions] == ["instrument", "audio"]
    bars = density_module.bar_rows(project)
    assert [(bar["activeTracks"], bar["onsets"]) for bar in bars] == [(1, 1), (0, 0), (1, 0)]
    cropped = crop(project, 3, 9)
    assert density_module.active(cropped, 3, 6) == []
    assert density_module.active(cropped, 6, 9) == ["Keys"]


def test_muted_arranger_clips_keep_editing_metadata_but_contribute_no_sound():
    host = Host()
    host.clips[0]["muted"] = True
    host.clips[2]["muted"] = True
    project = asyncio.run(acquire.from_host(host, 5000))
    metrics = analyze.analyze(project, {"metrics": ["density", "peak"]})["metrics"]
    assert metrics["peak"]["firstSoundBeat"] == 4
    assert [s["layers"] for s in metrics["density"]["sections"]] == [[], ["Drums"]]
    assert sum(b["onsets"] for b in metrics["density"]["bars"]) == 1

    editing = asyncio.run(acquire.from_host(host, 5000, include_muted=True))
    keys, _, vox, _ = editing.tracks
    assert keys.regions[0].slots == ((0.0, 60),)
    assert keys.regions[0].ref == host.clips[0]["ref"]
    assert keys.notes == ()
    assert not keys.sounding(0, 8)
    assert not vox.sounding(8, 12)
    assert not crop(editing, 9, 12).tracks[2].sounding(9, 12)
    unmuted_tracks = replace(editing, tracks=tuple(t for t in editing.tracks if not t.mute))
    assert analyze.analyze(unmuted_tracks, {"metrics": ["peak"]})["metrics"]["peak"]["firstSoundBeat"] == 4


@pytest.mark.anyio
@pytest.mark.parametrize("cut", ["flag", "listed", "lane", "pointsInRange", "total"])
async def test_partial_automation_is_listed_with_a_gap_and_never_extrapolated(cut, monkeypatch):
    host = Host()
    read = host.automation_points_get

    def partial(params):
        result = read(params)
        if params["target"]["id"] == "volume":
            if cut == "flag":
                result["truncated"] = True
            elif cut == "listed":
                result["points"].pop()
            elif cut == "lane":
                result["lane"]["count"] = 3
            else:
                result[cut] = 3
        return result

    monkeypatch.setattr(host, "automation_points_get", partial)
    result = (await run_call({"metrics": ["automation"]}, host)).result["metrics"]["automation"]
    assert result["lanes"][0]["reason"] == "truncated"
    assert all(not section["lanes"] for section in result["sections"])


def test_short_transport_lane_falls_back_to_arranger_meter(monkeypatch):
    host = Host()
    read = host.automation_points_get

    def partial(params):
        if params["target"]["id"] == "timeSignature":
            return {"points": [point(0, "7/8")], "lane": {"count": 2}, "truncated": False}
        return read(params)

    monkeypatch.setattr(host, "automation_points_get", partial)
    project = asyncio.run(acquire.from_host(host, 5000))
    assert project.meter == ConstantMeter(3)
    assert project.source["unknown"][0]["reason"] == "truncated"


def test_automation_metric_rejects_a_short_point_list_in_the_song_model():
    lane = Lane(track_ref("k"), None, "Volume", 2, None, 0, (Point(0, 0.5, False),))
    project = replace(model([]), lanes=(lane,))
    result = run("automation", Case(project, marker_sections(project)))
    assert result["lanes"][0]["reason"] == "truncated"
    assert result["sections"][0]["lanes"] == []


@pytest.mark.anyio
async def test_concurrent_automation_point_deletion_reports_changed_between(monkeypatch):
    host = Host()
    read = host.automation_points_get

    def deleted_between(params):
        result = read(params)
        if params["target"]["id"] == "volume":
            result["points"] = result["points"][:1]
            result["pointsInRange"] = 1
            result["lane"] = {**result["lane"], "count": 1, "pointsHash": "after-delete"}
            result["truncated"] = False
        return result

    monkeypatch.setattr(host, "automation_points_get", deleted_between)
    result = (await run_call({"metrics": ["automation"]}, host)).result["metrics"]["automation"]
    assert result["lanes"][0]["reason"] == acquire.CHANGED_BETWEEN

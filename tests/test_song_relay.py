"""song.beatRelay on synthetic note patterns: a dropped stretch, a whole-band stop at a section boundary, swing."""

import asyncio
import json

import pytest
from audio_support import RATE, tone, write
from fakes import ReadsProject, project_read, track_ref
from pydantic import ValidationError
from song_support import clip

from bitwig_agent.core.invoke import Error, Result, invoke
from bitwig_agent.protocol import validate_call

BARS = 16
HATS = [4 * bar + i / 2 for bar in range(BARS) for i in range(8)]
KICK = [4 * bar + beat for bar in range(BARS) for beat in (0, 2)]
SNARE = [4 * bar + beat for bar in range(BARS) for beat in (1, 3)]


def hit(beat, velocity=100):
    return {"beat": beat, "pitch": 36, "velocity": velocity, "duration": 0.1}


class BeatHost(ReadsProject):
    """A 120 bpm 4/4 project of drum tracks from beat lists, with a marker per (name, beat)."""

    def __init__(self, tracks, markers=()):
        self.refs = {name: track_ref(name) for name in tracks}
        self.notes = {name: [hit(b) for b in beats] for name, beats in tracks.items()}
        self.markers = [
            {"ref": {"kind": "marker", "index": i}, "name": n, "beat": b} for i, (n, b) in enumerate(markers)
        ]

    async def read(self, method, params, timeout_ms=5000):
        if method == "tracks.list":
            rows = [{"ref": r, "type": "Instrument", "parent": None, "mute": False} for r in self.refs.values()]
            return {"tracks": rows, "window": {"complete": True}, "tree": {"complete": True}}
        if method == "arranger.list":
            clips = [clip(self.refs[n], n, 0, 4 * BARS) for n in self.refs]
            return {
                "clips": clips,
                "markers": self.markers,
                "markersComplete": True,
                "tempo": 120,
                "timeSignature": "4/4",
                "window": {"complete": True},
            }
        if method == "notes.get":
            return {"notes": self.notes[params["target"]["name"]], "complete": True}
        if method == "devices.list":
            return {"devices": [{"name": "Drum Machine"}]}
        if method == "automation.points.get":
            return {"points": [], "truncated": False}
        raise AssertionError(method)


def relay(host, **args):
    out = asyncio.run(invoke("song.beatRelay", {"tracks": list(host.refs), **args}, host))
    assert isinstance(out, Result), out
    return out.result


def without(beats, first, last):
    """The beats outside song bars first..last (1-based)."""
    return [b for b in beats if not 4 * (first - 1) <= b < 4 * last]


def test_steady_hats_with_a_dropped_stretch_are_found_with_who_kept_going():
    host = BeatHost({"Hats": without(HATS, 9, 10), "Kick": KICK, "Snare": SNARE})
    out = relay(host)
    first = out["findings"][0]
    assert (first["from"], first["to"]) == ("9:1", "10:4.5")
    assert [s["track"] for s in first["stopped"]] == ["Hats"]
    assert first["stopped"][0]["steadiness"] == 1.0
    assert {c["track"] for c in first["continued"]} == {"Kick", "Snare"}
    assert first["sounding"] == {"before": 3, "during": 2}
    assert first["context"]["everythingStopped"] is False
    assert first["context"]["resumesAt"] == "11:1"
    assert len(out["findings"]) == 1
    assert out["summary"] == {"findings": 1, "offGrid": 0}


def test_a_whole_band_stop_at_a_section_boundary_says_everything_stopped():
    band = {"Hats": HATS, "Kick": KICK, "Snare": SNARE}  # bar 8 is silent; the chorus marker starts bar 9
    host = BeatHost({name: without(beats, 8, 8) for name, beats in band.items()}, markers=[("chorus", 32)])
    out = relay(host)
    top = out["findings"][0]
    assert top["from"] == "8:1"
    assert {s["track"] for s in top["stopped"]} == {"Hats", "Kick", "Snare"}
    assert top["context"]["everythingStopped"] is True
    assert top["context"]["markers"] == [{"name": "chorus", "beat": 32, "relation": "ends at"}]
    assert top["continued"] == []


def test_swung_notes_inside_the_tolerance_are_not_flagged_and_outside_it_are_off_grid():
    swung = [b + 0.08 if i % 2 else b for i, b in enumerate(HATS)]
    host = BeatHost({"Hats": swung, "Kick": KICK})
    out = relay(host)
    assert (out["findings"], out["summary"]["offGrid"]) == ([], 0)
    assert relay(host, toleranceBeats=0.05)["summary"]["offGrid"] == BARS * 4


def test_the_findings_are_ranked_and_the_report_is_paged():
    host = BeatHost({"Hats": without(without(HATS, 6, 6), 11, 14), "Kick": KICK})
    out = relay(host)
    assert [f["id"] for f in out["findings"]] == ["R1", "R2"]
    assert out["findings"][0]["score"] > out["findings"][1]["score"]
    assert out["findings"][0]["from"] == "11:1"
    assert relay(host, limit=1)["truncated"] == {"shown": 1, "total": 2, "nextOffset": 1}


def test_bars_narrows_the_report_and_a_coarser_grid_ignores_the_offbeats():
    host = BeatHost({"Hats": without(HATS, 9, 10), "Kick": KICK})
    assert relay(host, bars="1-8")["findings"] == []
    assert relay(host, bars="9-10", grid="1/4")["findings"][0]["to"] == "10:4"
    assert relay(host, minRun=40)["findings"] == []


def test_ghost_notes_below_the_velocity_floor_do_not_cover_a_position():
    host = BeatHost({"Hats": HATS, "Kick": KICK})
    host.notes["Hats"] = [hit(b, 20 if 36 <= b < 44 else 100) for b in HATS]
    assert relay(host)["findings"] == []
    assert relay(host, minVelocity=50)["findings"][0]["from"] == "10:1"


def test_a_saved_project_read_answers_without_a_host(tmp_path):
    host = BeatHost({"Hats": without(HATS, 9, 10), "Kick": KICK})
    saved = asyncio.run(project_read(host.read, {}))
    path = tmp_path / "project-read.json"
    path.write_text(json.dumps(saved), encoding="utf-8")

    class NoHost:
        async def call(self, *_):
            raise AssertionError("no host call")

    out = asyncio.run(invoke("song.beatRelay", {"tracks": ["Hats", "Kick"], "file": str(path)}, NoHost()))  # type: ignore[arg-type]
    assert isinstance(out, Result)
    assert out.result["findings"][0]["from"] == "9:1"
    path.write_text("[1]", encoding="utf-8")
    again = asyncio.run(invoke("song.beatRelay", {"tracks": ["Hats"], "file": str(path)}, NoHost()))  # type: ignore[arg-type]
    assert isinstance(again, Error)


def test_stems_confirm_the_silence_with_the_existing_onset_detection(tmp_path):
    host = BeatHost({"Hats": without(HATS, 9, 10), "Kick": KICK})
    clicks = [t for beat in HATS for t in [beat / 2]]  # 120 bpm: half a second per beat
    signal = 0 * tone(BARS * 2)
    for second in clicks:
        if not 16 <= second < 20:
            at = int(second * RATE)
            signal[at : at + 480] = tone(0.01, -6)
    path = write(tmp_path / "hats.wav", signal)
    out = relay(host, stems={"Hats": str(path)})
    assert out["findings"][0]["audio"] == {"Hats": {"onsets": 0}}


BAD_ARGS = [
    {"tracks": []},
    {"tracks": ["A"], "grid": "1/3"},
    {"tracks": ["A"], "file": "rel.json"},
    {"tracks": ["A"], "stems": {"A": "/x.mp3"}},
]


@pytest.mark.parametrize("bad", BAD_ARGS)
def test_the_call_validates_its_arguments(bad):
    with pytest.raises(ValidationError):
        validate_call("song.beatRelay", bad)


def test_an_unknown_track_is_refused_with_the_tracks_there_are():
    out = asyncio.run(invoke("song.beatRelay", {"tracks": ["Nope"]}, BeatHost({"Hats": HATS})))  # type: ignore[arg-type]
    assert isinstance(out, Error)
    assert "Hats" in str(out.error)

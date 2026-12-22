"""song.beatRelay on synthetic note patterns and synthetic stems (no project data)."""

import asyncio
import itertools
import json

import pytest
from audio_support import RATE, tone, write
from fakes import ReadsProject, project_read, track_ref
from pydantic import ValidationError
from song_support import clip

from bitwig_agent.analysis.sections import ConstantMeter, ConstantTempo
from bitwig_agent.audio import analysis as audio_analysis
from bitwig_agent.core.invoke import Error, Result, invoke
from bitwig_agent.project_analysis.model import Note, Song, Track
from bitwig_agent.protocol import validate_call
from bitwig_agent.song import relay as relay_core

BARS = 16
Q = list(range(4 * BARS))  # a quarter note on every beat
HATS = [4 * bar + i / 2 for bar in range(BARS) for i in range(8)]
KICK = [4 * bar + beat for bar in range(BARS) for beat in (0, 2)]
SNARE = [4 * bar + beat for bar in range(BARS) for beat in (1, 3)]
SECONDS_PER_BEAT = 0.5  # 120 bpm
GHOST = 20


def hit(beat, velocity=100):
    return {"beat": beat, "pitch": 36, "velocity": velocity, "duration": 0.1}


def lane_point(beat, display, value=0.5, interpolation="hold"):
    return {"beat": beat, "value": value, "display": display, "interpolation": interpolation}


class BeatHost(ReadsProject):
    """A 120 bpm 4/4 project of drum tracks from beat lists (keyed by track id, named after it), one 16-bar clip each."""

    def __init__(self, tracks, markers=()):
        self.refs = {tid: track_ref(tid) for tid in tracks}
        self.beats = dict(tracks)
        self.clips = {tid: [clip(ref, tid, 0, 4 * BARS)] for tid, ref in self.refs.items()}
        self.markers = [
            {"ref": {"kind": "marker", "index": i}, "name": n, "beat": b} for i, (n, b) in enumerate(markers)
        ]
        self.tempo: float | None = 120
        self.signature, self.lanes, self.complete = "4/4", {}, True
        self.soft: set[float] = set()  # beats played at a ghost-note velocity

    async def read(self, method, params, timeout_ms=5000):
        if method == "tracks.list":
            rows = [{"ref": r, "type": "Instrument", "parent": None, "mute": False} for r in self.refs.values()]
            return {"tracks": rows, "window": {"complete": True}, "tree": {"complete": True}}
        if method == "arranger.list":
            return {
                "clips": [c for clips in self.clips.values() for c in clips],
                "markers": self.markers,
                "markersComplete": True,
                "tempo": self.tempo,
                "timeSignature": self.signature,
                "window": {"complete": True},
            }
        if method == "notes.get":
            target = params["target"]
            placed = next(c for c in self.clips[target["track"]["id"]] if c["ref"] == target)
            start, end = placed["start"], placed["start"] + placed["length"]
            beats = self.beats[target["track"]["id"]]
            notes = [hit(b - start, GHOST if b in self.soft else 100) for b in beats if start <= b < end]
            return {"notes": notes, "complete": self.complete}
        if method == "devices.list":
            return {"devices": [{"name": "Drum Machine"}]}
        if method == "automation.points.get":
            return {"points": self.lanes.get(params["target"]["id"], []), "truncated": False}
        raise AssertionError(method)


def call(host, **args):
    return asyncio.run(invoke("song.beatRelay", {"tracks": list(host.refs), **args}, host))


def relay(host, **args):
    out = call(host, **args)
    assert isinstance(out, Result), out
    return out.result


def refused(host, **args):
    out = call(host, **args)
    assert isinstance(out, Error), out
    return out.error


def without(beats, first, last):
    """The beats outside song bars first..last (1-based)."""
    return [b for b in beats if not 4 * (first - 1) <= b < 4 * last]


def minus(beats, *drop):
    return [b for b in beats if b not in drop]


def stem(tmp_path, name, seconds, length=BARS * 4 * SECONDS_PER_BEAT):
    """A stem of 10 ms -6 dBFS 997 Hz pulses starting at the given seconds."""
    signal = 0 * tone(length)
    for at in (round(second * RATE) for second in seconds):
        signal[at : at + 480] = tone(0.01, -6)
    return str(write(tmp_path / f"{name}.wav", signal))


def test_steady_hats_with_a_dropped_stretch_are_found_with_who_kept_going():
    host = BeatHost({"Hats": without(HATS, 9, 10), "Kick": KICK, "Snare": SNARE})
    out = relay(host)
    first = out["findings"][0]
    assert (first["from"], first["to"], first["id"], first["rank"]) == ("9:1", "10:4.5", "E32.0", 1)
    assert [s["track"] for s in first["stopped"]] == ["Hats"]
    assert first["stopped"][0]["steadiness"] == 1.0
    assert first["stopped"][0]["priorOnsetsPerBar"] == 8
    assert {c["track"] for c in first["continued"]} == {"Kick", "Snare"}
    assert first["sounding"] == {"before": 3, "beforeFromBeat": 16.0, "during": 2}
    assert first["context"]["everythingStopped"] is False
    assert first["context"]["resumesAt"] == "11:1"
    assert len(out["findings"]) == 1
    assert out["summary"] == {"findings": 1, "offGrid": 0}
    assert out["originBeat"] == 0
    assert out["meter"] == {"timeSignature": "4/4", "beatsPerBar": 4}
    assert out["params"] == {
        "toleranceBeats": 0.125,
        "minVelocity": 1,
        "lookbackBars": 4,
        "steadyShare": 0.75,
        "minRun": 2,
    }
    assert out["analyzed"] == {"startBeat": 0.0, "endBeat": 64.0}


def test_a_whole_band_stop_at_a_section_boundary_says_everything_stopped():
    band = {"Hats": HATS, "Kick": KICK, "Perc": Q}  # bar 8 is silent; the chorus marker starts bar 9
    host = BeatHost({name: without(beats, 8, 8) for name, beats in band.items()}, markers=[("chorus", 32)])
    top = relay(host)["findings"][0]
    assert top["from"] == "8:1"
    assert {s["track"] for s in top["stopped"]} == {"Hats", "Kick", "Perc"}
    assert top["union"][0]["missed"] == 8
    assert top["context"]["everythingStopped"] is True
    assert top["context"]["markers"] == [{"name": "chorus", "beat": 32, "relation": "ends at"}]
    assert top["continued"] == []


def test_swung_notes_inside_the_tolerance_are_not_flagged_and_outside_it_are_off_grid():
    swung = [b + 0.08 if i % 2 else b for i, b in enumerate(HATS)]
    host = BeatHost({"Hats": swung, "Kick": KICK})
    out = relay(host)
    assert (out["findings"], out["summary"]["offGrid"]) == ([], 0)
    assert out["tracks"][0]["maxSnapErrorBeats"] == 0.08
    assert relay(host, toleranceBeats=0.05)["summary"]["offGrid"] == BARS * 4


def test_the_findings_are_ranked_and_paged_and_their_ids_do_not_depend_on_either():
    host = BeatHost({"Hats": without(without(HATS, 6, 6), 11, 14), "Kick": KICK})
    out = relay(host)
    assert [f["rank"] for f in out["findings"]] == [1, 2]
    assert out["findings"][0]["score"] > out["findings"][1]["score"]
    assert out["findings"][0]["from"] == "11:1"
    second = relay(host, limit=1, offset=1)
    assert second["findings"][0]["id"] == out["findings"][1]["id"]
    assert relay(host, limit=1)["truncated"] == {"shown": 1, "total": 2, "nextOffset": 1}
    only = relay(host, event=out["findings"][1]["id"])["findings"]
    assert [f["id"] for f in only] == [out["findings"][1]["id"]]
    assert refused(host, event="E1.0")["reason"] == "invalid_params"


def test_bars_narrows_the_report_and_a_coarser_grid_ignores_the_offbeats():
    host = BeatHost({"Hats": without(HATS, 9, 10), "Kick": KICK})
    assert relay(host, bars="1-8")["findings"] == []
    assert relay(host, bars="9-10", grid="1/4")["findings"][0]["to"] == "10:4"
    assert relay(host, minRun=40)["findings"] == []


def test_ghost_notes_below_the_velocity_floor_do_not_cover_a_position():
    host = BeatHost({"Hats": HATS, "Kick": KICK})
    host.soft = {b for b in HATS if 36 <= b < 44}
    assert relay(host)["findings"] == []
    assert relay(host, minVelocity=50)["findings"][0]["from"] == "10:1"


def test_overlapping_runs_keep_every_run_and_the_window_holds_every_miss(tmp_path):
    host = BeatHost({"A": minus(Q, 16, 17, 18, 20, 21), "B": minus(Q, 17, 18, 19, 20)}, markers=[("cue", 21)])
    b_stem = stem(tmp_path, "b", [b * SECONDS_PER_BEAT for b in minus(Q, 17, 18, 19, 20)] + [10.25])
    out = relay(host, stems={"B": b_stem})
    assert len(out["findings"]) == 1
    event = out["findings"][0]
    assert (event["startBeat"], event["endBeat"], event["from"], event["to"]) == (16.0, 22.0, "5:1", "6:2")
    a, b = event["stopped"]
    assert [(r["missed"], r["resumesAt"]) for r in a["runs"]] == [(3, "5:4"), (2, "6:3")]
    assert [(r["missed"], r["startBeat"], r["endBeat"]) for r in b["runs"]] == [(4, 17.0, 21.0)]
    assert b["runs"][0]["audio"] == {"startSeconds": 8.5, "endSeconds": 10.5, "onsets": 1}
    assert event["context"]["resumesAt"] == "6:3"
    assert event["context"]["markers"] == [{"name": "cue", "beat": 21, "relation": "inside"}]


def test_no_miss_falls_outside_its_window_for_any_pair_of_dropped_spans():
    params = relay_core.Params(4, 0.125, 1, 4, 0.75, 2)
    outside = 0
    for a, la, b, lb in itertools.product(range(16, 22), range(2, 6), range(16, 22), range(2, 6)):
        dropped = {"A": set(range(a, a + la)), "B": set(range(b, b + lb))}
        tracks = [
            Track(name, name, "instrument", tuple(Note(float(x), 0.1, 36, 100) for x in Q if x not in gone))
            for name, gone in dropped.items()
        ]
        song = Song(tuple(tracks), (), ConstantMeter(4.0), ConstantTempo(120.0), 64.0)
        windows = [(f["startBeat"], f["endBeat"]) for f in relay_core.find(song, tracks, params, 16)["findings"]]
        misses = dropped["A"] | dropped["B"]
        outside += sum(1 for m in misses if not any(lo <= m < hi for lo, hi in windows))
    assert outside == 0


def test_union_evidence_is_never_copied_onto_a_track_that_kept_its_pattern():
    beat_three = [4 * bar + 2 for bar in range(BARS)]
    out = relay(BeatHost({"A": minus(Q, 16, 17), "B": beat_three}))
    (event,) = out["findings"]
    assert [(s["track"], s["missed"]) for s in event["stopped"]] == [("A", 2)]
    assert event["union"][0]["missed"] == 2
    assert event["score"] == 1.0
    event = relay(BeatHost({"A": minus(Q, 16, 17), "B": [16.5, 17.5, 18.5, 19.5]}))["findings"][0]
    assert [s["track"] for s in event["stopped"]] == ["A"]
    assert event["continued"] == [{"track": "B", "onsets": 2}]
    assert event["sounding"]["during"] == 1
    assert event["context"]["everythingStopped"] is False


def test_an_alternating_relay_that_drops_its_handoff_is_a_union_finding_with_no_track_to_blame():
    odd, even = ([b for b in Q if b // 4 % 2 == parity] for parity in (0, 1))
    (event,) = relay(BeatHost({"A": odd, "B": minus(even, 20, 21)}))["findings"]
    assert event["stopped"] == []
    assert (event["union"][0]["from"], event["union"][0]["missed"]) == ("6:1", 2)
    assert event["score"] == 1.0


def test_single_misses_that_resumed_stay_in_the_history():
    assert relay(BeatHost({"A": minus(Q, 17, 21, 25, 29, 33, 34)}))["findings"] == []
    (event,) = relay(BeatHost({"A": [b for b in Q if not 32 <= b < 48]}))["findings"]
    assert event["stopped"][0]["missed"] == 16
    assert len(event["stopped"][0]["runs"]) == 1


def test_bars_only_filters_findings_of_the_whole_song_and_is_cut_to_the_song():
    host = BeatHost({"A": [b for b in Q if not 16 <= b < 24]})
    whole = relay(host)["findings"]
    assert relay(host, bars="6")["findings"] == whole
    assert whole[0]["from"] == "5:1"
    cut = relay(host, bars="1-20")
    assert cut["findings"] == whole
    assert cut["barRange"] == {"from": 1, "to": 16, "songBars": [1, 16], "clamped": True}
    assert refused(host, bars="17-24")["reason"] == "invalid_params"


def test_notes_that_stop_inside_a_longer_clip_give_the_same_finding_by_default_and_for_the_whole_range():
    host = BeatHost({"A": Q[:16]})
    whole = relay(host)["findings"]
    assert relay(host, bars="1-16")["findings"] == whole
    (event,) = whole
    run = event["stopped"][0]["runs"][0]
    assert (run["missed"], run["endedBy"], run["resumesAt"]) == (48, "end", None)


@pytest.mark.parametrize("extra", [17.5, 16.5])
def test_everything_stopped_and_the_counts_read_the_same_half_open_window(extra):
    event = relay(BeatHost({"A": [*minus(Q, 16, 17), extra]}))["findings"][0]
    assert (event["startBeat"], event["endBeat"]) == (16.0, 18.0)
    assert event["context"]["everythingStopped"] is False
    assert event["sounding"]["during"] == 1
    run = event["stopped"][0]["runs"][0]
    assert (run["missed"], run["soundingAt"]) == (2, [f"5:{extra - 15:g}"])


@pytest.mark.parametrize(("second", "count"), [(8.0, 1), (7.95, 0), (10.0, 0)])
def test_a_stem_pulse_counts_when_it_starts_inside_the_window(tmp_path, second, count):
    host = BeatHost({"A": [b for b in Q if not 16 <= b < 20]})
    run = relay(host, stems={"A": stem(tmp_path, "a", [second])})["findings"][0]["stopped"][0]["runs"][0]
    assert run["audio"] == {"startSeconds": 8.0, "endSeconds": 10.0, "onsets": count}


@pytest.mark.parametrize("bpm", [90, 144, 180])
def test_a_stem_pulse_on_the_window_edge_frames_counts_at_the_start_and_not_at_the_end(tmp_path, bpm):
    host = BeatHost({"A": [b for b in Q if not 16 <= b < 20]})
    host.tempo = bpm
    beat = 60 / bpm
    for edge, count in ((16, 1), (20, 0)):
        path = stem(tmp_path, f"a{edge}", [round(edge * beat * RATE) / RATE], length=len(Q) * beat)
        run = relay(host, stems={"A": path})["findings"][0]["stopped"][0]["runs"][0]
        assert run["audio"]["onsets"] == count, (bpm, edge)


def test_a_stem_shorter_than_the_window_and_a_missing_tempo_are_reported_not_counted_as_silence(tmp_path):
    host = BeatHost({"A": [b for b in Q if not 16 <= b < 20]})
    short = relay(host, stems={"A": stem(tmp_path, "a", [8.0], length=9.0)})
    assert short["findings"][0]["stopped"][0]["runs"][0]["audio"]["audioEndsAt"] == 9.0
    host.tempo = None
    event = relay(host, stems={"A": stem(tmp_path, "b", [8.0])})["findings"][0]
    assert event["stopped"][0]["runs"][0]["audio"] == {"skipped": "no_tempo"}
    assert event["stopped"][0]["missed"] == 4


def test_tempo_ramps_and_meter_changes_the_map_does_not_follow_are_surfaced(tmp_path):
    host = BeatHost({"A": [b for b in Q if not 16 <= b < 20]})
    host.lanes = {
        "tempo": [
            lane_point(0, "120 bpm", (120 - 20) / 646, "linear"),
            lane_point(64, "60 bpm", (60 - 20) / 646),
        ],
        "timeSignature": [lane_point(0, "4/4"), lane_point(32, "3/4")],
    }
    out = relay(host, stems={"A": stem(tmp_path, "a", [8.0])})
    audio = out["findings"][0]["stopped"][0]["runs"][0]["audio"]
    assert set(audio["mappingCaveats"]) == {"ramps_not_followed", "meter_changes_not_followed"}
    assert {u["reason"] for u in out["source"]["unknown"]} == {"ramps_not_followed", "meter_changes_not_followed"}


def saved_file(tmp_path, host, change):
    saved = asyncio.run(project_read(host.read, {}))
    notes = next(e for e in saved["reads"] if e["method"] == "notes.get")
    change(saved["reads"], notes)
    path = tmp_path / "project-read.json"
    path.write_text(json.dumps(saved), encoding="utf-8")
    return str(path)


class NoHost:
    async def call(self, *_):
        raise AssertionError("no host call")


def from_file(path, tracks):
    return asyncio.run(invoke("song.beatRelay", {"tracks": tracks, "file": path}, NoHost()))  # type: ignore[arg-type]


def test_a_saved_project_read_answers_without_a_host(tmp_path):
    host = BeatHost({"Hats": without(HATS, 9, 10), "Kick": KICK})
    out = from_file(saved_file(tmp_path, host, lambda *_: None), ["Hats", "Kick"])
    assert isinstance(out, Result)
    assert out.result["findings"][0]["from"] == "9:1"
    (tmp_path / "bad.json").write_text("[1]", encoding="utf-8")
    assert isinstance(from_file(str(tmp_path / "bad.json"), ["Hats"]), Error)


def drop(reads, entry):
    reads.remove(entry)


def too_large(_, entry):
    entry.pop("result")
    entry["error"] = {"reason": "limit_reached", "message": "left out for its size"}


@pytest.mark.parametrize(("change", "reason"), [(drop, "not_in_file"), (too_large, "limit_reached")])
def test_a_file_without_a_notes_read_names_what_is_missing(tmp_path, change, reason):
    host = BeatHost({"A": Q})
    out = from_file(saved_file(tmp_path, host, change), ["A"])
    assert isinstance(out, Error)
    assert out.error["reason"] == "invalid_file"
    assert out.error["details"]["missing"] == [
        {"method": "notes.get", "target": host.clips["A"][0]["ref"], "reason": reason}
    ]


def corrupt(result):
    def change(_, entry):
        entry["result"] = result

    return change


@pytest.mark.parametrize(
    "result", [None, {}, [], {"notes": None}, {"notes": [{"beat": 0}]}, {"notes": [], "complete": 1}]
)
def test_a_notes_read_that_is_not_a_notes_result_is_invalid_not_silent(tmp_path, result):
    host = BeatHost({"A": Q})
    out = from_file(saved_file(tmp_path, host, corrupt(result)), ["A"])
    assert isinstance(out, Error)
    assert out.error["reason"] == "invalid_file"
    (missing,) = out.error["details"]["missing"]
    assert (missing["method"], missing["target"], missing["reason"]) == (
        "notes.get",
        host.clips["A"][0]["ref"],
        "invalid_result",
    )


def test_a_duplicate_key_in_a_saved_file_is_invalid_file(tmp_path):
    path = tmp_path / "dup.json"
    path.write_text('{"reads": [], "reads": []}', encoding="utf-8")
    out = from_file(str(path), ["A"])
    assert isinstance(out, Error)
    assert out.error["reason"] == "invalid_file"
    assert "Duplicate" in out.error["message"]


def test_a_legal_empty_track_is_silent_and_a_partial_one_is_unknown(tmp_path):
    empty = from_file(saved_file(tmp_path, BeatHost({"A": []}), lambda *_: None), ["A"])
    assert isinstance(empty, Result)
    assert empty.result["silentTracks"] == ["A"]
    partial = from_file(saved_file(tmp_path, BeatHost({"A": []}), corrupt({"notes": [], "complete": False})), ["A"])
    assert isinstance(partial, Result)
    assert partial.result["silentTracks"] == []
    assert partial.result["tracks"][0]["unknownSpans"]


def test_a_partial_notes_read_is_unknown_and_never_a_confirmed_gap(tmp_path):
    host = BeatHost({"A": without(Q, 5, 5)})
    path = saved_file(tmp_path, host, lambda _, entry: entry["result"].update(complete=False))
    out = from_file(path, ["A"])
    assert isinstance(out, Result)
    assert (out.result["findings"], out.result["silentTracks"]) == ([], [])
    assert out.result["tracks"][0]["unknownSpans"] == [[0.0, 64.0]]
    assert out.result["source"]["partialClips"][0]["track"] == "A"


def test_an_ambiguous_name_is_refused_with_its_candidates_and_an_id_picks_one():
    host = BeatHost({"k1": Q, "k2": without(Q, 5, 5)})
    for tid in host.refs:
        host.refs[tid]["name"] = "Kick"
    error = refused(host, tracks=["Kick"])
    assert error["reason"] == "ambiguous_name"
    assert error["details"]["candidates"] == {"Kick": [host.refs["k1"], host.refs["k2"]]}
    assert relay(host, tracks=["k1"])["findings"] == []
    assert len(relay(host, tracks=["k2"])["findings"]) == 1
    assert refused(host, tracks=["k1", "k1"])["reason"] == "invalid_params"


def same_name(host):
    for tid in host.refs:
        host.refs[tid]["name"] = "Dup"
    return host


def test_same_name_tracks_keep_their_own_partial_reads_and_stems(tmp_path):
    host = same_name(BeatHost({"a": [b for b in Q if not 16 <= b < 20], "b": Q}))
    path = saved_file(
        tmp_path,
        host,
        lambda reads, _: [
            e["result"].update(complete=False)
            for e in reads
            if e["method"] == "notes.get" and e["target"]["track"]["id"] == "b"
        ],
    )
    out = asyncio.run(invoke("song.beatRelay", {"tracks": ["a"], "file": path}, NoHost()))  # type: ignore[arg-type]
    assert isinstance(out, Result)
    assert len(out.result["findings"]) == 1
    assert "unknownSpans" not in out.result["tracks"][0]
    both = same_name(BeatHost({"a": [b for b in Q if not 16 <= b < 20], "b": [b for b in Q if not 16 <= b < 20]}))
    one = stem(tmp_path, "a", [8.0])
    audio = [
        [r.get("audio") for r in s["runs"]]
        for s in relay(both, tracks=["a", "b"], stems={"a": one})["findings"][0]["stopped"]
    ]
    assert audio == [[{"startSeconds": 8.0, "endSeconds": 10.0, "onsets": 1}], [None]]
    assert refused(both, tracks=["a", "b"], stems={"Dup": one})["reason"] == "ambiguous_name"


def test_a_grid_that_does_not_divide_the_bar_is_refused_with_the_grids_that_do():
    eighths = [3.5 * bar + i / 2 for bar in range(BARS) for i in range(7)]
    host = BeatHost({"A": [b for b in eighths if not 14 <= b < 17.5]})
    host.signature = "7/8"
    host.clips["A"] = [clip(host.refs["A"], "A", 0, 3.5 * BARS)]
    error = refused(host, grid="1/4")
    assert error["details"]["grids"] == ["1/8", "1/16", "1/24"]
    out = relay(host, grid="1/8")
    assert out["positionsPerBar"] == 7
    assert out["findings"][0]["stopped"][0]["missed"] == 7


def test_triplets_snap_to_a_triplet_grid_and_the_snap_error_shows_on_a_straight_one():
    triplets = [b + i / 3 for b in Q for i in range(3)]
    host = BeatHost({"A": [t for t in triplets if not 16 <= t < 20]})
    straight = relay(host)
    assert straight["tracks"][0]["offGrid"] == 0
    assert straight["tracks"][0]["maxSnapErrorBeats"] == 0.083
    triplet = relay(host, grid="1/12")
    assert (triplet["positionsPerBar"], triplet["tracks"][0]["maxSnapErrorBeats"]) == (12, 0.0)
    assert triplet["findings"][0]["stopped"][0]["missed"] == 12


def test_half_a_cell_goes_to_the_later_cell_and_onsets_sharing_a_cell_are_counted():
    sixteenths = [b / 4 + 0.125 for b in range(4 * len(Q))]
    out = relay(BeatHost({"A": sixteenths, "B": [0.0, 0.05, *Q[1:]]}))
    a, b = out["tracks"]
    assert (a["offGrid"], a["merged"], a["maxSnapErrorBeats"]) == (0, 0, 0.125)
    assert b["merged"] == 1


def test_a_finding_names_the_clip_and_content_beat_to_read():
    host = BeatHost({"A": [b for b in Q if not 16 <= b < 20]})
    stopped = relay(host)["findings"][0]["stopped"][0]
    assert stopped["runs"][0]["clips"] == [
        {"ref": host.clips["A"][0]["ref"], "startBeat": 16.0, "endBeat": 20.0, "contentBeat": 16.0, "loopPass": 0}
    ]
    assert stopped["ref"] == host.refs["A"]


def test_a_finding_where_no_clip_plays_is_an_empty_stretch_between_its_neighbours():
    host = BeatHost({"A": [b for b in Q if not 32 <= b < 40]})
    ref = host.refs["A"]
    host.clips["A"] = [clip(ref, "one", 0, 32), clip(ref, "two", 40, 24)]
    run = relay(host)["findings"][0]["stopped"][0]["runs"][0]
    assert run["emptyStretch"] == {"clipBefore": host.clips["A"][0]["ref"], "clipAfter": host.clips["A"][1]["ref"]}


def test_each_run_points_to_its_own_empty_stretch_or_clip():
    host = BeatHost({"A": minus(Q, 16, 17, 18, 20, 21), "B": minus(Q, 17, 18, 19, 20)})
    ref = host.refs["A"]
    one, two, three = host.clips["A"] = [clip(ref, "one", 0, 16), clip(ref, "two", 19, 1), clip(ref, "three", 22, 42)]
    runs = relay(host)["findings"][0]["stopped"][0]["runs"]
    assert [r["emptyStretch"] for r in runs] == [
        {"clipBefore": one["ref"], "clipAfter": two["ref"]},
        {"clipBefore": two["ref"], "clipAfter": three["ref"]},
    ]
    assert all("clips" not in r for r in runs)


def test_a_looped_clip_gives_the_loop_pass_of_the_missed_content():
    host = BeatHost({"A": minus(Q[:16], 13, 14)})
    host.clips["A"][0] |= {"loopEnabled": True, "loop": {"start": 0, "length": 16}}
    first = min(relay(host)["findings"], key=lambda f: f["startBeat"])
    assert first["from"] == "8:2"
    placed = first["stopped"][0]["runs"][0]["clips"][0]
    assert (placed["contentBeat"], placed["loopPass"]) == (13.0, 1)


def test_missed_positions_are_paged():
    host = BeatHost({"A": [b for b in Q if not 16 <= b < 32]})
    run = relay(host, positionLimit=4)["findings"][0]["stopped"][0]["runs"][0]
    assert run["missedAt"] == ["5:1", "5:2", "5:3", "5:4"]
    assert run["missedAtTruncated"] == {"shown": 4, "total": 16, "nextOffset": 4}
    last = relay(host, positionLimit=4, positionOffset=12)["findings"][0]["stopped"][0]["runs"][0]
    assert last["missedAt"] == ["8:1", "8:2", "8:3", "8:4"]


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
    error = refused(BeatHost({"Hats": HATS}), tracks=["Nope"])
    assert "Hats" in str(error)


def test_beat_relay_decodes_each_stem_once_across_runs_and_caches_load_errors(tmp_path, monkeypatch):
    host = BeatHost({"A": minus(Q, 16, 17, 18, 20, 21), "B": minus(Q, 17, 18, 19, 20)})
    a_stem = stem(tmp_path, "a", [8.5, 10.25])
    loads: list[str] = []
    real_load = audio_analysis.load

    def counting_load(path: str):
        loads.append(path)
        return real_load(path)

    monkeypatch.setattr(audio_analysis, "load", counting_load)

    out = relay(host, stems={"A": a_stem})
    runs = out["findings"][0]["stopped"][0]["runs"]
    assert len(runs) == 2
    assert [r["audio"]["onsets"] for r in runs] == [1, 1]
    assert loads == [a_stem]

    missing = str(tmp_path / "missing.wav")
    loads.clear()
    err_out = relay(host, stems={"A": missing})
    err_runs = err_out["findings"][0]["stopped"][0]["runs"]
    assert all("skipped" in r["audio"] for r in err_runs)
    assert loads == [missing]

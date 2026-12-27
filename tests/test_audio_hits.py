"""audio.hits on synthetic hit trains with known onsets, levels, overlaps and tempo changes."""

import math

import numpy as np
import pytest
from audio_support import RATE, run, tone, write
from pydantic import ValidationError

from bitwig_agent.audio import hits
from bitwig_agent.errors import BridgeError
from bitwig_agent.protocol import validate_call

TAU = 0.04  # decay time constant of a test hit: -30 dB after 3.45 * TAU = 138 ms


def burst(db, hz=1000.0, tau=TAU, seconds=1.0):
    """A sine at hz decaying exponentially, peaking at db dBFS on its first cycle."""
    t = np.arange(int(seconds * RATE)) / RATE
    return 10 ** (db / 20) * np.cos(2 * math.pi * hz * t) * np.exp(-t / tau)


def train(length, *placed):
    """Silence of `length` seconds with (seconds, signal) bursts added."""
    x = np.zeros(int(length * RATE))
    for at, sig in placed:
        begin = round(at * RATE)
        end = min(len(x), begin + len(sig))
        x[begin:end] += sig[: end - begin]
    return x


def measure(tmp_path, x, hits, **args):
    return run(write(tmp_path / "h.wav", x), mode="hits", hits=hits, **args)


def test_known_onsets_and_levels_are_recovered_with_the_groove_offset(tmp_path):
    levels = (-6, -12, -18)
    x = train(2.0, *((0.1 + 0.5 * i + 0.008, burst(db, tau=0.03)) for i, db in enumerate(levels)))
    out = measure(tmp_path, x, [{"seconds": 0.1 + 0.5 * i} for i in range(3)])
    assert out["provenance"]["metric"] == "audio.hits"
    assert (out["hitCount"], out["detectedCount"], out["cleanCount"]) == (3, 3, 3)
    for row, db in zip(out["hits"], levels, strict=True):
        assert row["offsetMs"] == pytest.approx(8, abs=1.0)
        assert row["peakDb"] == pytest.approx(db, abs=0.5)
        assert row["endedBy"] == "decay"
        assert row["decayMs"] == pytest.approx(3.45 * 30, abs=15)
        assert row["clean"]
        assert row["residueDb"] < -60


def test_a_note_time_off_the_audio_beyond_the_refine_range_is_not_followed(tmp_path):
    x = train(1.0, (0.3, burst(-6)))
    out = measure(tmp_path, x, [{"seconds": 0.2}], refineMs=10)
    assert not out["hits"][0]["detected"]
    assert measure(tmp_path, x, [{"seconds": 0.25}], refineMs=60)["hits"][0]["offsetMs"] == pytest.approx(50, abs=1.5)


def test_pads_hold_the_median_of_their_clean_hits_with_spectrum_and_band_shares(tmp_path):
    low, high = burst(-6, 80.0), burst(-12, 8000.0, tau=0.01)
    x = train(3.0, (0.1, low), (0.6, high), (1.1, low), (1.6, high), (2.1, burst(-9, 80.0)))
    hits = [{"seconds": s, "key": k} for s, k in ((0.1, 36), (0.6, 42), (1.1, 36), (1.6, 42), (2.1, 36))]
    out = measure(tmp_path, x, hits)
    kick, hat = out["pads"]
    assert (kick["key"], kick["method"], kick["confidence"], kick["clean"]) == (36, "clean", "high", 3)
    assert kick["features"]["peakDb"] == pytest.approx(-6, abs=0.6)  # median of -6, -6, -9
    assert kick["features"]["centroidHz"] < 200
    assert kick["features"]["bandShares"]["0-120"] > 0.9
    assert hat["features"]["centroidHz"] == pytest.approx(8000, rel=0.1)
    assert hat["features"]["bandShares"]["6000-16000"] > 0.9
    centers = out["thirdOctaveCentersHz"]
    assert centers[int(np.argmax(hat["features"]["thirdOctaveDb"]))] == pytest.approx(8000, rel=0.13)
    assert centers[int(np.argmax(kick["features"]["thirdOctaveDb"]))] == pytest.approx(80, rel=0.13)
    assert kick["features"]["flatness"] < 0.01  # a tone


def test_flatness_is_high_for_noise_and_the_attack_time_follows_a_ramp(tmp_path):
    noise = np.random.default_rng(1).standard_normal(RATE // 4) * 0.3 * np.exp(-np.arange(RATE // 4) / RATE / 0.03)
    ramp = np.minimum(np.arange(RATE) / (0.02 * RATE), 1.0) * burst(-6, tau=0.04)
    out = measure(
        tmp_path, train(2.0, (0.2, noise), (1.0, ramp)), [{"seconds": 0.2, "key": 1}, {"seconds": 1.0, "key": 2}]
    )
    snare, tone = out["pads"]
    assert snare["features"]["flatness"] > 0.3
    assert tone["features"]["attackMs"] == pytest.approx(20, abs=8)


def test_a_hit_inside_the_previous_ones_window_is_overlapped_and_cuts_it(tmp_path):
    long = burst(-6, tau=0.1, seconds=2.0)
    x = train(3.0, (0.1, long), (0.2, burst(-6, 3000.0, tau=0.1, seconds=2.0)))
    out = measure(tmp_path, x, [{"seconds": 0.1, "key": 36}, {"seconds": 0.2, "key": 36}])
    first, second = out["hits"]
    assert first["endedBy"] == "next"
    assert first["windowMs"] == pytest.approx(100, abs=3)
    assert not first["clean"]
    assert second["residueDb"] > -20  # the first hit's tail is 4 dB down; the second's peak is level with it
    assert not second["clean"]
    pad = out["pads"][0]
    assert (pad["method"], pad["confidence"], pad["clean"]) == ("difference", "low", 0)
    assert pad["levelsWithheld"]
    assert "peakDb" not in pad["features"]
    assert "rmsDb" not in pad["features"]
    assert pad["features"]["thirdOctaveDb"]


def test_difference_spectrum_isolates_the_new_hit_from_the_ringing_one(tmp_path):
    ring = burst(-6, 200.0, tau=0.5, seconds=2.0)
    x = train(3.0, (0.1, ring), (0.3, burst(-3, 6000.0, tau=0.1, seconds=1.0)))
    out = measure(tmp_path, x, [{"seconds": 0.3, "key": 7}])
    pad = out["pads"][0]
    assert pad["method"] == "difference"
    assert pad["features"]["centroidHz"] > 3000  # without the subtraction the 200 Hz ring would dominate


@pytest.mark.parametrize(("gap", "clean"), [(0.3, True), (0.2, False)])
def test_the_clean_margin_decides_on_the_residue_before_the_hit(tmp_path, gap, clean):
    slow = burst(-6, tau=0.1, seconds=2.0)  # 100 ms time constant: -26 dB after 0.3 s, -17 dB after 0.2 s
    out = measure(tmp_path, train(3.0, (0.1, slow), (0.1 + gap, slow)), [{"seconds": 0.1}, {"seconds": 0.1 + gap}])
    second = out["hits"][1]
    assert second["residueDb"] == pytest.approx(-8.69 * gap / 0.1, abs=2)  # 20 log10(e^(-gap/tau))
    assert second["clean"] is clean
    assert out["params"]["cleanMarginDb"] == 20.0


def test_clean_margin_is_a_parameter(tmp_path):
    slow = burst(-6, tau=0.1, seconds=2.0)
    x = train(3.0, (0.1, slow), (0.3, slow))
    hits = [{"seconds": 0.1}, {"seconds": 0.3}]
    assert not measure(tmp_path, x, hits)["hits"][1]["clean"]
    assert measure(tmp_path, x, hits, cleanMarginDb=10)["hits"][1]["clean"]


def test_a_chance_note_that_did_not_play_is_not_detected_and_does_not_cut_the_window(tmp_path):
    x = train(2.0, (0.1, burst(-6)))
    out = measure(tmp_path, x, [{"seconds": 0.1, "key": 1}, {"seconds": 0.15, "key": 1}])
    played, silent = out["hits"]
    assert played["endedBy"] == "decay"
    assert played["clean"]
    assert silent["detected"] is False
    assert silent["clean"] is False
    assert "peakDb" not in silent
    assert out["detectedCount"] == 1


def test_a_hit_over_a_steady_tone_that_does_not_rise_is_not_present(tmp_path):
    t = np.arange(2 * RATE) / RATE
    x = 0.3 * np.sin(2 * math.pi * 500 * t)
    assert not measure(tmp_path, x, [{"seconds": 1.0}])["hits"][0]["detected"]


def test_a_cap_ends_the_window_and_the_file_end_ends_the_last_one(tmp_path):
    steady = burst(-6, tau=100.0, seconds=2.0)
    out = measure(tmp_path, train(2.0, (0.1, steady)), [{"seconds": 0.1}], maxWindowMs=200)
    assert out["hits"][0]["endedBy"] == "max"
    assert out["hits"][0]["windowMs"] == pytest.approx(200, abs=2)
    assert out["hits"][0]["clean"]
    tail = measure(tmp_path, train(2.0, (1.9, steady)), [{"seconds": 1.9}])
    assert tail["hits"][0]["endedBy"] == "file"


def test_a_window_too_short_for_a_spectrum_is_present_but_not_measured(tmp_path):
    x = train(1.0, (0.1, burst(-20)), (0.103, burst(-6)))
    row = measure(tmp_path, x, [{"seconds": 0.1}, {"seconds": 0.103}], refineMs=1)["hits"][0]
    assert row["detected"]
    assert "peakDb" not in row
    assert not row["clean"]


def test_hits_in_beats_follow_a_tempo_change(tmp_path):
    # 120 bpm to beat 4 (2 s), then 60 bpm: beat 5 at 3 s, beat 6 at 4 s; offsetBeats 0
    seconds = (0.0, 1.0, 2.0, 3.0, 4.0)
    x = train(6.0, *((s, burst(-6, tau=0.02)) for s in seconds))
    out = measure(tmp_path, x, [{"beat": b} for b in (0, 2, 4, 5, 6)], tempoChanges=[[0, 120], [4, 60]])
    assert [r["t"] for r in out["hits"]] == pytest.approx(list(seconds))
    assert all(r["offsetMs"] == pytest.approx(0, abs=1.0) for r in out["hits"])
    assert out["cleanCount"] == 5


def test_hits_in_beats_use_bpm_and_the_offset_and_order_does_not_matter(tmp_path):
    x = train(3.0, (0.5, burst(-6, tau=0.02)), (1.0, burst(-6, tau=0.02)))
    out = measure(tmp_path, x, [{"beat": 1.0, "velocity": 90}, {"beat": 0.0}], bpm=120, offsetBeats=-1)
    assert [r["t"] for r in out["hits"]] == [1.0, 0.5]  # rows keep the order given
    assert out["hits"][0]["velocity"] == 90
    assert out["cleanCount"] == 2


def test_sections_measure_the_hits_that_start_in_them_and_see_across_the_boundary(tmp_path):
    x = train(4.0, (0.5, burst(-6)), (1.0, burst(-6)), (2.5, burst(-12)))
    out = measure(
        tmp_path,
        x,
        [{"seconds": 0.5}, {"seconds": 1.0}, {"seconds": 2.5}],
        sections=[{"name": "a", "startSeconds": 0, "endSeconds": 2}, {"name": "b", "startSeconds": 2, "endSeconds": 4}],
    )
    a, b = out["sections"]
    assert (a["hitCount"], b["hitCount"]) == (2, 1)
    assert b["hits"][0]["peakDb"] == pytest.approx(-12, abs=0.5)
    assert out["thirdOctaveCentersHz"]
    assert "thirdOctaveCentersHz" not in a  # stated once


def test_silence_and_unkeyed_hits_report_one_pad_without_a_method(tmp_path):
    out = measure(tmp_path, np.zeros(RATE), [{"seconds": 0.2}])
    assert out["detectedCount"] == 0
    assert out["pads"] == [{"key": None, "hits": 1, "detected": 0, "clean": 0, "method": None}]


def test_hit_rows_are_capped_and_paged_while_pads_and_counts_cover_every_hit(tmp_path):
    hits = [{"seconds": 0.1 + 0.25 * i, "key": 36 + i % 2} for i in range(6)]
    x = train(2.0, *((h["seconds"], burst(-6, tau=0.02)) for h in hits))
    full = measure(tmp_path, x, hits)
    assert (len(full["hits"]), full["hitOffset"]) == (6, 0)
    assert not {"truncated", "nextHitOffset"} & full.keys()
    first = measure(tmp_path, x, hits, maxHits=4)
    assert (len(first["hits"]), first["hitCount"], first["truncated"], first["nextHitOffset"]) == (4, 6, 2, 4)
    second = measure(tmp_path, x, hits, maxHits=4, hitOffset=first["nextHitOffset"])
    assert first["hits"] + second["hits"] == full["hits"]
    assert not {"truncated", "nextHitOffset"} & second.keys()
    pads_only = measure(tmp_path, x, hits, maxHits=0)
    assert (pads_only["hits"], pads_only["truncated"]) == ([], 6)
    assert pads_only["pads"] == full["pads"]
    assert first["detectedCount"] == full["detectedCount"]


def test_bands_set_the_share_edges(tmp_path):
    out = measure(tmp_path, train(1.0, (0.1, burst(-6, 1000.0))), [{"seconds": 0.1}], bands=[[0, 500], [500, 2000]])
    assert out["pads"][0]["features"]["bandShares"]["500-2000"] > 0.9


@pytest.mark.parametrize(
    ("args", "text"),
    [
        ({"mode": "hits"}, "needs hits"),
        ({"mode": "level", "hits": [{"seconds": 1}]}, "mode=hits only"),
        ({"mode": "level", "maxHits": 5}, "mode=hits only"),
        ({"mode": "level", "hitOffset": 5}, "mode=hits only"),
        ({"mode": "hits", "hits": [{"beat": 1}]}, "bpm or tempoChanges"),
        ({"mode": "hits", "hits": [{"seconds": 1, "beat": 1}], "bpm": 120}, "beat or seconds"),
        ({"mode": "hits", "hits": [{"seconds": 1}], "bpm": 120, "tempoChanges": [[0, 120]]}, "not both"),
        ({"mode": "hits", "hits": [{"seconds": 1}], "tempoChanges": [[4, 120], [0, 90]]}, "increasing beat order"),
        ({"mode": "hits", "hits": [{"seconds": 1}], "tempoChanges": [[0, 5]]}, "bpm 20..666"),
    ],
)
def test_hits_arguments_are_validated(args, text):
    with pytest.raises(ValidationError, match=text):
        validate_call("audio.analyze", {"path": "/tmp/x.wav", **args})


@pytest.mark.parametrize("order", [(36, 38), (38, 36)])
def test_simultaneous_notes_are_contaminated_in_either_key_order(tmp_path, order):
    both = burst(-6, 80.0) + burst(-9, 5000.0, tau=0.02)
    x = train(2.0, (0.1, burst(-6, tau=0.3, seconds=1.0)), (0.5, both), (1.2, burst(-6)))
    hits = [{"seconds": 0.1, "key": 1}, *({"seconds": 0.5, "key": k} for k in order), {"seconds": 1.2, "key": 2}]
    out = measure(tmp_path, x, hits)
    first, *pair, last = out["hits"]
    assert first["endedBy"] == "next"
    assert first["windowMs"] == pytest.approx(400, abs=3)  # to the group's onset, not to a zero-length neighbour
    assert [r["coincident"] for r in pair] == [2, 2]
    assert not any(r["clean"] or "peakDb" in r for r in pair)
    assert last["clean"]
    pads = {p["key"]: p for p in out["pads"]}
    for key in order:
        assert pads[key]["method"] is None
        assert pads[key]["coincident"] == 1
    assert pads[2]["method"] == "clean"


def test_hits_outside_the_file_are_reported_not_measured(tmp_path):
    x = train(1.0, (0.5, burst(-6)))
    last = len(x) / RATE
    out = measure(
        tmp_path, x, [{"seconds": 0.5}, {"seconds": last - 1 / RATE}, {"seconds": last}, {"seconds": last + 3}]
    )
    assert [r.get("reason") for r in out["hits"]] == [None, None, "after the file end", "after the file end"]
    assert out["hits"][0]["clean"]
    assert not out["hits"][1]["clean"]  # at the very end: no window to measure
    assert out["hitCount"] == 4
    assert out["detectedCount"] == 1


def test_a_note_before_the_file_start_through_the_beat_offset_is_reported(tmp_path):
    x = train(2.0, (0.5, burst(-6)))
    out = measure(tmp_path, x, [{"beat": -1.5}, {"beat": 0.0}], bpm=120, offsetBeats=-1)
    early, played = out["hits"]
    assert (early["t"], early["reason"]) == (
        -0.25,
        "before the file start",
    )  # beat -1.5 is 0.25 s before beat -1 at 0 s
    assert played["t"] == 0.5
    assert played["detected"]


def test_hits_outside_the_file_belong_to_the_edge_sections(tmp_path):
    x = train(2.0, (0.5, burst(-6)))
    out = measure(
        tmp_path,
        x,
        [{"seconds": 0.5}, {"seconds": 5.0}],
        sections=[{"name": "a", "startSeconds": 0, "endSeconds": 1}, {"name": "b", "startSeconds": 1, "endSeconds": 2}],
    )
    a, b = out["sections"]
    assert (a["hitCount"], b["hitCount"]) == (1, 1)
    assert b["hits"][0]["reason"] == "after the file end"


def test_refine_zero_keeps_the_note_time_and_refinement_stays_in_range(tmp_path):
    x = train(1.0, (0.3, burst(-6, tau=0.02)))
    fixed = measure(tmp_path, x, [{"seconds": 0.2995}], refineMs=0)["hits"][0]
    assert fixed["offsetMs"] == 0
    near = measure(tmp_path, x, [{"seconds": 0.28}], refineMs=5)["hits"][0]
    assert abs(near["offsetMs"]) <= 5


def dips(seconds_at, length, tau=0.03):
    """A 997 Hz tone ducked by 80 % at every time of seconds_at, recovering with time constant tau."""
    t = np.arange(int(length * RATE)) / RATE
    gain = np.ones_like(t)
    for s in seconds_at:
        after = t >= s
        gain[after] = np.minimum(gain[after], 1 - 0.8 * np.exp(-(t[after] - s) / tau))
    return 0.5 * np.sin(2 * math.pi * 997 * t) * gain


def test_pump_windows_follow_a_tempo_change_inside_the_file(tmp_path):
    # 120 bpm (0.5 s beats) to beat 8 (4 s), then 240 bpm (0.25 s beats)
    beats = [0.5 * i for i in range(8)] + [4.0 + 0.25 * i for i in range(16)]
    path = write(tmp_path / "p.wav", dips(beats, 8.0))
    changes = {"tempoChanges": [[0, 120], [8, 240]], "mode": "pump", "bands": [[500, 2000]]}
    before = run(path, **changes, startBeat=0, endBeat=7)
    after = run(path, **changes, startBeat=9, endBeat=22)
    assert before["windowMs"] == 500.0
    assert after["windowMs"] == 250.0
    assert after["bands"][0]["beats"] > 5
    assert after["bands"][0]["medianDipDb"] < -6


def test_pump_refuses_a_span_that_crosses_a_tempo_change(tmp_path):
    path = write(tmp_path / "p.wav", dips([0.5 * i for i in range(12)], 6.0))
    with pytest.raises(BridgeError, match="crosses a tempo change"):
        run(path, mode="pump", tempoChanges=[[0, 120], [4, 240]], bands=[[500, 2000]])


def test_loudness_bars_and_downbeat_punch_follow_a_tempo_change(tmp_path):
    # bar 1 = beats 0-4 at 120 bpm = 2 s; bar 2 = beats 4-8 at 240 bpm = 1 s
    x = np.concatenate([tone(2.0, -6), tone(1.0, -12), tone(2.0, -12)])
    path = write(tmp_path / "t.wav", x, x)
    out = run(path, mode="loudness", bars=True, tempoChanges=[[0, 120], [4, 240]])
    one, two, *_ = out["bars"]
    assert (one["endBeat"], two["startBeat"], two["endBeat"]) == (4, 4, 8)
    assert one["integratedLufs"] - two["integratedLufs"] == pytest.approx(6, abs=0.5)
    dynamics = run(path, mode="dynamics", beatsPerBar=4, tempoChanges=[[0, 120], [4, 240]])
    assert dynamics["downbeats"] >= 1


def test_modes_that_cannot_follow_tempo_changes_refuse_them():
    base = {"path": "/tmp/x.wav", "tempoChanges": [[0, 120], [4, 60]]}
    with pytest.raises(ValidationError, match="mono_pitch fits its 16th grid at one tempo"):
        validate_call("audio.analyze", {**base, "mode": "mono_pitch"})
    with pytest.raises(ValidationError, match="cannot follow tempoChanges"):
        validate_call("audio.analyze", {**base, "mode": "level", "windowBeats": 1})
    for mode in ("level", "bands", "stereo", "probe", "onsets"):
        validate_call("audio.analyze", {**base, "mode": mode})


def test_pump_fields_that_depend_on_tempo_stay_in_each_section_when_the_tempos_differ(tmp_path):
    beats = [0.5 * i for i in range(8)] + [4.0 + 0.25 * i for i in range(16)]
    path = write(tmp_path / "p.wav", dips(beats, 8.0))
    args = {"tempoChanges": [[0, 120], [8, 240]], "mode": "pump", "bands": [[500, 2000]]}
    differ = run(
        path,
        **args,
        sections=[{"name": "slow", "startBeat": 0, "endBeat": 7}, {"name": "fast", "startBeat": 9, "endBeat": 22}],
    )
    slow, fast = differ["sections"]
    assert (slow["windowMs"], fast["windowMs"]) == (500.0, 250.0)
    assert len(slow["envelopeTimesMs"]) == 2 * len(fast["envelopeTimesMs"])
    assert "windowMs" not in differ
    assert "envelopeTimesMs" not in differ
    assert differ["stepBeats"] == 1.0  # the same in both: stated once
    same = run(
        path,
        **args,
        sections=[{"name": "a", "startBeat": 9, "endBeat": 14}, {"name": "b", "startBeat": 15, "endBeat": 22}],
    )
    assert same["windowMs"] == 250.0
    assert all("windowMs" not in s for s in same["sections"])


def test_median_row_handles_mixed_silent_empty_and_normal_spectral_rows():
    rows = [
        {},
        {"peakDb": -6.0, "thirdOctaveDb": [], "bandShares": {"low": 0.2, "high": 0.8}},
        {"peakDb": -10.0, "thirdOctaveDb": [-12.0, -6.0], "bandShares": {"low": 0.4, "high": 0.6}},
        {"peakDb": -8.0, "thirdOctaveDb": [-10.0], "bandShares": {"low": 0.6, "high": 0.4}},
        {"peakDb": -12.0, "thirdOctaveDb": [-8.0, -4.0], "bandShares": {"low": 0.8, "high": 0.2}},
    ]
    median = hits._median_row(rows)
    assert median["peakDb"] == -9.0
    assert median["thirdOctaveDb"] == [-10.0, -5.0]
    assert median["bandShares"] == {"low": 0.5, "high": 0.5}
    assert hits._median_row([{}]) == {}


def test_t0_and_early_unclean_hits_keep_difference_spectral_resolution(tmp_path):
    t = np.arange(RATE) / RATE
    kick_100hz = 0.2 * np.sin(2 * math.pi * 100.0 * t) * np.exp(-t / 0.2)
    hat = burst(-1, 8000.0, tau=0.02, seconds=0.5)

    # hit.onset == 0 (refineMs=0) cut by next hit: must not collapse Welch nperseg to 1 and drop the pad.
    x0 = train(1.0, (0.0, kick_100hz), (0.06, hat))
    out0 = measure(tmp_path, x0, [{"seconds": 0.0, "key": 36}, {"seconds": 0.06, "key": 42}], refineMs=0)
    assert out0["hits"][0]["endedBy"] == "next"
    assert not out0["hits"][0]["clean"]
    pad0 = {p["key"]: p for p in out0["pads"]}[36]
    assert pad0["method"] == "difference"
    assert pad0["features"]["centroidHz"] == pytest.approx(100.0, abs=60.0)

    # 1 <= hit.onset < DIFFERENCE_SEGMENT (100 Hz sine kick at t=0 with default refineMs=20): keeps full resolution.
    out_early = measure(tmp_path, x0, [{"seconds": 0.0, "key": 36}, {"seconds": 0.06, "key": 42}])
    assert out_early["hits"][0]["endedBy"] == "next"
    assert not out_early["hits"][0]["clean"]
    assert out_early["hits"][0]["offsetMs"] > 0
    pad_early = {p["key"]: p for p in out_early["pads"]}[36]
    assert pad_early["method"] == "difference"
    assert pad_early["features"]["centroidHz"] == pytest.approx(100.0, abs=60.0)


def test_sharp_transient_off_hop_grid_never_reports_negative_attack_ms(tmp_path):
    x = np.zeros(RATE)
    onset = 4820  # 4820 % 48 == 20 (midway inside a 1 ms hop at 48 kHz)
    n = RATE - onset
    t = np.arange(n) / RATE
    x[onset:] = 0.8 * np.cos(2 * math.pi * 1000.0 * t) * np.exp(-t / 0.015)
    for refine_ms in (0, 20):
        out = measure(tmp_path, x, [{"seconds": onset / RATE, "key": 36}], refineMs=refine_ms)
        row = out["hits"][0]
        assert row["detected"]
        assert row["attackMs"] >= 0.0
        assert row["decayMs"] is not None
        assert row["decayMs"] <= row["windowMs"]

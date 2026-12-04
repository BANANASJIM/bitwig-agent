"""audio.spectrum on synthetic signals with a known answer, and (when present) the v5 master against its measured reference."""

import json
from pathlib import Path

import numpy as np
import pytest
from audio_support import BPM, RATE, run, tone, write
from pydantic import ValidationError
from scipy.signal import butter, sosfilt

from bitwig_agent.audio import spectrum
from bitwig_agent.errors import BridgeError
from bitwig_agent.protocol import validate_call

rng = np.random.default_rng(7)


def white(seconds, db=-20.0, rate=RATE):
    x = rng.standard_normal(int(seconds * rate))
    return x / np.std(x) * 10 ** (db / 20)


def pink(seconds, db=-20.0):
    spec = np.fft.rfft(rng.standard_normal(int(seconds * RATE)))
    f = np.fft.rfftfreq(int(seconds * RATE), 1 / RATE)
    spec[1:] /= np.sqrt(f[1:])
    spec[0] = 0
    x = np.fft.irfft(spec)
    return x / np.std(x) * 10 ** (db / 20)


BURST_DB, BED_DB = -10.0, -45.0


def hf_bursts(seconds, times, rate=RATE, band=(4000, 12000)):
    """A quiet noise bed in the band with 20 ms louder bursts starting at the given times."""
    sos = butter(4, band, "bp", fs=rate, output="sos")
    x = sosfilt(sos, white(seconds, BED_DB + 4, rate))
    for t in times:
        i = int(t * rate)
        x[i : i + int(0.02 * rate)] += sosfilt(sos, white(0.02, BURST_DB + 4, rate))
    return x


def test_white_noise_rises_3_db_per_octave_and_pink_noise_is_flat(tmp_path):
    w = run(write(tmp_path / "w.wav", white(20), white(20)), mode="spectrum")
    assert w["tiltDbPerOctave"] == pytest.approx(3.01, abs=0.15)
    p = pink(20)
    assert run(write(tmp_path / "p.wav", p, p), mode="spectrum")["tiltDbPerOctave"] == pytest.approx(0, abs=0.2)


def test_a_sine_sits_in_its_third_octave_band_and_the_levels_sum_to_the_total(tmp_path):
    x = tone(4, -6, hz=1000)
    out = run(write(tmp_path / "s.wav", x, x), mode="spectrum")
    centers, levels = out["ltasCentersHz"], out["ltasDb"]
    assert centers[levels.index(max(levels))] == 1000.0
    assert max(levels) == pytest.approx(0, abs=0.1)  # all the power is in that band
    assert sorted(levels)[-2] < -35
    assert 10 * np.log10(sum(10 ** (v / 10) for v in levels)) == pytest.approx(0, abs=0.01)
    assert out["units"]["ltasDb"] == "dB re total power"
    assert out["provenance"]["metric"] == "audio.spectrum"


def test_steady_high_band_noise_has_no_spikes_and_a_narrow_spread(tmp_path):
    x = hf_bursts(10, [])
    out = run(write(tmp_path / "n.wav", x, x), mode="spectrum")
    assert out["hfSpikes"] == 0
    assert out["spikes"] == []
    assert out["hfP99MinusP50Db"] < 3
    assert out["hfBandHz"] == [4000.0, 12000.0]


def test_bursts_over_a_quiet_bed_are_counted_and_placed_on_their_bar(tmp_path):
    times = [1.0, 2.5, 4.0, 7.5]  # 120 bpm, 4 beats per bar = 2 s: bars 1, 2, 3, 4
    x = hf_bursts(10, times)
    out = run(write(tmp_path / "b.wav", x, x), mode="spectrum", bpm=BPM)
    assert out["hfSpikes"] == 4
    assert out["hfSpikesPerMinute"] == pytest.approx(24, abs=0.1)
    assert [s["bar"] for s in out["spikes"]] == [1, 2, 3, 4]
    assert [s["t"] for s in out["spikes"]] == pytest.approx([t + 0.01 for t in times], abs=0.03)
    assert all(s["excessDb"] > 25 for s in out["spikes"])
    assert out["hfP99MinusP50Db"] < 5  # four 20 ms bursts are under 1 % of the frames, so p99 stays on the bed
    assert out["spikes"][1]["beat"] == pytest.approx(5.0, abs=0.1)


def test_times_and_rate_follow_the_actual_hop_at_11025_hz(tmp_path):
    times = [10.0, 150.0, 290.0]  # a 10 ms hop is 110.25 samples there: an assumed hop would drift 0.7 s by the last
    x = hf_bursts(300, times, 11025, (4000, 5400))
    out = run(write(tmp_path / "r.wav", x, x, rate=11025), mode="spectrum")
    assert out["hfSpikes"] == 3
    assert [s["t"] for s in out["spikes"]] == pytest.approx([t + 0.01 for t in times], abs=0.03)
    assert out["hfSpikesPerMinute"] == pytest.approx(3 / 5, rel=0.01)


@pytest.mark.parametrize("bad", [np.nan, np.inf, -np.inf])
def test_non_finite_samples_are_refused_not_measured(tmp_path, bad):
    x = white(1)
    x[100] = bad
    with pytest.raises(BridgeError, match="NaN or infinite"):
        run(write(tmp_path / "n.wav", x, x), mode="spectrum")


def test_frequent_bursts_widen_p99_over_p50(tmp_path):
    x = hf_bursts(10, [0.3 * k for k in range(1, 33)])  # 32 bursts of 2 frames: 6 % of the frames
    out = run(write(tmp_path / "f.wav", x, x), mode="spectrum")
    assert out["hfP99MinusP50Db"] > 25


def test_max_spikes_lists_the_strongest_but_counts_all(tmp_path):
    x = hf_bursts(10, [1, 3, 5, 7])
    x[int(5 * RATE) : int(5.02 * RATE)] *= 3
    out = run(write(tmp_path / "m.wav", x, x), mode="spectrum", maxSpikes=1, spikeDb=12)
    assert out["hfSpikes"] == 4
    assert [round(s["t"]) for s in out["spikes"]] == [5]
    assert "bar" not in out["spikes"][0]


def test_hf_band_and_spike_threshold_are_parameters(tmp_path):
    x = hf_bursts(6, [2.0])
    path = write(tmp_path / "p.wav", x, x)
    low = run(path, mode="spectrum", hfBand=[100, 400])
    assert low["hfBandHz"] == [100, 400]
    assert low["hfP50Db"] < run(path, mode="spectrum")["hfP50Db"] - 20  # far less of the noise bed lies down there
    assert run(path, mode="spectrum", spikeDb=40)["hfSpikes"] == 0


def test_sections_each_get_their_own_figures_and_the_centres_are_stated_once(tmp_path):
    x = np.concatenate([hf_bursts(2, []), hf_bursts(2, [0.5, 1.0, 1.5])])
    out = run(
        write(tmp_path / "s.wav", x, x),
        mode="spectrum",
        bpm=BPM,
        sections=[{"name": "quiet", "startBeat": 0, "endBeat": 4}, {"name": "busy", "startBeat": 4, "endBeat": 8}],
    )
    quiet, busy = out["sections"]
    assert (quiet["hfSpikes"], busy["hfSpikes"]) == (0, 3)
    assert busy["spikes"][0]["bar"] == 2
    assert len(out["ltasCentersHz"]) == len(quiet["ltasDb"])
    assert "ltasCentersHz" not in quiet


def test_silence_has_no_spectrum_and_no_tilt(tmp_path):
    out = run(write(tmp_path / "z.wav", np.zeros(RATE), np.zeros(RATE)), mode="spectrum")
    assert out["ltasDb"] is None
    assert out["tiltDbPerOctave"] is None


def test_a_silent_high_band_reports_null_and_a_note_never_a_floor_level(tmp_path):
    out = run(write(tmp_path / "z.wav", np.zeros(RATE), np.zeros(RATE)), mode="spectrum")
    for field in ("hfP50Db", "hfP99Db", "hfP99MinusP50Db", "hfSpikes", "hfSpikesPerMinute"):
        assert out[field] is None
    assert (out["spikes"], out["hfBandHz"]) == ([], [4000.0, 12000.0])
    assert "no signal in the high band" in out["silenceNote"]


def test_a_single_band_has_no_tilt():
    assert spectrum.tilt([-3.0, -4.0], [1000.0, 1250.0]) is None


def test_a_short_span_is_refused_and_a_short_envelope_says_why(tmp_path):
    path = write(tmp_path / "t.wav", np.zeros(500))
    with pytest.raises(BridgeError, match="too few"):
        run(path, mode="spectrum")
    x = white(0.05)
    out = run(write(tmp_path / "u.wav", x, x), mode="spectrum")
    assert "hfNote" in out
    assert out["ltasDb"]


def test_a_high_band_above_nyquist_is_reported_not_measured(tmp_path):
    x = white(1, rate=8000)
    out = run(write(tmp_path / "l.wav", x, x, rate=8000), mode="spectrum")
    assert "Nyquist" in out["hfNote"]
    assert out["ltasDb"]
    assert max(out["ltasCentersHz"]) < 4000


def test_arguments_are_validated():
    base = {"path": "/tmp/a.wav", "mode": "spectrum"}
    assert validate_call("audio.analyze", {**base, "hfBand": [5000, 9000], "spikeDb": 6, "maxSpikes": 0, "bpm": 120})
    for bad in ({"hfBand": [9000, 5000]}, {"spikeDb": 0.5}, {"maxSpikes": 201}):
        with pytest.raises(ValidationError):
            validate_call("audio.analyze", {**base, **bad})
    with pytest.raises(ValidationError, match="spectrum only"):
        validate_call("audio.analyze", {"path": "/tmp/a.wav", "mode": "level", "spikeDb": 6})


V5 = Path.home() / "Dev/bitwig-hosts/showcase/kawaii-bass-v5"
REF = V5 / "analysis/highs"
V5_SECTIONS = [  # (name, start beat, end beat), beat 4 at the file start, as when the reference was measured
    ("IA", 4, 20),
    ("IB", 20, 36),
    ("VA", 36, 68),
    ("VB", 68, 100),
    ("BU", 100, 132),
    ("D1A", 132, 164),
    ("D1B", 164, 196),
    ("BRA", 196, 228),
    ("BRB", 228, 260),
    ("BU2", 260, 292),
    ("D2A", 292, 324),
    ("D2B", 324, 356),
    ("D2C", 356, 388),
    ("OUT", 388, 420),
]


# The reference (hi.py, hi2.py in the v5 analysis folder) used a causal 4-12 kHz filter and 2048-point STFT frames, so
# its p50 reads up to about 1 dB higher (the causal filter's skirts let bass through) and its spike count is lower
# (longer frames smooth the envelope); the LTAS is computed the same way and matches exactly.
@pytest.mark.skipif(not (V5 / "kawaii-bass-v5.wav").exists(), reason="kawaii-bass-v5 master not on this machine")
def test_v5_master_matches_its_measured_highs():
    ref = json.loads((REF / "highs.json").read_text(encoding="utf-8"))["v5"]
    timed = json.loads((REF / "highs_time.json").read_text(encoding="utf-8"))["v5"]
    args = {"bpm": 155, "offsetBeats": 4, "maxSpikes": 3}
    whole = run(V5 / "kawaii-bass-v5.wav", mode="spectrum", **args)
    assert np.allclose(whole["ltasDb"], ref["whole_ltas"], atol=0.01)
    assert whole["hfP99MinusP50Db"] == pytest.approx(ref["whole"]["hf_p99_minus_p50"], abs=1.0)  # 18.1
    assert whole["hfSpikes"] == pytest.approx(timed["n_spikes_gt8dB"], rel=0.2)  # 354
    out = run(
        V5 / "kawaii-bass-v5.wav",
        mode="spectrum",
        sections=[{"name": n, "startBeat": a, "endBeat": b} for n, a, b in V5_SECTIONS],
        **args,
    )
    for row in out["sections"]:
        assert row["hfP99MinusP50Db"] == pytest.approx(ref["secs"][row["name"]]["hf_p99_minus_p50"], abs=3.5)
        assert np.allclose(row["ltasDb"], ref["secs"][row["name"]]["ltas"], atol=0.01)
    spread = {r["name"]: r["hfP99MinusP50Db"] for r in out["sections"]}
    assert max(spread, key=lambda n: spread[n]) == "BU2"  # the widest section in the reference too

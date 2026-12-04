"""audio.dynamics and configurable band edges on synthetic signals with a known answer, and (when present) a real mix."""

import math

import numpy as np
import pytest
from pydantic import ValidationError
from test_audio_sections import BPM, RATE, V3, run, tone, write

from bitwig_agent.audio import loudness
from bitwig_agent.protocol import validate_call


def db_power(*parts):
    """10 log10 of the sum of (power, seconds) weights over the total time."""
    return 10 * math.log10(sum(p * s for p, s in parts) / sum(s for _, s in parts))


def test_a_sine_has_a_3_db_crest_factor_and_equal_peak_and_loudness(tmp_path):
    x = tone(10, -6)
    out = run(write(tmp_path / "s.wav", x, x), mode="dynamics")
    assert out["crestFactorDb"] == pytest.approx(3.01, abs=0.02)
    assert out["plrLu"] == pytest.approx(0, abs=0.1)  # a steady tone: peak -6 dBTP, loudness -6 LUFS
    assert out["psrLu"] == pytest.approx(0, abs=0.1)
    assert out["peakDbfs"] == pytest.approx(-6.0, abs=0.02)
    assert out["analyzedChannel"] == "all"
    assert out["provenance"]["metric"] == "audio.dynamics"
    assert out["units"]["plrLu"] == "LU"
    assert "downbeats" not in out  # no bpm, no downbeats


def test_a_square_wave_has_no_crest_and_every_sample_at_the_peak(tmp_path):
    x = np.where(np.sin(2 * math.pi * 100 * np.arange(4 * RATE) / RATE) >= 0, 0.5, -0.5)
    out = run(write(tmp_path / "q.wav", x, x), mode="dynamics")
    assert out["crestFactorDb"] == pytest.approx(0, abs=0.01)
    assert out["nearPeakRatio"] == 1.0


def test_near_peak_ratio_counts_the_samples_within_the_window_of_the_peak(tmp_path):
    x = tone(4, -6)
    path = write(tmp_path / "n.wav", x, x)
    one = run(path, mode="dynamics")
    assert (one["nearPeakDb"], one["nearPeakRatio"]) == (
        1.0,
        pytest.approx(1 - 2 / math.pi * math.asin(10 ** (-1 / 20)), abs=0.01),
    )
    wide = run(path, mode="dynamics", nearPeakDb=6)
    assert wide["nearPeakRatio"] == pytest.approx(
        1 - 2 / math.pi * math.asin(0.5), abs=0.01
    )  # |sin| >= 0.5 for two thirds


def test_plr_and_psr_follow_the_loudness_of_a_loud_second_in_a_quiet_passage(tmp_path):
    loud, quiet = 10**-0.6, 10**-2.0  # the powers of tones at -6 and -20 dB
    x = np.concatenate([tone(4, -20), tone(1, -6), tone(5, -20)])
    out = run(write(tmp_path / "p.wav", x, x), mode="dynamics")
    peak = -6.02
    assert out["truePeakDbtp"] == pytest.approx(peak, abs=0.05)
    assert out["integratedLufs"] == pytest.approx(db_power((loud, 1), (quiet, 9)), abs=0.15)
    assert out["shortTermMaxLufs"] == pytest.approx(db_power((loud, 1), (quiet, 2)), abs=0.05)
    assert out["plrLu"] == pytest.approx(peak - db_power((loud, 1), (quiet, 9)), abs=0.2)
    assert out["psrLu"] == pytest.approx(peak - db_power((loud, 1), (quiet, 2)), abs=0.1)
    assert out["psrLu"] < out["plrLu"]  # the loudest 3 s is louder than the average


def test_a_named_channel_is_measured_as_mono(tmp_path):
    x = tone(4, -6)
    path = write(tmp_path / "c.wav", x, 0 * x)
    both = run(path, mode="dynamics")
    left = run(path, mode="dynamics", channel="left")
    assert left["analyzedChannel"] == "left"
    assert left["crestFactorDb"] == pytest.approx(3.01, abs=0.02)
    assert both["crestFactorDb"] == pytest.approx(3.01 + 3.01, abs=0.05)  # half the samples are silent: RMS 3 dB lower


def test_silence_and_short_spans_leave_what_cannot_be_measured_empty(tmp_path):
    silent = run(write(tmp_path / "z.wav", np.zeros(RATE), np.zeros(RATE)), mode="dynamics")
    assert all(silent[k] is None for k in ("crestFactorDb", "plrLu", "psrLu", "nearPeakRatio", "peakDbfs"))
    x = tone(2, -6)
    short = run(write(tmp_path / "t.wav", x, x), mode="dynamics")
    assert (short["shortTermMaxLufs"], short["psrLu"]) == (None, None)  # under 3 s
    assert short["plrLu"] is not None
    assert "shortTermMaxLufs and psrLu need at least 3 s" in short["loudnessNote"]


def test_a_span_outside_the_loudness_limits_still_reports_crest_peak_and_near_peak(tmp_path, monkeypatch):
    x = tone(4, -6)
    path = write(tmp_path / "l.wav", x, x)
    tiny = run(path, mode="dynamics", startSeconds=1, endSeconds=1.2)
    assert tiny["crestFactorDb"] == pytest.approx(3.01, abs=0.05)
    assert tiny["nearPeakRatio"] > 0
    assert all(tiny[k] is None for k in ("integratedLufs", "truePeakDbtp", "plrLu", "psrLu"))
    assert "at least 0.4 s" in tiny["loudnessNote"]
    monkeypatch.setattr(loudness, "MAX_SECONDS", 2)
    long = run(path, mode="dynamics")
    assert long["crestFactorDb"] == pytest.approx(3.01 + 0.0, abs=0.05)
    assert long["plrLu"] is None
    assert "limited to 2 s per span" in long["loudnessNote"]


def burst_track(every_beats, lead=0.0):
    """A steady -30 dB tone with a 20 ms burst 20 dB louder at every beat that is a multiple of every_beats."""
    x, seconds = tone(16, -30, 400), 16
    beat = 60 / BPM
    for k in range(0, int(seconds / beat), every_beats):
        start = int((lead + k * beat) * RATE)
        x[start : start + int(0.02 * RATE)] *= 10
    return x


def test_downbeat_punch_is_the_burst_peak_over_the_rms_before_it(tmp_path):
    x = burst_track(4)
    out = run(write(tmp_path / "d.wav", x, x), mode="dynamics", bpm=BPM)
    # peak of the burst over the rms of the quiet tone: +20 dB, plus 3.01 dB (peak over rms of a sine)
    assert out["downbeatPunchMedianDb"] == pytest.approx(23.01, abs=0.3)
    assert out["downbeatPunchDbP25"] == pytest.approx(out["downbeatPunchDbP75"], abs=0.3)
    assert (out["downbeats"], out["beatsPerBar"]) == (7, 4.0)  # bar starts 0..24 beats; beat 0 has no lead-in
    assert out["units"]["downbeatPunchMedianDb"] == "dB"


def test_beats_per_bar_and_offset_beats_choose_the_downbeats(tmp_path):
    x = burst_track(3)  # a burst on every third beat
    path = write(tmp_path / "b.wav", x, x)
    three = run(path, mode="dynamics", bpm=BPM, beatsPerBar=3)
    assert (three["downbeats"], three["downbeatPunchMedianDb"]) == (10, pytest.approx(23.01, abs=0.3))
    assert run(path, mode="dynamics", bpm=BPM)["downbeatPunchMedianDb"] < 15  # four-beat bars mostly miss the bursts
    shifted = write(tmp_path / "o.wav", *[burst_track(4, lead=0.5)] * 2)  # the first downbeat comes half a beat later
    on = run(shifted, mode="dynamics", bpm=BPM, offsetBeats=-1)  # beat 0 of the song is one beat into the file
    assert on["downbeatPunchMedianDb"] == pytest.approx(23.01, abs=0.3)


def test_punch_is_counted_per_section_and_skips_downbeats_after_silence(tmp_path):
    x = burst_track(4)
    x[: 4 * RATE] = 0  # the first two bars are silent
    path = write(tmp_path / "s.wav", x, x)
    sections = [{"name": "silent", "startBeat": 0, "endBeat": 8}, {"name": "loud", "startBeat": 8, "endBeat": 24}]
    quiet, loud = run(path, mode="dynamics", bpm=BPM, sections=sections)["sections"]
    assert quiet["downbeats"] == 0
    assert "downbeatPunchMedianDb" not in quiet
    assert loud["downbeats"] == 3  # beat 8 has silence before it
    assert loud["downbeatPunchMedianDb"] == pytest.approx(23.01, abs=0.3)


def test_custom_band_edges_replace_the_default_bands_mode_edges(tmp_path):
    x = tone(6, -12, 100) + tone(6, -12, 3000)
    path = write(tmp_path / "e.wav", x, x)
    default = run(path, mode="bands", windowSeconds=6)
    assert list(default["bandEdgesHz"]) == ["sub", "low", "mid", "high", "air"]
    out = run(path, mode="bands", windowSeconds=6, bands=[[20, 500], [500, 5000]])
    assert out["bandEdgesHz"] == {"20-500": [20, 500], "500-5000": [500, 5000]}
    low, high = out["windows"][0]["bandsDb"]["20-500"], out["windows"][0]["bandsDb"]["500-5000"]
    assert low == pytest.approx(-3.0, abs=0.3)  # each tone carries half the power
    assert high == pytest.approx(-3.0, abs=0.3)


@pytest.mark.parametrize(
    "args",
    [
        {"nearPeakDb": 1, "mode": "level"},
        {"nearPeakDb": 0},
        {"beatsPerBar": 4},
        {"beatsPerBar": 4, "mode": "level", "bpm": 120},
        {"bars": True, "mode": "dynamics", "bpm": 120},
        {"bands": [[0, 100]], "mode": "level"},
    ],
)
def test_bad_dynamics_arguments_are_refused(args):
    with pytest.raises(ValidationError):
        validate_call("audio.analyze", {"path": "/tmp/a.wav", "mode": "dynamics", **args})


# kawaii-bass-v3 (155 bpm, beat 0 at the file start), drop 1A = beats 128-160 and drop 1 = beats 128-192. The dogfood
# measured crest 9.0 dB in drop 1A (peak over RMS of both channels, analysis/m_final.json) and the median downbeat
# peak over pre-RMS 7.6 dB on the mid signal over drop 1 (analysis/extra3.py: peak 0-30 ms after each bar downbeat
# over the RMS 10-60 ms before it, the same definition), so both agree to the rounding of those files.
@pytest.mark.skipif(not V3.exists(), reason="kawaii-bass-v3 mix not on this machine")
def test_crest_and_downbeat_punch_match_the_dogfood_measurement():
    crest = run(V3, mode="dynamics", bpm=155, startBeat=128, endBeat=160)["crestFactorDb"]
    assert crest == pytest.approx(9.0, abs=0.1)
    punch = run(V3, mode="dynamics", bpm=155, startBeat=128, endBeat=192, channel="mid")
    assert punch["downbeatPunchMedianDb"] == pytest.approx(7.6, abs=0.15)
    assert (
        punch["downbeats"] == 15
    )  # the 16th, on the drop itself, follows the silent gap, so it has no level to compare with

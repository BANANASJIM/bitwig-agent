"""audio.analyze mode=loudness against synthetic signals with analytically known BS.1770 values (no Bitwig)."""

import asyncio
import math

import numpy as np
import pytest
from audio_golden import sine as golden_sine
from audio_golden import write
from scipy.signal import freqz_sos

from bitwig_agent.audio import loudness, offline
from bitwig_agent.errors import BridgeError
from bitwig_agent.protocol import validate_call

RATE = 48000


def write_float_wav(path, channels, rate=RATE):
    """32-bit float WAV, so the file carries the exact synthetic samples (no 16-bit rounding)."""
    write(path, channels, rate, 32, is_float=True)


def sine(db, hz, seconds, rate=RATE, phase=0.0):
    return golden_sine(hz, seconds, rate, db=db, phase=phase)


def analyze(path, **args):
    params, _ = validate_call("audio.analyze", {"path": str(path), "mode": "loudness", **args})
    return asyncio.run(offline.analyze(params))


def gain_db(rate, hz):
    """Magnitude of the cascaded K-weighting filter at hz."""
    _, response = freqz_sos(loudness._sos(rate), worN=[hz], fs=rate)
    return float(20 * np.log10(np.abs(response[0])))


def expected_lufs(amplitude_db, hz, channel_weights=(1.0, 1.0), rate=RATE):
    """BS.1770 by hand for a steady sine: -0.691 + 10 log10(sum_c G_c * (A^2/2) * |H(f)|^2), |H| evaluated analytically."""
    power = 10 ** (amplitude_db / 10) / 2
    h = 10 ** (gain_db(rate, hz) / 10)
    return -0.691 + 10 * math.log10(sum(w * power * h for w in channel_weights))


def test_k_weighting_matches_the_standard_at_48k():
    shelf, rlb = loudness._sos(48000)
    # ITU-R BS.1770-4 Table 1 and 2.
    assert shelf[:3] == pytest.approx((1.53512485958697, -2.69169618940638, 1.19839281085285), abs=1e-12)
    assert shelf[4:] == pytest.approx((-1.69065929318241, 0.73248077421585), abs=1e-12)
    assert rlb[4:] == pytest.approx((-1.99004745483398, 0.99007225036621), abs=1e-12)
    assert gain_db(48000, 997) == pytest.approx(0.691, abs=0.01)  # why the -0.691 offset exists
    assert gain_db(48000, 10) < -20
    assert gain_db(48000, 10000) > 3


def test_stereo_sine_is_its_level_in_lufs(tmp_path):
    # EBU TECH 3341 style: a 997 Hz sine at -20 dBFS on both channels reads -20.0 LUFS (the 0.691 offset cancels the K gain).
    tone = sine(-20, 997, 6)
    write_float_wav(tmp_path / "a.wav", [tone, tone])
    out = analyze(tmp_path / "a.wav")
    assert out["integratedLufs"] == pytest.approx(-20.0, abs=0.05)
    assert out["integratedLufs"] == pytest.approx(expected_lufs(-20, 997), abs=0.03)
    assert out["momentaryMaxLufs"] == pytest.approx(-20.0, abs=0.1)
    assert out["shortTermMaxLufs"] == pytest.approx(-20.0, abs=0.1)
    assert out["samplePeakDbfs"] == pytest.approx(-20.0, abs=0.01)
    assert out["channels"] == 2
    assert out["analyzedChannel"] == "all"
    assert out["channelLayout"] == "stereo"


def test_one_kilohertz_uses_the_filter_gain_not_a_guess(tmp_path):
    tone = sine(-20, 1000, 6)
    write_float_wav(tmp_path / "b.wav", [tone, tone])
    out = analyze(tmp_path / "b.wav")
    assert out["integratedLufs"] == pytest.approx(expected_lufs(-20, 1000), abs=0.03)
    assert abs(out["integratedLufs"] + 20) < 0.06


def test_mono_reads_three_lu_below_dual_mono_and_one_channel_of_two_likewise(tmp_path):
    tone = sine(-20, 997, 6)
    write_float_wav(tmp_path / "m.wav", [tone])
    write_float_wav(tmp_path / "l.wav", [tone, [0.0] * len(tone)])
    mono, left = analyze(tmp_path / "m.wav"), analyze(tmp_path / "l.wav")
    assert mono["integratedLufs"] == pytest.approx(-23.0, abs=0.05)
    assert left["integratedLufs"] == pytest.approx(-23.0, abs=0.05)
    assert mono["channelLayout"] == "mono"


def test_relative_gate_ignores_the_quiet_part(tmp_path):
    loud, quiet = (
        sine(-20, 997, 10),
        sine(-45, 997, 10),
    )  # 25 dB apart: the quiet part is below the -10 LU relative gate
    both = loud + quiet
    write_float_wav(tmp_path / "g.wav", [both, both])
    out = analyze(tmp_path / "g.wav")
    assert out["integratedLufs"] == pytest.approx(-20.0, abs=0.1)
    assert out["gating"]["relativeGated"] < out["gating"]["absoluteGated"]
    assert out["gating"]["relativeThresholdLufs"] == pytest.approx(-20 - 3.0 - 10, abs=1.0)


def test_absolute_gate_makes_silence_unmeasurable(tmp_path):
    silent = [0.0] * RATE
    write_float_wav(tmp_path / "s.wav", [silent, silent])
    out = analyze(tmp_path / "s.wav")
    assert out["integratedLufs"] is None
    assert out["truePeakDbtp"] is None
    assert out["gating"]["absoluteGated"] == 0
    quiet = sine(-90, 997, 3)
    write_float_wav(tmp_path / "q.wav", [quiet, quiet])
    assert analyze(tmp_path / "q.wav")["integratedLufs"] is None  # below -70 LUFS


def test_true_peak_finds_the_intersample_peak(tmp_path):
    # fs/4 sine at 45 degrees: every sample is +-0.7071 (-3.01 dBFS) but the waveform peaks at 1.0 between samples.
    tone = sine(0, 12000, 2, phase=math.pi / 4)
    write_float_wav(tmp_path / "t.wav", [tone, tone])
    out = analyze(tmp_path / "t.wav")
    assert out["samplePeakDbfs"] == pytest.approx(-3.01, abs=0.02)
    assert out["truePeakDbtp"] == pytest.approx(0.0, abs=0.1)
    assert out["perChannelTruePeakDbtp"] == [out["truePeakDbtp"]] * 2


def test_true_peak_is_the_sample_peak_for_a_slow_sine(tmp_path):
    tone = sine(-6, 100, 1, phase=math.pi / 2)
    write_float_wav(tmp_path / "u.wav", [tone, tone])
    out = analyze(tmp_path / "u.wav")
    assert out["truePeakDbtp"] == pytest.approx(-6.02, abs=0.05)


def test_loudness_range_of_a_two_level_signal(tmp_path):
    # 30 s at -30 and 30 s at -20 (both above the -20 LU relative gate of the mean): LRA about 10 LU.
    tone = sine(-30, 997, 30) + sine(-20, 997, 30)
    write_float_wav(tmp_path / "r.wav", [tone, tone])
    out = analyze(tmp_path / "r.wav")
    assert out["loudnessRangeLu"] == pytest.approx(10.0, abs=1.0)
    steady = sine(-23, 997, 8)
    write_float_wav(tmp_path / "st.wav", [steady, steady])
    assert analyze(tmp_path / "st.wav")["loudnessRangeLu"] == pytest.approx(0.0, abs=0.2)


def test_short_files_report_what_they_can(tmp_path):
    tone = sine(-20, 997, 1)
    write_float_wav(tmp_path / "short.wav", [tone, tone])
    out = analyze(tmp_path / "short.wav")
    assert out["integratedLufs"] == pytest.approx(-20.0, abs=0.1)
    assert out["shortTermMaxLufs"] is None
    assert out["loudnessRangeLu"] is None
    tiny = sine(-20, 997, 0.2)
    write_float_wav(tmp_path / "tiny.wav", [tiny, tiny])
    assert analyze(tmp_path / "tiny.wav")["integratedLufs"] is None


def test_skip_seconds_drops_the_warm_up(tmp_path):
    tone = sine(-40, 997, 4) + sine(-20, 997, 6)
    write_float_wav(tmp_path / "w.wav", [tone, tone])
    assert analyze(tmp_path / "w.wav", skipSeconds=4)["integratedLufs"] == pytest.approx(-20.0, abs=0.1)
    with pytest.raises(BridgeError):
        analyze(tmp_path / "w.wav", skipSeconds=10)


def test_five_one_weights_and_limits_are_reported(tmp_path):
    tone = sine(-20, 997, 4)
    silent = [0.0] * len(tone)
    write_float_wav(
        tmp_path / "f.wav", [silent, silent, silent, tone, silent, silent]
    )  # LFE only: excluded by the standard
    out = analyze(tmp_path / "f.wav")
    assert out["integratedLufs"] is None
    assert out["channelWeights"] == [1.0, 1.0, 1.0, 0.0, 1.41, 1.41]
    write_float_wav(tmp_path / "f2.wav", [silent, silent, silent, silent, tone, silent])  # Ls: weight 1.41
    surround = analyze(tmp_path / "f2.wav")
    assert surround["integratedLufs"] == pytest.approx(expected_lufs(-20, 997, (1.41,)), abs=0.05)
    assert any("not a certified" in line for line in surround["limits"])


def test_rates_other_than_48k_use_derived_coefficients(tmp_path):
    tone = sine(-20, 997, 6, rate=44100)
    write_float_wav(tmp_path / "r44.wav", [tone, tone], rate=44100)
    out = analyze(tmp_path / "r44.wav")
    assert out["integratedLufs"] == pytest.approx(expected_lufs(-20, 997, rate=44100), abs=0.05)
    assert abs(out["integratedLufs"] + 20) < 0.1


def test_length_cap_names_the_fix(tmp_path, monkeypatch):
    monkeypatch.setattr(loudness, "MAX_SECONDS", 1)
    tone = sine(-20, 997, 2)
    write_float_wav(tmp_path / "long.wav", [tone, tone])
    with pytest.raises(BridgeError) as error:
        analyze(tmp_path / "long.wav")
    assert "skipSeconds" in str(error.value)


def test_true_peak_location_and_exceedances_report_exact_timestamps_and_bars(tmp_path):
    clean = sine(-6, 440, 2)
    write_float_wav(tmp_path / "clean.wav", [clean, clean])
    out_clean = analyze(tmp_path / "clean.wav", bpm=120)
    assert out_clean["truePeakAtSeconds"] is not None
    assert out_clean["truePeakAtBeat"] is not None
    assert out_clean["truePeakAtBar"] >= 1
    assert "truePeakOvers" not in out_clean

    silent = [0.0] * RATE
    write_float_wav(tmp_path / "silent.wav", [silent, silent])
    out_silent = analyze(tmp_path / "silent.wav", bpm=120)
    assert out_silent["truePeakAtSeconds"] is None
    assert out_silent["truePeakAtBeat"] is None
    assert out_silent["truePeakAtBar"] is None
    assert "truePeakOvers" not in out_silent

    x = np.zeros(4 * RATE)
    x[int(0.5 * RATE)] = 0.95
    x[int(2.0 * RATE)] = 0.99
    x[int(2.01 * RATE)] = 0.96
    write_float_wav(tmp_path / "hot.wav", [x.tolist(), np.zeros(4 * RATE).tolist()])
    out = analyze(tmp_path / "hot.wav", bpm=120, beatsPerBar=4)
    assert out["truePeakAtSeconds"] == pytest.approx(2.0, abs=0.01)
    assert out["truePeakAtBeat"] == pytest.approx(4.0, abs=0.02)
    assert out["truePeakAtBar"] == 2
    overs = out["truePeakOvers"]
    assert len(overs) == 2
    assert overs[0]["t"] == pytest.approx(0.5, abs=0.01)
    assert overs[0]["bar"] == 1
    assert overs[1]["t"] == pytest.approx(2.0, abs=0.01)
    assert overs[1]["bar"] == 2
    assert overs[1]["truePeakDbtp"] > overs[0]["truePeakDbtp"] > -1.0

    span = analyze(tmp_path / "hot.wav", startSeconds=1.0, endSeconds=3.0, bpm=120)
    assert span["truePeakAtSeconds"] == pytest.approx(2.0, abs=0.01)
    assert span["truePeakAtBar"] == 2
    assert len(span["truePeakOvers"]) == 1
    assert span["truePeakOvers"][0]["t"] == pytest.approx(2.0, abs=0.01)

    many = np.zeros(3 * RATE)
    for idx in range(15):
        many[int((0.1 + idx * 0.15) * RATE)] = 0.95 + idx * 0.002
    write_float_wav(tmp_path / "many.wav", [many.tolist(), many.tolist()])
    out_many = analyze(tmp_path / "many.wav")
    assert len(out_many["truePeakOvers"]) == loudness.TP_OVER_MAX
    assert [row["t"] for row in out_many["truePeakOvers"]] == sorted(row["t"] for row in out_many["truePeakOvers"])

    short = np.full(15, 0.95)
    assert loudness.analyze([short], 100)["truePeakOvers"][0]["truePeakDbtp"] > -1.0


def test_true_peak_overs_suppression_keeps_peaks_outside_window_and_preserves_bar_boundary(tmp_path):
    x = np.zeros(3 * RATE)
    x[int(0.048 * RATE)] = 0.99
    x[int(0.051 * RATE)] = 0.96
    x[int(0.099 * RATE)] = 0.94
    write_float_wav(tmp_path / "bins.wav", [x.tolist(), np.zeros(3 * RATE).tolist()])
    out = analyze(tmp_path / "bins.wav")
    times = [row["t"] for row in out["truePeakOvers"]]
    assert len(times) == 2
    assert times[0] == pytest.approx(0.048, abs=0.002)
    assert times[1] == pytest.approx(0.099, abs=0.002)

    boundary = np.zeros(3 * RATE)
    boundary[round(1.9996 * RATE)] = 0.98
    write_float_wav(tmp_path / "boundary.wav", [boundary.tolist(), np.zeros(3 * RATE).tolist()])
    out_boundary = analyze(tmp_path / "boundary.wav", bpm=120, beatsPerBar=4)
    assert out_boundary["truePeakAtBar"] == 1
    assert out_boundary["truePeakOvers"][0]["bar"] == 1


def test_sub_100ms_audio_returns_null_loudness_and_keeps_peaks(tmp_path):
    tone = sine(-6, 997, 0.025)
    assert len(loudness.sub_block_energies(np.asarray(tone, dtype=np.float64), RATE)) == 0
    assert loudness.integrated_lufs([np.asarray(tone, dtype=np.float64)], RATE) is None
    write_float_wav(tmp_path / "tiny.wav", [tone, tone])
    out = analyze(tmp_path / "tiny.wav")
    assert out["integratedLufs"] is None
    assert out["momentaryMaxLufs"] is None
    assert out["shortTermMaxLufs"] is None
    assert out["loudnessRangeLu"] is None
    assert out["gating"]["blocks"] == 0
    assert out["samplePeakDbfs"] == pytest.approx(-6.0, abs=0.05)
    assert out["truePeakDbtp"] == pytest.approx(-6.0, abs=0.1)


def test_true_peak_overs_keeps_exceedances_at_both_file_edges(tmp_path):
    x = np.zeros(2 * RATE)
    x[2] = 0.95
    x[RATE] = 0.99
    x[-3] = 0.96
    write_float_wav(tmp_path / "edges.wav", [x.tolist(), np.zeros(2 * RATE).tolist()])
    out = analyze(tmp_path / "edges.wav")
    overs = out["truePeakOvers"]
    assert len(overs) == 3
    assert overs[0]["t"] == pytest.approx(0.0, abs=0.001)
    assert overs[1]["t"] == pytest.approx(1.0, abs=0.002)
    assert overs[2]["t"] == pytest.approx(2.0, abs=0.001)
    assert all(row["truePeakDbtp"] > -1.0 for row in overs)

    short = np.zeros(15)
    short[0] = 0.95
    short[14] = 0.98
    short_overs = loudness.analyze([short], 100)["truePeakOvers"]
    assert [row["t"] for row in short_overs] == [0.0, 0.14]


def test_true_peak_overs_chunks_sample_exceedances_without_losing_edge_or_interior_peaks(monkeypatch):
    x = np.zeros(5000)
    x[2] = 0.95
    x[999] = 0.92
    x[1000] = 0.96
    x[2500:2504] = (0.0, 0.78, 0.78, 0.0)
    x[4997] = 0.97
    unchunked = loudness.analyze([x], 10000)

    monkeypatch.setattr(loudness, "TP_CHUNK", 1000)
    batch_sizes: list[int] = []
    real_record = loudness._record_over_bins

    def spy_record(bins, abs_pos, vals, hop, up_rate):
        batch_sizes.append(len(abs_pos))
        real_record(bins, abs_pos, vals, hop, up_rate)

    monkeypatch.setattr(loudness, "_record_over_bins", spy_record)

    loudness._true_peak_profile(np.full(5000, 0.95), RATE)
    assert batch_sizes
    assert max(batch_sizes[:5]) <= loudness.TP_CHUNK

    chunked = loudness.analyze([x], 10000)
    assert chunked == unchunked
    overs = chunked["truePeakOvers"]
    assert [row["t"] for row in overs] == pytest.approx([0.0, 0.1, 0.25, 0.5], abs=0.002)
    assert overs[2]["truePeakDbtp"] > loudness.db(0.78)
    assert overs[3]["truePeakDbtp"] == pytest.approx(loudness.db(0.97), abs=0.05)

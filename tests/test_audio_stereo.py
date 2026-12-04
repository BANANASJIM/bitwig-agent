"""audio.stereo on synthetic signals with a known answer, and (when present) a real mix."""

import math

import numpy as np
import pytest
from pydantic import ValidationError
from test_audio_sections import BPM, RATE, V3, run, tone, write

from bitwig_agent.audio import bandsplit
from bitwig_agent.errors import BridgeError
from bitwig_agent.protocol import validate_call


def bands_by_name(out):
    return {row["band"]: row for row in out["bands"]}


def test_identical_channels_are_fully_correlated_and_fold_for_free(tmp_path):
    x = tone(3, -12, 300)
    out = run(write(tmp_path / "m.wav", x, x), mode="stereo")
    assert (out["correlation"], out["sideFraction"], out["monoFoldLu"]) == (1.0, 0.0, 0.0)
    assert out["sideToMidDb"] is None  # no side signal at all
    assert out["analyzedChannel"] == "all"
    assert out["provenance"]["metric"] == "audio.stereo"
    assert out["units"]["monoFoldLu"] == "LU"


def test_opposite_channels_are_all_side(tmp_path):
    x = tone(3, -12, 300)
    out = run(write(tmp_path / "o.wav", x, -x), mode="stereo")
    assert (out["correlation"], out["sideFraction"]) == (-1.0, 1.0)
    assert out["monoLufs"] is None  # the mid signal is silent
    assert out["monoFoldLu"] is None


def test_quadrature_channels_lose_3_lu_in_the_fold(tmp_path):
    t = np.arange(4 * RATE) / RATE
    left, right = np.sin(2 * math.pi * 1000 * t), np.cos(2 * math.pi * 1000 * t)
    out = run(write(tmp_path / "q.wav", 0.3 * left, 0.3 * right), mode="stereo")
    assert out["correlation"] == pytest.approx(0, abs=0.01)
    assert out["sideFraction"] == pytest.approx(0.5, abs=0.01)  # side and mid carry equal power
    assert out["monoFoldLu"] == pytest.approx(-3.01, abs=0.02)  # half the power: 10 log10(0.5)


def test_independent_noise_splits_power_evenly_between_mid_and_side(tmp_path):
    rng = np.random.default_rng(7)
    out = run(write(tmp_path / "n.wav", rng.normal(0, 0.1, 4 * RATE), rng.normal(0, 0.1, 4 * RATE)), mode="stereo")
    assert out["correlation"] == pytest.approx(0, abs=0.01)
    assert out["sideFraction"] == pytest.approx(0.5, abs=0.01)
    assert out["sideToMidDb"] == pytest.approx(0, abs=0.1)
    assert out["monoFoldLu"] == pytest.approx(-3.01, abs=0.1)


def test_each_band_is_measured_on_its_own(tmp_path):
    low, high = tone(3, -12, 80), tone(3, -12, 4000)
    path = write(tmp_path / "b.wav", low + high, low - high)  # bass in phase, 4 kHz out of phase
    out = run(path, mode="stereo")
    rows = bands_by_name(out)
    assert list(rows) == ["0-120", "120-500", "500-2000", "2000-6000", "6000-16000"]
    assert rows["0-120"]["correlation"] == 1.0  # the other tone leaks 80 dB or more through the filter
    assert rows["0-120"]["sideFraction"] == pytest.approx(0, abs=1e-3)
    assert rows["2000-6000"]["correlation"] == -1.0
    assert rows["2000-6000"]["sideFraction"] == pytest.approx(1, abs=1e-3)
    assert rows["0-120"]["loHz"] == 0
    assert out["correlation"] == pytest.approx(0, abs=0.01)  # the two equal halves cancel
    assert out["units"]["loHz"] == "Hz"


def test_custom_bands_are_named_by_their_edges_and_clamp_under_nyquist(tmp_path):
    x = tone(2, -12, 1000)
    out = run(
        write(tmp_path / "c.wav", x, x, rate=16000), mode="stereo", bands=[[500, 2000], [6000, 20000], [9000, 12000]]
    )
    assert [row["band"] for row in out["bands"]] == ["500-2000", "6000-20000"]
    clamped = out["bands"][1]
    assert (clamped["clamped"], clamped["hiHz"]) == (True, 7920.0)
    assert out["skippedBands"] == ["9000-12000"]
    assert out["bands"][0]["correlation"] == 1.0


def test_sections_report_one_row_each_and_state_nothing_shared_twice(tmp_path):
    a, b = tone(2, -12, 300), tone(2, -12, 300)
    path = write(tmp_path / "s.wav", np.concatenate([a, a]), np.concatenate([b, -b]))
    sections = [{"name": "mono", "startBeat": 0, "endBeat": 4}, {"name": "wide", "startBeat": 4, "endBeat": 8}]
    mono, wide = run(path, mode="stereo", bpm=BPM, sections=sections)["sections"]
    assert (mono["correlation"], wide["correlation"]) == (1.0, -1.0)
    assert (mono["name"], wide["startSeconds"]) == ("mono", 2.0)


def test_a_mono_file_has_no_stereo_image(tmp_path):
    with pytest.raises(BridgeError, match="two channels"):
        run(write(tmp_path / "m.wav", tone(1)), mode="stereo")


def test_a_span_too_short_to_filter_is_refused(tmp_path):
    x = tone(1)
    with pytest.raises(BridgeError, match="too few"):
        run(write(tmp_path / "t.wav", x, x), mode="stereo", startSeconds=0, endSeconds=0.002)


@pytest.mark.parametrize(
    "args",
    [
        {"bands": [[100, 100]]},
        {"bands": [[200, 100]]},
        {"bands": [[0, 100]], "mode": "level"},
        {"channel": "left"},
    ],
)
def test_bad_stereo_arguments_are_refused(args):
    with pytest.raises(ValidationError):
        validate_call("audio.analyze", {"path": "/tmp/a.wav", "mode": "stereo", **args})


# kawaii-bass-v3 (155 bpm, beat 0 at the file start): the dogfood measured mono fold -0.77 LU in drop 1A with
# pyloudnorm (analysis/s_final.json), whose approximate shelf reads about 0.04 LU off the standard's coefficients, and
# a low band 0.968 correlated by a Butterworth band-pass. Hence the tolerances.
@pytest.mark.skipif(not V3.exists(), reason="kawaii-bass-v3 mix not on this machine")
def test_mono_fold_and_low_end_match_the_dogfood_measurement():
    sections = [
        {"name": "drop1A", "startBeat": 128, "endBeat": 160},
        {"name": "drop1B", "startBeat": 160, "endBeat": 192},
    ]
    out = run(V3, mode="stereo", bpm=155, sections=sections, bands=[[20, 120]])
    drop_a, drop_b = out["sections"]
    assert drop_a["monoFoldLu"] == pytest.approx(-0.77, abs=0.05)
    assert drop_b["monoFoldLu"] == pytest.approx(-0.82, abs=0.05)
    assert drop_a["bands"][0]["correlation"] == pytest.approx(0.968, abs=0.02)


def test_the_band_filter_starts_ahead_of_the_span_by_cycles_of_its_lowest_edge(tmp_path):
    bands, _ = bandsplit.fit([[20, 120], [0, 300]], RATE)
    assert bandsplit.lead_samples(bands, RATE) == RATE // 2  # 10 periods of 20 Hz
    assert (
        bandsplit.lead_samples(bandsplit.fit([[0, 120]], RATE)[0], RATE) == RATE // 12
    )  # a low-pass counts by its top edge
    x = tone(3, -12, 40)
    path = write(tmp_path / "l.wav", x, x)  # a span 0.1 s in has less than the lead before it; one 1 s in has all of it
    for start in (0.1, 1.0):
        row = run(path, mode="stereo", startSeconds=start, endSeconds=start + 0.5, bands=[[20, 120]])["bands"][0]
        assert (row["correlation"], row["sideFraction"]) == (1.0, 0.0)

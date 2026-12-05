"""IIR filtering without the subnormal slowdown: values unchanged within each field's resolution, silence still silent."""

import numpy as np
import pytest
from audio_support import BPM, RATE, run, tone, write
from scipy.signal import butter, sosfilt, sosfiltfilt

from bitwig_agent.analysis_tree import compare
from bitwig_agent.audio import bandsplit, loudness, subnormal

MODES = ("loudness", "stereo", "dynamics", "spectrum")
SECONDS = 12


def noise(seconds, amplitude, seed):
    return amplitude * np.random.default_rng(seed).standard_normal(int(seconds * RATE))


def padded(sound, seconds=SECONDS):
    return np.concatenate([sound, np.zeros(seconds * RATE - len(sound))])


SIGNALS = {
    "mostly_silent": (padded(noise(1, 0.2, 1)), padded(noise(1, 0.2, 2))),
    "near_silent": (padded(noise(5, 1e-9, 3)), padded(noise(5, 1e-9, 4))),
    "quiet_tail": (padded(tone(2, -30, 100) * np.exp(-np.arange(2 * RATE) / RATE)),) * 2,
    "silent": (np.zeros(SECONDS * RATE),) * 2,
    "loud": (tone(SECONDS, -6, 440) + noise(SECONDS, 0.01, 5), tone(SECONDS, -9, 660)),
}


def before(run_filter, x):
    return run_filter(x)


def measured(tmp_path, left, right):
    path = write(tmp_path / "x.wav", left, right)
    return {mode: run(path, mode=mode, bpm=BPM) for mode in MODES}


@pytest.mark.parametrize("name", SIGNALS)
def test_every_metric_is_unchanged_within_its_resolution(tmp_path, monkeypatch, name):
    after = compare.measurements(measured(tmp_path, *SIGNALS[name]))
    monkeypatch.setattr(subnormal, "filtered", before)
    reference = compare.measurements(measured(tmp_path, *SIGNALS[name]))
    assert after.values.keys() == reference.values.keys()
    checked = 0
    for scope, found in reference.values.items():
        assert after.values[scope].keys() == found.keys()
        for path, value in found.items():
            checked += 1
            if value is None or isinstance(value, str | bool):
                assert after.values[scope][path] == value
            else:
                step = reference.resolution.get(path, 1e-6)
                assert after.values[scope][path] == pytest.approx(value, abs=step), (scope, path)
    assert checked or name == "silent"


def subnormals(y):
    return int(np.count_nonzero((y != 0) & (np.abs(y) < np.finfo(np.float64).tiny)))


def test_filtering_digital_silence_reaches_the_subnormal_range_without_the_offset_and_not_with_it():
    sos = butter(4, [1000 / (RATE / 2), 3000 / (RATE / 2)], btype="bandpass", output="sos")
    x = padded(noise(0.5, 0.2, 6), 8)
    assert subnormals(sosfilt(sos, x)) > 0
    seen = []

    def run_filter(signal):
        seen.append(sosfilt(sos, signal))
        return seen[-1].copy()

    out = subnormal.filtered(run_filter, x)
    assert subnormals(seen[0]) == 0
    assert not np.any(np.abs(out[RATE:]))


@pytest.mark.parametrize("path", ["bandpass", "loudness"])
def test_the_filters_of_stereo_and_loudness_go_through_it(monkeypatch, path):
    calls = []

    def spy(run_filter, x):
        calls.append(len(x))
        return run_filter(x)

    monkeypatch.setattr(subnormal, "filtered", spy)
    x = noise(1, 0.1, 7)
    if path == "bandpass":
        bandsplit.bandpass(x, RATE, bandsplit.Band("b", 120, 500, False))
    else:
        loudness.sub_block_energies(x, RATE)
    assert calls


def test_a_loud_signal_is_not_changed_by_the_offset():
    x = noise(1, 0.2, 8)
    band = bandsplit.Band("b", 120, 500, False)
    plain = bandsplit.bandpass(x, RATE, band)
    sos = butter(4, [120 / (RATE / 2), 500 / (RATE / 2)], btype="bandpass", output="sos")
    assert np.allclose(plain, sosfiltfilt(sos, x), atol=1e-12, rtol=0)


def test_digital_silence_is_still_no_signal(tmp_path):
    out = measured(tmp_path, *SIGNALS["silent"])
    assert out["loudness"]["integratedLufs"] is None
    assert out["loudness"]["momentaryMaxLufs"] is None
    assert out["stereo"]["correlation"] is None
    assert out["stereo"]["monoLufs"] is None
    assert all(band["correlation"] is None for band in out["stereo"]["bands"])

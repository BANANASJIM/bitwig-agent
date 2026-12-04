"""The shared 1/3-octave grid and band integration."""

from itertools import pairwise

import numpy as np
import pytest

from bitwig_agent.audio import thirdoctave


def test_centres_are_exact_thirds_around_1000_hz_inside_the_range():
    c = thirdoctave.centers(25, 16000)
    assert c[0] == pytest.approx(31.25, rel=1e-6)  # 1000 * 2^(-5)
    assert 1000.0 in c
    assert all(b / a == pytest.approx(2 ** (1 / 3)) for a, b in pairwise(c))
    assert max(c) <= 16000 < max(c) * 2 ** (1 / 3)
    assert max(thirdoctave.centers(25, 5000)) <= 5000


def test_band_power_sums_bins_and_levels_are_relative_to_total_or_a_reference():
    freqs = np.arange(0, 4000, 10.0)
    power = np.zeros_like(freqs)
    power[freqs == 1000] = 4.0
    power[freqs == 500] = 1.0
    bands = thirdoctave.band_power(freqs, power, [500.0, 1000.0, 2000.0])
    assert list(bands) == [1.0, 4.0, 0.0]
    rel = thirdoctave.levels_db(bands)
    assert rel is not None
    assert rel[1] - rel[0] == pytest.approx(10 * np.log10(4))
    assert 10 * np.log10(np.sum(10 ** (rel / 10))) == pytest.approx(0, abs=1e-9)
    against_one = thirdoctave.levels_db(bands, reference=1.0)
    assert against_one is not None
    assert against_one[1] == pytest.approx(10 * np.log10(4))


def test_no_power_has_no_levels():
    assert thirdoctave.levels_db(np.zeros(3)) is None

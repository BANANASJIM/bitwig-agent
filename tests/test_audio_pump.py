"""audio.pump on ducked tones with a known dip and recovery, and (when present) a real mix."""

import numpy as np
import pytest
from pydantic import ValidationError
from test_audio_sections import BPM, RATE, V3, run, write

from bitwig_agent.audio import pump
from bitwig_agent.protocol import validate_call

BEAT = 60 / BPM  # 0.5 s
DEPTH_DB, RAMP_MS = 12.0, 100.0


def ducked(hz, *, seconds=10.0, every=1, ramp_ms=RAMP_MS, lead=0.0):
    """A tone ducked by DEPTH_DB at every `every`-th beat, then rising linearly in dB back to full level over ramp_ms."""
    t = np.arange(int(seconds * RATE)) / RATE
    since = (t - lead) % (BEAT * every)
    gain_db = -DEPTH_DB * (1 - np.minimum(since / (ramp_ms / 1000), 1))
    return 0.4 * 10 ** (gain_db / 20) * np.sin(2 * np.pi * hz * t)


def rows(out):
    return {row["band"]: row for row in out["bands"]}


def expected_recovery_ms(dip_ms, threshold=1.0):
    return RAMP_MS * (1 - threshold / DEPTH_DB) - dip_ms


def test_a_ducked_tone_reads_its_dip_and_recovery(tmp_path):
    x = ducked(200)  # 200 Hz: the 5 ms envelope covers exactly one period
    out = run(write(tmp_path / "p.wav", x, x), mode="pump", bpm=BPM, bands=[[100, 400]])
    (row,) = out["bands"]
    assert row["band"] == "100-400"
    assert row["beats"] == 19  # beat 0 has no audio before it
    assert row["medianDipDb"] == pytest.approx(-DEPTH_DB, abs=0.6)
    assert row["dipDbP25"] == pytest.approx(row["dipDbP75"], abs=0.05)  # every beat is the same
    assert row["medianDipMs"] < 10  # the 5 ms window and the band-pass smear the duck over a few ms
    assert row["medianRecoveryMs"] == pytest.approx(expected_recovery_ms(row["medianDipMs"]), abs=4)
    assert row["recoveredFraction"] == 1.0
    assert (out["stepBeats"], out["recoveryDb"], out["windowMs"]) == (1.0, 1.0, 500.0)
    assert out["units"]["medianRecoveryMs"] == "ms after the dip"
    assert out["provenance"]["metric"] == "audio.pump"


def test_the_envelope_is_the_average_beat_in_db_re_the_pre_beat_level(tmp_path):
    x = ducked(200)
    out = run(write(tmp_path / "e.wav", x, x), mode="pump", bpm=BPM, bands=[[100, 400]])
    env, times = out["bands"][0]["envelopeDb"], out["envelopeTimesMs"]
    assert len(env) == len(times) == 50  # 10 ms points over the 500 ms window
    assert times[:3] == [0.0, 10.0, 20.0]
    assert min(env) == pytest.approx(
        -DEPTH_DB + 1.2, abs=0.7
    )  # the duck starts at the beat; the first point is 10 ms later
    assert env.index(min(env)) <= 1
    assert env[5] == pytest.approx(-DEPTH_DB * (1 - 50 / RAMP_MS), abs=1.0)  # 50 ms in, half way back (in dB)
    assert env[-1] == pytest.approx(0, abs=0.2)


def test_a_steady_band_does_not_dip_and_the_default_bands_are_measured(tmp_path):
    x = ducked(200) + 0.2 * np.sin(2 * np.pi * 1600 * np.arange(10 * RATE) / RATE)
    out = run(write(tmp_path / "s.wav", x, x), mode="pump", bpm=BPM)
    by_band = rows(out)
    assert list(by_band) == ["0-120", "120-500", "500-2000", "2000-6000", "6000-16000"]
    assert by_band["500-2000"]["medianDipDb"] == pytest.approx(0, abs=0.2)
    assert by_band["500-2000"]["medianDipMs"] is None  # nothing to recover from
    assert by_band["500-2000"]["medianRecoveryMs"] is None
    assert "no dip" in by_band["500-2000"]["reason"]
    assert "reason" not in by_band["120-500"]
    assert by_band["120-500"]["medianDipDb"] < -9  # the 1.6 kHz tone does not leak into the band


def test_step_beats_sets_the_window_and_the_beat_grid(tmp_path):
    x = ducked(200, every=2)  # a duck on every second beat
    path = write(tmp_path / "t.wav", x, x)
    two = run(path, mode="pump", bpm=BPM, bands=[[100, 400]], stepBeats=2)
    assert two["windowMs"] == 1000.0
    assert two["bands"][0]["beats"] == 9  # beats 2, 4, ... 18 (beat 0 has no audio before it)
    assert two["bands"][0]["medianDipDb"] == pytest.approx(-DEPTH_DB, abs=0.6)
    one = run(path, mode="pump", bpm=BPM, bands=[[100, 400]], stepBeats=1)
    assert one["bands"][0]["dipDbP75"] > -1  # the odd beats are not ducked


def test_recovery_threshold_moves_the_recovery_time(tmp_path):
    x = ducked(200)
    path = write(tmp_path / "r.wav", x, x)
    loose = run(path, mode="pump", bpm=BPM, bands=[[100, 400]], recoveryDb=6)["bands"][0]
    tight = run(path, mode="pump", bpm=BPM, bands=[[100, 400]], recoveryDb=0.5)["bands"][0]
    assert loose["medianRecoveryMs"] == pytest.approx(expected_recovery_ms(loose["medianDipMs"], 6), abs=4)
    assert tight["medianRecoveryMs"] > loose["medianRecoveryMs"] + 30


def test_a_dip_that_never_recovers_in_the_window_has_no_recovery_time(tmp_path):
    x = ducked(200, every=4, ramp_ms=2000)  # a duck at beat 4 that takes 2 s to climb back
    out = run(write(tmp_path / "n.wav", x, x), mode="pump", bpm=BPM, bands=[[100, 400]], startBeat=4, endBeat=5)
    row = out["bands"][0]
    assert row["beats"] == 1
    assert row["medianDipDb"] == pytest.approx(-DEPTH_DB, abs=1.5)  # the band-pass undershoots a hard step a little
    assert (row["medianRecoveryMs"], row["recoveredFraction"]) == (None, 0.0)


def test_offset_beats_aligns_the_beat_grid_to_the_file(tmp_path):
    x = ducked(200, lead=0.25)  # the first beat falls 0.25 s into the file
    path = write(tmp_path / "o.wav", x, x)
    aligned = run(path, mode="pump", bpm=BPM, bands=[[100, 400]], offsetBeats=-0.5)["bands"][0]
    assert aligned["medianDipDb"] == pytest.approx(-DEPTH_DB, abs=0.6)
    assert run(path, mode="pump", bpm=BPM, bands=[[100, 400]])["bands"][0]["medianDipDb"] > -DEPTH_DB + 4


def test_sections_each_get_their_beats_and_the_grid_is_stated_once(tmp_path):
    x = np.concatenate([ducked(200, seconds=4), 0.4 * np.sin(2 * np.pi * 200 * np.arange(4 * RATE) / RATE)])
    path = write(tmp_path / "x.wav", x, x)
    sections = [{"name": "pumped", "startBeat": 0, "endBeat": 8}, {"name": "flat", "startBeat": 8, "endBeat": 16}]
    out = run(path, mode="pump", bpm=BPM, bands=[[100, 400]], sections=sections)
    pumped, flat = out["sections"]
    assert pumped["bands"][0]["medianDipDb"] == pytest.approx(-DEPTH_DB, abs=0.6)
    assert pumped["bands"][0]["beats"] == 7  # the first beat of the file has no audio before it
    assert flat["bands"][0]["medianDipDb"] == pytest.approx(0, abs=0.2)
    assert flat["bands"][0]["beats"] == 8  # the first beat's pre-beat span reaches back into the pumped section
    assert "envelopeTimesMs" in out
    assert "envelopeTimesMs" not in pumped
    assert "windowMs" in out


def test_a_silent_pre_beat_level_is_not_measured(tmp_path):
    x = ducked(200)
    x[: 5 * RATE] = 0  # the first five seconds are silence, fading in over the next half second
    x[5 * RATE : int(5.5 * RATE)] *= np.sin(np.linspace(0, np.pi / 2, int(0.5 * RATE))) ** 2
    row = run(write(tmp_path / "q.wav", x, x), mode="pump", bpm=BPM, bands=[[100, 400]])["bands"][0]
    assert row["beats"] == 9  # beats 11..19; beat 10 follows silence
    assert row["medianDipDb"] == pytest.approx(-DEPTH_DB, abs=0.6)
    silent = run(write(tmp_path / "z.wav", 0 * x, 0 * x), mode="pump", bpm=BPM, bands=[[100, 400]])["bands"][0]
    assert silent["beats"] == 0
    assert "medianDipDb" not in silent


def test_a_span_with_no_whole_window_has_no_beats(tmp_path):
    x = ducked(200)
    out = run(write(tmp_path / "w.wav", x, x), mode="pump", bpm=BPM, bands=[[100, 400]], startBeat=3.2, endBeat=3.9)
    assert out["bands"][0]["beats"] == 0


@pytest.mark.parametrize(
    "args",
    [
        {"bpm": None},
        {"stepBeats": 0.1},
        {"recoveryDb": 0},
        {"mode": "level", "stepBeats": 1},
        {"mode": "level", "recoveryDb": 1},
    ],
)
def test_bad_pump_arguments_are_refused(args):
    base = {"path": "/tmp/a.wav", "mode": "pump", "bpm": 120, **args}
    with pytest.raises(ValidationError):
        validate_call("audio.analyze", {k: v for k, v in base.items() if v is not None})


# kawaii-bass-v3 (155 bpm, beat 0 at the file start): the dogfood measured drop 1 (beats 128-192) over every beat as the
# dip of a 5 ms envelope (sosfiltfilt Butterworth) against the 90th percentile of the late beat, and the recovery to
# within 1 dB of it (analysis/s_final.json pump_drop1: bass 90-250 Hz -21.0 dB, 138 ms; chords 300-2000 -10.2 dB,
# 130 ms; presence 2000-6000 -8.5 dB, 102 ms). referenceLevel=settled is that reference (here over the second half
# of the beat instead of from 250 ms on, and 62-63 of the 64 beats because the first has no audio before it): the dips
# agree within 0.6 dB and the recoveries within 12 ms.
V3_PUMP = {"90-250": (-21.0, 138), "300-2000": (-10.2, 130), "2000-6000": (-8.5, 102)}


@pytest.mark.skipif(not V3.exists(), reason="kawaii-bass-v3 mix not on this machine")
def test_drop_pump_matches_the_dogfood_measurement():
    out = run(
        V3,
        mode="pump",
        bpm=155,
        startBeat=128,
        endBeat=192,
        bands=[[90, 250], [300, 2000], [2000, 6000]],
        referenceLevel="settled",
    )
    for row in out["bands"]:
        dip, recovery = V3_PUMP[row["band"]]
        assert row["medianDipDb"] == pytest.approx(dip, abs=0.6), row["band"]
        assert row["medianRecoveryMs"] == pytest.approx(recovery, abs=12), row["band"]


def test_bands_above_nyquist_are_listed_as_skipped(tmp_path):
    x = ducked(200, seconds=4)
    out = run(write(tmp_path / "k.wav", x, x, rate=16000), mode="pump", bpm=BPM, bands=[[100, 400], [9000, 12000]])
    assert [row["band"] for row in out["bands"]] == ["100-400"]
    assert out["skippedBands"] == ["9000-12000"]


def test_a_span_shorter_than_the_filter_can_run_has_no_beats_instead_of_failing(tmp_path):
    x = ducked(200)
    out = run(
        write(tmp_path / "h.wav", x, x), mode="pump", bpm=BPM, bands=[[100, 400]], startSeconds=1, endSeconds=1.002
    )
    assert out["bands"][0]["beats"] == 0


def test_beat_windows_are_measured_in_chunks_with_the_same_result(tmp_path, monkeypatch):
    x = ducked(200)
    path = write(tmp_path / "c.wav", x, x)
    whole = run(path, mode="pump", bpm=BPM, bands=[[100, 400]])
    monkeypatch.setattr(pump, "CHUNK_SAMPLES", 3 * 24000)  # three beat windows at a time
    chunked = run(path, mode="pump", bpm=BPM, bands=[[100, 400]])
    assert chunked["bands"] == whole["bands"]

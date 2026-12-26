"""audio.key_fit on synthetic chords, saturated bass, out-of-key bleed, silence and sections."""

import json
import math

import numpy as np
import pytest
from audio_support import BPM, RATE, run, tone, write
from pydantic import ValidationError

from bitwig_agent.audio.key_fit import analyze_key_fit
from bitwig_agent.audio.source import WavError
from bitwig_agent.errors import BridgeError
from bitwig_agent.protocol import validate_call


def _midi_hz(midi: float) -> float:
    return 440.0 * (2.0 ** ((midi - 69.0) / 12.0))


def _chord(midis: tuple[float, ...], seconds: float = 2.0, db: float = -12.0, rate: int = RATE) -> np.ndarray:
    t = np.arange(int(seconds * rate)) / rate
    amp = 10 ** (db / 20) / max(len(midis), 1)
    out = np.zeros_like(t)
    for note in midis:
        hz = _midi_hz(note)
        out += amp * (np.sin(2 * math.pi * hz * t) + 0.35 * np.sin(4 * math.pi * hz * t))
    return out


def _saturated_bass(midi: float, seconds: float = 2.0, drive: float = 4.5, rate: int = RATE) -> np.ndarray:
    t = np.arange(int(seconds * rate)) / rate
    hz = _midi_hz(midi)
    raw = (
        np.sin(2 * math.pi * hz * t) + 0.45 * np.sin(2 * math.pi * 3 * hz * t) + 0.35 * np.sin(2 * math.pi * 5 * hz * t)
    )
    return 0.35 * np.tanh(drive * raw)


def test_in_key_chords_and_bass_report_high_key_fit_and_no_clash(tmp_path):
    bass = _chord((38,), seconds=2.5, db=-8.0)
    pad = _chord((62, 65, 69), seconds=2.5, db=-14.0)
    mix = bass + pad
    out = run(write(tmp_path / "d_minor.wav", mix, mix), mode="key_fit", key="D:aeolian")
    assert out["provenance"]["metric"] == "audio.key_fit"
    assert out["units"]["inKeyShare"] == "ratio"
    assert out["expectedKey"] == "D:aeolian"
    assert out["detectedKey"] == "D:aeolian"
    assert out["detectedCorrelation"] > 0.5
    assert out["keyCorrelation"] > 0.5
    assert out["isTonal"] is True
    assert out["inKeyShare"] >= 0.90
    assert out["outOfKeyShare"] <= 0.10
    assert out["bassInKeyShare"] >= 0.90
    assert out["bassDominantPitchClass"] == "D"
    assert out["keyClash"] is False
    assert {row["name"] for row in out["topPitchClasses"][:3]} <= {"D", "F", "A"}


def test_saturated_minor_bass_handles_fifth_harmonic_without_false_clash(tmp_path):
    bass = _saturated_bass(38, seconds=2.5, drive=4.5)
    out = run(write(tmp_path / "sat_d_bass.wav", bass, bass), mode="key_fit", key="D:aeolian")
    assert out["harmonicsRemoved"] is True
    assert out["bassDominantPitchClass"] == "D"
    assert out["bassInKeyShare"] >= 0.85
    assert out["inKeyShare"] >= 0.85
    assert out["keyClash"] is False


def test_out_of_key_b_major_bleed_over_d_aeolian_bass_triggers_clash(tmp_path):
    bass = _chord((38,), seconds=2.5, db=-12.0)
    bleed = _chord((59, 63, 66), seconds=2.5, db=-10.0)
    mix = bass + bleed
    out = run(write(tmp_path / "bleed.wav", mix, mix), mode="key_fit", key="D:aeolian")
    assert out["isTonal"] is True
    assert out["outOfKeyShare"] > 0.28
    assert out["keyClash"] is True


def test_out_of_key_bass_is_not_rescued_by_harmonic_removal(tmp_path):
    bass = _saturated_bass(39, seconds=2.5, drive=3.5)
    out = run(write(tmp_path / "eb_bass.wav", bass, bass), mode="key_fit", key="D:aeolian")
    assert out["bassInKeyShare"] < 0.20
    assert out["outOfKeyShare"] > 0.50
    assert out["keyClash"] is True


def test_key_omitted_detects_best_fit_key_for_major_and_minor(tmp_path):
    c_maj = _chord((48, 60, 64, 67), seconds=2.0, db=-10.0)
    out_maj = run(write(tmp_path / "c_maj.wav", c_maj, c_maj), mode="key_fit")
    assert out_maj["detectedKey"] == "C:ionian"
    assert out_maj["detectedCorrelation"] > 0.5
    assert "expectedKey" not in out_maj
    assert "keyClash" not in out_maj
    assert out_maj["harmonicsRemoved"] is False

    a_min = _chord((57, 60, 64), seconds=2.0, db=-10.0)
    out_min = run(write(tmp_path / "a_min.wav", a_min, a_min), mode="key_fit")
    assert out_min["detectedKey"] == "A:aeolian"
    assert out_min["isTonal"] is True


def test_modal_key_and_custom_clash_threshold_are_honored(tmp_path):
    dorian_chord = _chord((50, 53, 57, 59), seconds=2.0, db=-10.0)
    path = write(tmp_path / "dorian.wav", dorian_chord, dorian_chord)
    in_dorian = run(path, mode="key_fit", key="D:dorian")
    assert in_dorian["expectedKey"] == "D:dorian"
    assert in_dorian["inKeyShare"] >= 0.90
    assert in_dorian["keyClash"] is False
    assert in_dorian["keyCorrelation"] > 0.3

    strict = run(path, mode="key_fit", key="D:aeolian", clashThreshold=0.10)
    loose = run(path, mode="key_fit", key="D:aeolian", clashThreshold=0.80)
    assert strict["clashThreshold"] == 0.10
    assert strict["keyClash"] is True
    assert loose["keyClash"] is False


@pytest.mark.parametrize("brown", [False, True])
def test_noise_is_non_tonal_and_measures_nothing(tmp_path, brown):
    noise = np.random.default_rng(42).normal(0.0, 0.15, 2 * RATE)
    if brown:
        noise = np.cumsum(noise)
        noise = 0.3 * (noise - noise.mean()) / np.abs(noise).max()
    out = run(write(tmp_path / "noise.wav", noise, noise), mode="key_fit", key="D:aeolian")
    assert out["isTonal"] is False
    assert out["tonalShare"] < 0.05
    for field in ("detectedKey", "inKeyShare", "outOfKeyShare", "bassInKeyShare", "bodyInKeyShare", "keyClash"):
        assert out[field] is None, field


@pytest.mark.parametrize(
    ("key", "bass", "pad"),
    [
        ("D:aeolian", 38, (62, 66, 69)),
        ("D:aeolian", 38, (66, 69, 74)),
        ("D:aeolian", 38, (66,)),
        ("C:aeolian", 36, (64,)),
    ],
)
@pytest.mark.parametrize("saturated", [False, True])
def test_played_major_third_over_its_root_clashes(tmp_path, key, bass, pad, saturated):
    low = 0.6 * _saturated_bass(bass) if saturated else _chord((bass,), db=-8.0)
    mix = low + _chord(pad, db=-8.0)
    out = run(write(tmp_path / "third.wav", mix, mix), mode="key_fit", key=key)
    assert out["bassInKeyShare"] >= 0.90
    assert out["bodyInKeyShare"] < 0.72
    assert out["keyClash"] is True


@pytest.mark.parametrize("midi", [24, 26, 28, 29, 31, 33, 34, 36, 38, 40])
def test_harmonics_of_every_in_key_bass_note_do_not_clash(tmp_path, midi):
    bass = _saturated_bass(midi)
    out = run(write(tmp_path / "bass.wav", bass, bass), mode="key_fit", key="D:aeolian")
    assert out["harmonicsRemoved"] is True
    assert out["keyClash"] is False


@pytest.mark.parametrize(
    ("midi", "expected_pc", "clash"),
    [
        (24, "C", False),
        (25, "C#", True),
        (26, "D", False),
        (27, "D#", True),
        (28, "E", False),
    ],
)
def test_deep_sub_bass_fundamentals_down_to_c1_are_measured_cleanly(tmp_path, midi, expected_pc, clash):
    sub = tone(2.5, -10.0, _midi_hz(midi))
    out = run(write(tmp_path / f"sub_{midi}.wav", sub, sub), mode="key_fit", key="D:aeolian")
    assert out["isTonal"] is True
    assert out["bassDominantPitchClass"] == expected_pc
    assert out["keyClash"] is clash
    if clash:
        assert out["bassInKeyShare"] < 0.15
    else:
        assert out["bassInKeyShare"] >= 0.90


@pytest.mark.parametrize(
    ("alias", "canonical", "notes"),
    [
        ("D:minor", "D:aeolian", (38, 62, 65, 69)),
        ("D:Minor", "D:aeolian", (38, 62, 65, 69)),
        ("C:major", "C:ionian", (48, 60, 64, 67)),
        ("C:Major", "C:ionian", (48, 60, 64, 67)),
    ],
)
def test_major_and_minor_key_aliases_are_accepted_and_canonicalized(tmp_path, alias, canonical, notes):
    sig = _chord(notes, seconds=2.0, db=-10.0)
    path = write(tmp_path / f"{alias.replace(':', '_')}.wav", sig, sig)
    validate_call("audio.analyze", {"path": str(path), "mode": "key_fit", "key": alias})
    validate_call("audio.analyze", {"path": str(path), "mode": "bands", "key": alias})
    out_alias = run(path, mode="key_fit", key=alias)
    out_canon = run(path, mode="key_fit", key=canonical)
    assert out_alias["expectedKey"] == canonical
    assert out_alias["inKeyShare"] == out_canon["inKeyShare"]
    assert out_alias["keyClash"] is False


def test_silence_and_ultrasonic_tone_return_null_measurements_with_silence_note(tmp_path):
    silent = np.zeros(2 * RATE)
    out = json.loads(
        json.dumps(run(write(tmp_path / "z.wav", silent, silent), mode="key_fit", key="D:aeolian"), allow_nan=False)
    )
    assert out["detectedKey"] is None
    assert out["inKeyShare"] is None
    assert out["keyClash"] is None
    assert "digital silence" in out["silenceNote"]

    ultra = tone(2.0, -12.0, 12000.0)
    out_ultra = run(write(tmp_path / "u.wav", ultra, ultra), mode="key_fit", key="D:aeolian")
    assert out_ultra["detectedKey"] is None
    assert out_ultra["inKeyShare"] is None
    assert "no energy in 31-2200 Hz" in out_ultra["silenceNote"]


def test_low_sample_rate_runs_without_decimation_and_short_clip_is_refused(tmp_path):
    low_rate = 8000
    sig = _chord((50, 53, 57), seconds=1.0, db=-10.0, rate=low_rate)
    out = run(write(tmp_path / "low_sr.wav", sig, sig, rate=low_rate), mode="key_fit", key="D:aeolian")
    assert out["inKeyShare"] >= 0.90
    assert out["keyClash"] is False

    short = tone(0.5)
    with pytest.raises(BridgeError, match="too few"):
        run(write(tmp_path / "short.wav", short, short), mode="key_fit", startSeconds=0.0, endSeconds=0.01)

    with pytest.raises(WavError, match="key must look like"):
        analyze_key_fit(tone(1.0), RATE, key="H:aeolian")


def test_sections_evaluate_each_span_and_lift_shared_fields(tmp_path):
    good = _chord((38, 62, 65, 69), seconds=2.0, db=-10.0)
    bad = _chord((38,), seconds=2.0, db=-12.0) + _chord((59, 63, 66), seconds=2.0, db=-10.0)
    mix = np.concatenate([good, bad])
    sections = [{"name": "verse", "startBeat": 0, "endBeat": 4}, {"name": "bleed", "startBeat": 4, "endBeat": 8}]
    out = run(write(tmp_path / "sec.wav", mix, mix), mode="key_fit", key="D:aeolian", bpm=BPM, sections=sections)
    assert out["expectedKey"] == "D:aeolian"
    assert out["bassRangeHz"] == [31.0, 260.0]
    assert out["bodyRangeHz"] == [260.0, 2200.0]
    verse, bleed = out["sections"]
    assert "expectedKey" not in verse
    assert verse["keyClash"] is False
    assert bleed["keyClash"] is True
    assert "overall" in out


@pytest.mark.parametrize(
    ("args", "match"),
    [
        ({"mode": "level", "key": "D:aeolian"}, "mode=bands or key_fit"),
        ({"mode": "key_fit", "spectrogramPath": "/tmp/s.png"}, "mode=bands only"),
        ({"mode": "bands", "clashThreshold": 0.2}, "mode=key_fit only"),
        ({"mode": "key_fit", "key": "H:aeolian"}, "String should match pattern"),
        ({"mode": "key_fit", "clashThreshold": 0.01}, "greater than or equal to 0.05"),
    ],
)
def test_bad_key_fit_arguments_are_refused(args, match):
    with pytest.raises(ValidationError, match=match):
        validate_call("audio.analyze", {"path": "/tmp/a.wav", **args})

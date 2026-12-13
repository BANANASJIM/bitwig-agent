"""The monitoring simulation of audio.excerpt and audio.ab on synthetic signals (no Bitwig)."""

import json
import math
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf
from audio_support import RATE, tone, write

from bitwig_agent.audio import listen, loudness
from bitwig_agent.errors import BridgeError
from bitwig_agent.protocol import validate_call
from bitwig_agent.protocol.monitor import PRESETS

SECONDS = 4
HALF = SECONDS * RATE // 2
HP = {"highpassHz": 200, "order": 2}
BUTTERWORTH_TOLERANCE_DB = 0.5
PASSBAND_TOLERANCE_DB = 0.3


def call(method, **args):
    params, _ = validate_call(method, args)
    return getattr(listen, method.split(".")[1])(params)


def butterworth_db(hz, cutoff, order, kind):
    """Digital Butterworth gain in dB (bilinear prewarped): |H|^2 = 1 / (1 + r^2n), r = tan(pi f/fs) / tan(pi fc/fs)."""
    r = math.tan(math.pi * hz / RATE) / math.tan(math.pi * cutoff / RATE)
    return -10 * math.log10(1 + (1 / r if kind == "high" else r) ** (2 * order))


def settled_db(x):
    """RMS of the second half in dB, past the filter's start-up."""
    return 20 * math.log10(float(np.sqrt(np.mean(x[len(x) // 2 :] ** 2))))


def cut(tmp_path, left, right, **monitor):
    path = str(write(tmp_path / "in.wav", left, right))
    result = call(
        "audio.excerpt",
        path=path,
        startSeconds=0,
        endSeconds=SECONDS,
        outPath=str(tmp_path),
        overwrite=True,
        monitor=monitor,
    )
    return result, sf.read(result["path"], always_2d=True)[0]


def test_highpass_attenuates_60_hz_as_butterworth_predicts(tmp_path):
    x = tone(SECONDS, -6, hz=60)
    _, out = cut(tmp_path, x, x, **HP)
    expected = butterworth_db(60, 200, 2, "high")
    assert settled_db(out[:, 0]) - settled_db(x) == pytest.approx(expected, abs=BUTTERWORTH_TOLERANCE_DB)


def test_1khz_passes_and_the_gain_applies_after_the_filters(tmp_path):
    x = tone(SECONDS, -6, hz=1000)
    _, out = cut(tmp_path, x, x, **HP, lowpassHz=8000)
    assert settled_db(out[:, 0]) - settled_db(x) == pytest.approx(0, abs=PASSBAND_TOLERANCE_DB)
    _, loud = cut(tmp_path, x, x, **HP, gainDb=6)
    assert settled_db(loud[:, 0]) - settled_db(out[:, 0]) == pytest.approx(6, abs=PASSBAND_TOLERANCE_DB)


def test_lowpass_attenuates_above_its_cutoff(tmp_path):
    x = tone(SECONDS, -6, hz=8000)
    _, out = cut(tmp_path, x, x, lowpassHz=2000, order=2)
    expected = butterworth_db(8000, 2000, 2, "low")
    assert settled_db(out[:, 0]) - settled_db(x) == pytest.approx(expected, abs=BUTTERWORTH_TOLERANCE_DB)


def test_mono_fold_comes_before_the_filters(tmp_path):
    x = tone(SECONDS, -6, hz=1000)
    result, out = cut(tmp_path, x, 0.5 * x, mono=True, **HP)
    assert settled_db(out[:, 0]) - settled_db(x) == pytest.approx(20 * math.log10(0.75), abs=PASSBAND_TOLERANCE_DB)
    assert np.array_equal(out[:, 0], out[:, 1])
    assert result["monitor"]["mono"] is True


def test_opposite_channels_fold_to_silence_and_say_so(tmp_path):
    x = tone(SECONDS, -6, hz=1000)
    result, out = cut(tmp_path, x, -x, mono=True)
    assert not out.any()
    assert result["monitor"]["silent"] is True
    with pytest.raises(BridgeError, match="loudness cannot be measured"):
        call(
            "audio.ab",
            a=str(write(tmp_path / "a.wav", x, -x)),
            b=str(write(tmp_path / "b.wav", x, x)),
            segmentSeconds=1,
            startSeconds=0,
            endSeconds=SECONDS,
            outPath=str(tmp_path / "ab.wav"),
            monitor={"mono": True},
        )


@pytest.mark.parametrize("name", PRESETS)
def test_presets_echo_their_numbers(tmp_path, name):
    x = tone(SECONDS, -6, hz=1000)
    shown = cut(tmp_path, x, x, preset=name)[0]["monitor"]
    preset = PRESETS[name]
    assert shown["simulated"] is True
    assert {k: shown[k] for k in preset._fields} == preset._asdict()
    assert shown["nominalSlopeDbPerOctave"] == 6 * preset.order


def test_explicit_fields_replace_the_preset(tmp_path):
    x = tone(SECONDS, -6, hz=1000)
    shown = cut(tmp_path, x, x, preset="phone", highpassHz=500, mono=False)[0]["monitor"]
    assert (shown["highpassHz"], shown["lowpassHz"], shown["mono"]) == (500, PRESETS["phone"].lowpassHz, False)


def test_ab_matches_loudness_on_the_filtered_signals(tmp_path):
    """b has 10 dB more at 60 Hz than a, equal at 1 kHz: unfiltered b is louder, filtered the two are level."""
    a = tone(SECONDS, -20, hz=1000)
    b = tone(SECONDS, -20, hz=1000) + tone(SECONDS, -10, hz=60)
    args = {
        "a": str(write(tmp_path / "a.wav", a, a)),
        "b": str(write(tmp_path / "b.wav", b, b)),
        "segmentSeconds": 1,
        "startSeconds": 0,
        "endSeconds": SECONDS,
    }
    plain = call("audio.ab", **args, outPath=str(tmp_path / "p.wav"))
    heard = call("audio.ab", **args, outPath=str(tmp_path / "m.wav"), monitor={"highpassHz": 400, "order": 4})
    assert plain["loudness"]["bLufs"] - plain["loudness"]["aLufs"] > 5
    assert heard["loudness"]["bLufs"] - heard["loudness"]["aLufs"] == pytest.approx(0, abs=0.3)
    assert abs(heard["segments"][1]["gainDb"]) < 0.3
    data = sf.read(heard["path"], always_2d=True)[0]
    for k, row in enumerate(heard["segments"]):
        part = data[row["outStartFrame"] : row["outEndFrame"]][RATE // 4 :]
        assert loudness.integrated_lufs([part[:, 0], part[:, 1]], RATE) == pytest.approx(
            heard["loudness"]["aLufs"], abs=0.3
        ), k
    assert heard["monitor"]["highpassHz"] == 400
    assert json.loads(Path(heard["manifest"]).read_text(encoding="utf-8"))["monitor"]["simulated"] is True


@pytest.mark.parametrize(("mono", "channels", "layout"), [(False, 2, "2 channels"), (True, 1, "one channel")])
def test_ab_names_the_layout_it_wrote(tmp_path, mono, channels, layout):
    a = tone(SECONDS, -20, hz=1000)
    b = tone(SECONDS, -26, hz=1000)
    out = call(
        "audio.ab",
        a=str(write(tmp_path / "a.wav", a, a)),
        b=str(write(tmp_path / "b.wav", b, b)),
        segmentSeconds=1,
        startSeconds=0,
        endSeconds=SECONDS,
        outPath=str(tmp_path / "ab.wav"),
        monitor={"mono": mono, "highpassHz": 100},
    )
    assert sf.read(out["path"], always_2d=True)[0].shape[1] == out["channels"] == channels
    assert out["monitor"]["outputLayout"] == layout


def test_excerpt_layout_follows_what_was_written(tmp_path):
    x = tone(SECONDS, -6)
    assert cut(tmp_path, x, x, highpassHz=100)[0]["monitor"]["outputLayout"] == "2 channels"
    mid = call(
        "audio.excerpt",
        path=str(write(tmp_path / "m.wav", x, x)),
        startSeconds=0,
        endSeconds=SECONDS,
        outPath=str(tmp_path),
        overwrite=True,
        channel="mid",
        monitor={"mono": True},
    )
    assert mid["monitor"]["outputLayout"] == "one channel"
    assert "channel=mid" in cut(tmp_path, x, x, mono=True)[0]["monitor"]["outputLayout"]


def test_output_gain_follows_the_loudness_match(tmp_path):
    a = tone(SECONDS, -20, hz=1000)
    b = tone(SECONDS, -26, hz=1000)
    args = {
        "a": str(write(tmp_path / "a.wav", a)),
        "b": str(write(tmp_path / "b.wav", b)),
        "segmentSeconds": 1,
        "startSeconds": 0,
    }
    args["endSeconds"] = SECONDS
    base = call("audio.ab", **args, outPath=str(tmp_path / "0.wav"), monitor={"mono": True})
    loud = call("audio.ab", **args, outPath=str(tmp_path / "6.wav"), monitor={"mono": True, "gainDb": 6})
    assert loud["segments"][1]["gainDb"] == base["segments"][1]["gainDb"]
    assert loud["peakDbfs"] - base["peakDbfs"] == pytest.approx(6, abs=0.05)


@pytest.mark.parametrize(
    "monitor",
    [{}, {"highpassHz": 500, "lowpassHz": 100}, {"preset": "tablet"}, {"order": 0}],
)
def test_invalid_monitor_arguments_are_refused(monitor):
    with pytest.raises(ValueError, match="monitor"):
        validate_call(
            "audio.excerpt",
            {"path": "/x.wav", "startSeconds": 0, "endSeconds": 1, "outPath": "/o.wav", "monitor": monitor},
        )


def test_cutoff_above_nyquist_is_invalid_params(tmp_path):
    x = tone(SECONDS, -6)
    with pytest.raises(BridgeError, match="Nyquist"):
        cut(tmp_path, x, x, lowpassHz=23900)


def test_silent_follows_the_written_float32_data(tmp_path):
    """L = R for 0.5 s, then L = -R: a cut still holding the filter's tail is not silent, one far past it is."""
    x = tone(2, -12, hz=997)
    right = x.copy()
    right[RATE // 2 :] *= -1
    path = str(write(tmp_path / "in.wav", x, right))
    shown = {}
    for start in (0.52, 0.6):
        result = call(
            "audio.excerpt",
            path=path,
            startSeconds=start,
            endSeconds=1.5,
            outPath=str(tmp_path / f"s{start}.wav"),
            monitor={"preset": "phone"},
        )
        shown[start] = (result["monitor"]["silent"], bool(sf.read(result["path"])[0].any()))
    assert shown == {0.52: (False, True), 0.6: (True, False)}


def test_excerpt_reports_a_peak_above_full_scale_without_changing_the_gain(tmp_path):
    x = tone(SECONDS, -3, hz=1000)
    path = str(write(tmp_path / "in.wav", x, x))
    args = {"path": path, "startSeconds": 0, "endSeconds": 2, "outPath": str(tmp_path)}
    quiet = call("audio.excerpt", **args, monitor={"mono": True}, overwrite=True)
    loud = call("audio.excerpt", **args, monitor={"mono": True, "gainDb": 12}, overwrite=True)
    assert quiet["warnings"] == []
    assert loud["peakDbfs"] > 0
    assert "above full scale" in loud["warnings"][0]


def test_text_states_the_numbers_it_applies(tmp_path):
    x = tone(SECONDS, -6)
    with pytest.raises(BridgeError, match=r"sample rate 48000 Hz, Nyquist 24000 Hz"):
        cut(tmp_path, x, x, lowpassHz=23900)
    shown = cut(tmp_path, x, x, mono=True)[0]["monitor"]
    assert "mean of the 2 source channels" in shown["operations"][0]
    assert "channel=mid" in shown["outputLayout"]
    assert shown["nominalSlopeDbPerOctave"] == 12

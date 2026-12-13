"""audio.excerpt and audio.ab on synthetic signals with known bars and gains (no Bitwig)."""

import json
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf
from audio_support import tone

from bitwig_agent.audio import listen
from bitwig_agent.errors import BridgeError
from bitwig_agent.protocol import validate_call

RATE = 8000
BAR = 2 * RATE  # 120 bpm, 4/4: one bar is two seconds
TEMPO = {"bpm": 120}


def call(method, **args):
    params, _ = validate_call(method, args)
    return getattr(listen, method.split(".")[1])(params)


def wav(path, *channels):
    sf.write(path, np.stack(channels, axis=1), RATE, subtype="FLOAT")
    return str(path)


def burst_file(path):
    """Silence with a 997 Hz burst filling bar 3 only (left) and a quieter copy (right)."""
    left = np.zeros(8 * BAR)
    left[2 * BAR : 3 * BAR] = tone(2, -6, rate=RATE)
    return wav(path, left, left * 0.5)


def test_excerpt_cuts_bars_to_exact_frames_and_verifies_the_file(tmp_path):
    result = call(
        "audio.excerpt", path=burst_file(tmp_path / "in.wav"), startBar=3, endBar=4, outPath=str(tmp_path), **TEMPO
    )
    data, rate = sf.read(result["path"], always_2d=True)
    assert (result["startFrame"], result["endFrame"], result["frames"]) == (2 * BAR, 3 * BAR, BAR)
    assert (result["startSeconds"], result["endSeconds"], result["startBar"], result["endBar"]) == (4.0, 6.0, 3.0, 4.0)
    assert (result["channels"], result["sampleRate"], rate, data.shape) == (2, RATE, RATE, (BAR, 2))
    assert np.abs(data[:, 0]).max() > 0.4
    assert listen.check_wav(Path(result["path"]), BAR, 2, RATE) is None


def test_excerpt_channel_modes(tmp_path):
    path = burst_file(tmp_path / "in.wav")
    base = {"path": path, "startSeconds": 4, "endSeconds": 6}
    left = sf.read(call("audio.excerpt", **base, channel="left", outPath=str(tmp_path / "l.wav"))["path"])[0]
    right = sf.read(call("audio.excerpt", **base, channel="right", outPath=str(tmp_path / "r.wav"))["path"])[0]
    mid = sf.read(call("audio.excerpt", **base, channel="mid", outPath=str(tmp_path / "m.wav"))["path"])[0]
    side = sf.read(call("audio.excerpt", **base, channel="side", outPath=str(tmp_path / "s.wav"))["path"])[0]
    assert left.ndim == 1
    assert np.allclose(right, left * 0.5, atol=1e-6)
    assert np.allclose(mid, left * 0.75, atol=1e-6)
    assert np.allclose(side, left * 0.25, atol=1e-6)


def test_excerpt_fades_clamps_and_refuses_overwrite(tmp_path):
    path = burst_file(tmp_path / "in.wav")
    out = str(tmp_path / "x.wav")
    result = call("audio.excerpt", path=path, startSeconds=4, endSeconds=99, fadeMs=100, outPath=out)
    data = sf.read(out)[0]
    assert result["endClamped"]
    assert result["endFrame"] == 8 * BAR
    assert abs(data[0, 0]) < 0.01
    assert abs(data[-1, 0]) < 0.01
    assert np.allclose(
        data[RATE // 2 : 2 * BAR - RATE // 2, 0][:100], tone(2, -6, rate=RATE)[RATE // 2 :][:100], atol=1e-6
    )
    with pytest.raises(BridgeError) as error:
        call("audio.excerpt", path=path, startSeconds=4, endSeconds=6, outPath=out)
    assert error.value.error["reason"] == "target_exists"
    assert call("audio.excerpt", path=path, startSeconds=4, endSeconds=6, outPath=out, overwrite=True)["frames"] == BAR


def test_a_broken_riff_size_is_caught(tmp_path):
    path = tmp_path / "x.wav"
    wav(path, tone(1, rate=RATE), tone(1, rate=RATE))
    assert listen.check_wav(path, RATE, 2, RATE) is None
    raw = bytearray(path.read_bytes())
    raw[4:8] = (len(raw) + 100).to_bytes(4, "little")
    path.write_bytes(raw)
    problem = listen.check_wav(path, RATE, 2, RATE)
    assert problem
    assert "RIFF size" in problem
    path.write_bytes(raw[:-8])
    assert listen.check_wav(path, RATE, 2, RATE) is not None


def test_excerpt_needs_tempo_for_bars():
    with pytest.raises(ValueError, match="bpm or tempoChanges"):
        validate_call("audio.excerpt", {"path": "/tmp/a.wav", "startBar": 1, "endBar": 2, "outPath": "/tmp/o.wav"})


def pair(tmp_path, b_db=-12.0, steps=None):
    a = np.concatenate([tone(2, -6, rate=RATE)] * 8)
    b = (
        np.concatenate([tone(2, db, rate=RATE) for db in steps])
        if steps
        else np.concatenate([tone(2, b_db, rate=RATE)] * 8)
    )
    return wav(tmp_path / "a.wav", a, a), wav(tmp_path / "b.wav", b, b)


def rms(x):
    return float(np.sqrt(np.mean(x * x)))


def test_ab_alternates_on_bars_with_one_gain_for_b(tmp_path):
    a, b = pair(tmp_path)
    result = call("audio.ab", a=a, b=b, startBar=1, endBar=9, segmentBars=2, outPath=str(tmp_path / "ab.wav"), **TEMPO)
    assert [(s["label"], s["file"]) for s in result["segments"]] == [("A", a), ("B", b), ("A", a), ("B", b)]
    assert [s["sourceStartSeconds"] for s in result["segments"]] == [0.0, 4.0, 8.0, 12.0]
    assert [s["outStartSeconds"] for s in result["segments"]] == [0.0, 4.0, 8.0, 12.0]
    assert result["segments"][1]["gainDb"] == pytest.approx(6.0, abs=0.05)
    assert result["segments"][0]["gainDb"] == 0.0
    assert result["loudness"]["aLufs"] - result["loudness"]["bLufs"] == pytest.approx(6.0, abs=0.05)
    assert (result["frames"], result["startBar"], result["endBar"]) == (8 * BAR, 1.0, 9.0)
    out = sf.read(result["path"], always_2d=True)[0]
    assert listen.check_wav(tmp_path / "ab.wav", 8 * BAR, 2, RATE) is None
    levels = [rms(out[k * 4 * RATE + RATE : (k + 1) * 4 * RATE - RATE, 0]) for k in range(4)]
    assert levels == pytest.approx([levels[0]] * 4, rel=0.01)
    assert json.loads((tmp_path / "ab.json").read_text(encoding="utf-8"))["segments"][1]["label"] == "B"


def test_ab_crossfade_is_equal_power(tmp_path):
    a = wav(tmp_path / "a.wav", np.ones(8 * BAR), np.ones(8 * BAR))
    b = wav(tmp_path / "b.wav", np.ones(8 * BAR), np.ones(8 * BAR))
    result = call(
        "audio.ab", a=a, b=b, startBar=1, endBar=9, segmentBars=2, fadeMs=100, outPath=str(tmp_path / "ab.wav"), **TEMPO
    )
    out = sf.read(result["path"], always_2d=True)[0][:, 0]
    switch = 4 * RATE
    assert out[switch - 40] == pytest.approx(
        np.cos(np.pi / 2 * (360 + 0.5) / 800) + np.sin(np.pi / 2 * (360 + 0.5) / 800), rel=1e-5
    )
    assert out[RATE : 3 * RATE] == pytest.approx(1.0)
    assert abs(out[0]) < 0.01


def test_ab_segment_gain_matches_each_segment(tmp_path):
    a, b = pair(tmp_path, steps=[-12, -12, -12, -12, -18, -18, -18, -18])
    result = call(
        "audio.ab",
        a=a,
        b=b,
        startBar=1,
        endBar=9,
        segmentBars=2,
        gain="segment",
        outPath=str(tmp_path / "ab.wav"),
        **TEMPO,
    )
    assert [s["gainDb"] for s in result["segments"] if s["label"] == "B"] == pytest.approx([6.0, 12.0], abs=0.05)


def test_ab_blind_hides_the_mapping_but_the_manifest_keeps_it(tmp_path):
    a, b = pair(tmp_path)
    firsts = set()
    for seed in range(8):
        out = tmp_path / f"ab{seed}.wav"
        result = call(
            "audio.ab",
            a=a,
            b=b,
            startSeconds=0,
            endSeconds=16,
            segmentSeconds=4,
            blind=True,
            seed=seed,
            outPath=str(out),
            **TEMPO,
        )
        text = json.dumps(result)
        assert a not in text
        assert b not in text
        assert "gainDb" not in text
        assert [s["label"] for s in result["segments"]] == ["X", "Y", "X", "Y"]
        manifest = json.loads(out.with_suffix(".json").read_text(encoding="utf-8"))
        assert set(manifest["labels"]) == {"X", "Y"}
        assert manifest["segments"][0]["file"] == manifest["labels"]["X"]
        firsts.add(manifest["labels"]["X"])
    assert firsts == {a, b}


def test_ab_refuses_what_it_cannot_match(tmp_path):
    a, b = pair(tmp_path)
    silent = wav(tmp_path / "s.wav", np.zeros(8 * BAR), np.zeros(8 * BAR))
    with pytest.raises(BridgeError, match="loudness"):
        call(
            "audio.ab", a=a, b=silent, startSeconds=0, endSeconds=16, segmentSeconds=4, outPath=str(tmp_path / "x.wav")
        )
    with pytest.raises(BridgeError, match="inside both files"):
        call("audio.ab", a=a, b=b, startSeconds=0, endSeconds=99, segmentSeconds=4, outPath=str(tmp_path / "x.wav"))
    with pytest.raises(BridgeError, match="two segments"):
        call("audio.ab", a=a, b=b, startSeconds=0, endSeconds=3, segmentSeconds=4, outPath=str(tmp_path / "x.wav"))

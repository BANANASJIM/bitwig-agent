"""audio.excerpt and audio.ab on synthetic signals with known bars and gains (no Bitwig)."""

import errno
import json
import os
import shutil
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
    assert data[399, 0] / tone(2, -6, rate=RATE)[399] == pytest.approx(399.5 / 800)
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
        "audio.ab",
        a=a,
        b=b,
        startBar=1,
        endBar=9,
        segmentBars=2,
        fadeMs=100,
        crossfade="equal_power",
        outPath=str(tmp_path / "ab.wav"),
        **TEMPO,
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
    with pytest.raises(BridgeError, match="must lie inside"):
        call("audio.ab", a=a, b=b, startSeconds=0, endSeconds=99, segmentSeconds=4, outPath=str(tmp_path / "x.wav"))
    with pytest.raises(BridgeError, match="two segments"):
        call("audio.ab", a=a, b=b, startSeconds=0, endSeconds=3, segmentSeconds=4, outPath=str(tmp_path / "x.wav"))


HI = 48000


def hi_wav(path, samples, rate=HI):
    sf.write(path, np.stack([samples, samples], axis=1), rate, subtype="FLOAT")
    return str(path)


def frames_of(result):
    return [r["sourceStartFrame"] for r in result["segments"]] + [result["segments"][-1]["sourceEndFrame"]]


def test_segment_edges_come_from_the_unrounded_start(tmp_path):
    both = hi_wav(tmp_path / "a.wav", tone(19, rate=HI))
    result = call("audio.ab", a=both, b=both, bpm=174, startBar=6, endBar=14, outPath=str(tmp_path / "ab.wav"))
    assert frames_of(result) == [331034, 595862, 860690]
    changes = {"tempoChanges": [[0, 174], [32, 126]], "offsetBeats": -1}
    result = call("audio.ab", a=both, b=both, startBar=4, endBar=12, outPath=str(tmp_path / "ab2.wav"), **changes)
    assert frames_of(result) == [215172, 480000, 820493]


def test_the_range_is_checked_in_frames_like_the_slice(tmp_path):
    sine = tone(12, rate=HI)
    exact = hi_wav(tmp_path / "e.wav", sine[:529655])
    short = hi_wav(tmp_path / "s.wav", sine[:529654])
    args = {"bpm": 174, "startBar": 1, "endBar": 9, "outPath": str(tmp_path / "ab.wav")}
    assert call("audio.ab", a=exact, b=exact, **args)["frames"] == 529655
    with pytest.raises(BridgeError, match="must lie inside"):
        call("audio.ab", a=short, b=exact, **args)


def test_a_short_tail_is_refused_with_gain_segment_and_null_with_fixed(tmp_path):
    both = hi_wav(tmp_path / "a.wav", tone(3, rate=HI))
    args = {
        "a": both,
        "b": both,
        "startSeconds": 0,
        "endSeconds": 2.05,
        "segmentSeconds": 1,
        "outPath": str(tmp_path / "x.wav"),
    }
    result = call("audio.ab", **args)
    assert result["segments"][-1]["lufs"] is None
    with pytest.raises(BridgeError, match="segment 3 of a"):
        call("audio.ab", gain="segment", overwrite=True, **args)


def test_a_silent_segment_gives_the_same_outcome_for_every_blind_seed(tmp_path):
    a = hi_wav(tmp_path / "a.wav", tone(4, rate=HI))
    quiet = tone(4, rate=HI)
    quiet[HI : 2 * HI] = 0
    b = hi_wav(tmp_path / "b.wav", quiet)
    nulls = 0
    for seed in range(6):
        result = call(
            "audio.ab",
            a=a,
            b=b,
            startSeconds=0,
            endSeconds=4,
            segmentSeconds=1,
            blind=True,
            seed=seed,
            outPath=str(tmp_path / f"{seed}.wav"),
        )
        assert result["outcome"] == "applied"
        manifest = json.loads((tmp_path / f"{seed}.json").read_text(encoding="utf-8"))
        nulls += sum(row["lufs"] is None for row in manifest["segments"])
    assert nulls > 0


def test_existing_files_survive_and_a_failed_manifest_leaves_no_wav(tmp_path):
    a, b = pair(tmp_path)
    (tmp_path / ".out.wav.part").write_text("keep", encoding="utf-8")
    (tmp_path / "out.json").write_text("old", encoding="utf-8")
    args = {"a": a, "b": b, "startSeconds": 0, "endSeconds": 16, "segmentSeconds": 4}
    with pytest.raises(BridgeError):
        call("audio.ab", outPath=str(tmp_path / "out.wav"), **args)
    assert (tmp_path / "out.json").read_text(encoding="utf-8") == "old"
    assert not (tmp_path / "out.wav").exists()
    (tmp_path / "out.json").unlink()
    call("audio.ab", outPath=str(tmp_path / "out.wav"), **args)
    assert (tmp_path / ".out.wav.part").read_text(encoding="utf-8") == "keep"
    (tmp_path / "bad.json").mkdir()
    with pytest.raises(BridgeError):
        call("audio.ab", outPath=str(tmp_path / "bad.wav"), overwrite=True, **args)
    assert not (tmp_path / "bad.wav").exists()
    assert sorted(p.name for p in tmp_path.iterdir() if p.name.endswith(".part")) == [".out.wav.part"]


def test_linear_crossfade_of_identical_files_is_the_file_and_equal_power_lifts_it(tmp_path):
    sine = tone(4, db=-2, rate=HI)
    both = hi_wav(tmp_path / "a.wav", sine)
    args = {"a": both, "b": both, "startSeconds": 0, "endSeconds": 4, "segmentSeconds": 1}
    linear = call("audio.ab", outPath=str(tmp_path / "l.wav"), **args)
    assert np.allclose(sf.read(linear["path"])[0][960:-960, 0], sine[960:-960], atol=1e-6)
    assert linear["warnings"] == []
    lifted = call("audio.ab", crossfade="equal_power", outPath=str(tmp_path / "e.wav"), **args)
    assert lifted["peakDbfs"] > 0
    assert "above full scale" in lifted["warnings"][0]


def test_tiny_segments_fail_fast(tmp_path):
    a, b = pair(tmp_path)
    with pytest.raises(BridgeError, match="at least fadeMs"):
        call(
            "audio.ab",
            a=a,
            b=b,
            startBar=1,
            endBar=9,
            segmentBars=1e-8,
            fadeMs=0,
            outPath=str(tmp_path / "x.wav"),
            **TEMPO,
        )


def test_a_wav_with_a_pcm_subtype_fails_the_check(tmp_path):
    path = tmp_path / "x.wav"
    sf.write(path, np.zeros((100, 1)), RATE, subtype="PCM_32")
    problem = listen.check_wav(path, 100, 1, RATE)
    assert problem
    assert "PCM_32" in problem


def pulses(tmp_path, delay):
    burst = np.zeros(3 * HI)
    burst[HI + HI // 4 : 2 * HI + HI // 4] = tone(1, rate=HI)
    shifted = np.roll(burst, delay)
    return hi_wav(tmp_path / "a.wav", burst), hi_wav(tmp_path / "b.wav", shifted)


def test_replay_plays_each_segment_from_a_then_b_and_offsets_align_the_onsets(tmp_path):
    a, b = pulses(tmp_path, 24000)
    result = call(
        "audio.ab",
        a=a,
        b=b,
        startSeconds=0,
        endSeconds=2,
        segmentSeconds=1,
        mode="replay",
        bOffsetSeconds=0.5,
        fadeMs=0,
        outPath=str(tmp_path / "r.wav"),
    )
    rows = result["segments"]
    assert [r["label"] for r in rows] == ["A", "B", "A", "B"]
    assert [(r["outStartFrame"], r["outEndFrame"]) for r in rows] == [
        (0, HI),
        (HI, 2 * HI),
        (2 * HI, 3 * HI),
        (3 * HI, 4 * HI),
    ]
    assert rows[2]["sourceStartFrame"] + 0 == rows[3]["sourceStartFrame"] - 24000
    out = sf.read(result["path"])[0][:, 0]
    onsets = [int(np.argmax(np.abs(out[r["outStartFrame"] : r["outEndFrame"]]) > 0.01)) for r in rows[2:]]
    assert onsets[0] == onsets[1]
    assert abs(onsets[0] - HI // 4) <= 2


def test_replay_without_offset_shows_the_delay(tmp_path):
    a, b = pulses(tmp_path, 24000)
    result = call(
        "audio.ab",
        a=a,
        b=b,
        startSeconds=0,
        endSeconds=2,
        segmentSeconds=1,
        mode="replay",
        fadeMs=0,
        outPath=str(tmp_path / "r.wav"),
    )
    out = sf.read(result["path"])[0][:, 0]
    rows = result["segments"]
    onsets = [int(np.argmax(np.abs(out[r["outStartFrame"] : r["outEndFrame"]]) > 0.01)) for r in rows[2:]]
    assert onsets[1] - onsets[0] == 24000


def test_ab_unlinks_staged_wav_when_manifest_staging_fails(tmp_path, monkeypatch):
    a, b = pair(tmp_path)
    real_stage = listen._stage

    def fail_manifest(path, write):
        if path.suffix == ".json":
            raise OSError("disk full")
        return real_stage(path, write)

    monkeypatch.setattr(listen, "_stage", fail_manifest)
    out = tmp_path / "fail.wav"
    with pytest.raises(OSError, match="disk full"):
        call("audio.ab", a=a, b=b, startSeconds=0, endSeconds=16, segmentSeconds=4, outPath=str(out))
    assert not out.exists()
    assert not out.with_suffix(".json").exists()
    assert [p.name for p in tmp_path.iterdir() if p.name.endswith(".part")] == []


def _fail_link(monkeypatch, code, message):
    def broken(src, dst):
        raise OSError(code, message, src, None, dst)

    monkeypatch.setattr(os, "link", broken)


def test_place_falls_back_to_exclusive_copy_when_hard_links_are_unsupported(tmp_path, monkeypatch):
    _fail_link(monkeypatch, errno.ENOTSUP, "Operation not supported")
    staged, target = tmp_path / ".out.wav.part", tmp_path / "out.wav"
    staged.write_bytes(b"RIFFdata")
    listen._place(staged, target, overwrite=False)
    assert target.read_bytes() == b"RIFFdata"
    assert not staged.exists()

    result = call(
        "audio.excerpt",
        path=burst_file(tmp_path / "in.wav"),
        startSeconds=4,
        endSeconds=6,
        outPath=str(tmp_path / "ex.wav"),
    )
    assert listen.check_wav(Path(result["path"]), BAR, 2, RATE) is None


def test_place_fallback_refuses_existing_target_and_keeps_it_intact(tmp_path, monkeypatch):
    _fail_link(monkeypatch, errno.ENOTSUP, "Operation not supported")
    staged, target = tmp_path / ".out.wav.part", tmp_path / "out.wav"
    staged.write_bytes(b"new-bytes")
    target.write_bytes(b"existing-bytes")
    with pytest.raises(BridgeError) as error:
        listen._place(staged, target, overwrite=False)
    assert error.value.error["reason"] == "target_exists"
    assert target.read_bytes() == b"existing-bytes"
    assert not staged.exists()


def test_place_fallback_unlinks_partial_target_and_staged_on_copy_failure(tmp_path, monkeypatch):
    _fail_link(monkeypatch, errno.ENOTSUP, "Operation not supported")

    def fail_copy(src, dst):
        dst.write(b"partial")
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(shutil, "copyfileobj", fail_copy)
    staged, target = tmp_path / ".out.wav.part", tmp_path / "out.wav"
    staged.write_bytes(b"full-bytes")
    with pytest.raises(OSError, match="No space left on device"):
        listen._place(staged, target, overwrite=False)
    assert not target.exists()
    assert not staged.exists()


def test_place_propagates_unrelated_link_oserror(tmp_path, monkeypatch):
    _fail_link(monkeypatch, errno.EACCES, "Permission denied")
    staged, target = tmp_path / ".out.wav.part", tmp_path / "out.wav"
    staged.write_bytes(b"bytes")
    with pytest.raises(OSError, match="Permission denied"):
        listen._place(staged, target, overwrite=False)
    assert not target.exists()
    assert not staged.exists()

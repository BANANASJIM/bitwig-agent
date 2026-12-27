"""audio.analyze channel selection and span/section slicing, on synthetic signals and (when present) a real mix."""

import json

import numpy as np
import pytest
import soundfile as sf
from audio_support import BPM, RATE, run, steps, tone, write
from pydantic import ValidationError
from reference_libraries import reference

from bitwig_agent.audio import analysis
from bitwig_agent.errors import BridgeError
from bitwig_agent.protocol import validate_call


@pytest.mark.parametrize(
    ("channel", "peak"),
    [(None, -12.04), ("mid", -12.04), ("left", -6.02), ("right", None), ("side", -12.04)],
)
def test_channel_picks_left_right_mid_or_side(tmp_path, channel, peak):
    x = tone(1)
    path = write(tmp_path / "a.wav", x, np.zeros_like(x))
    out = run(path, mode="level", **({"channel": channel} if channel else {}))
    assert out["analyzedChannel"] == (channel or "mid")
    assert out["peakDb"] == (None if peak is None else pytest.approx(peak, abs=0.05))


def test_a_mono_file_is_its_own_left_right_and_mid_and_has_no_side(tmp_path):
    path = write(tmp_path / "m.wav", tone(1))
    for channel in ("left", "right", "mid"):
        assert run(path, mode="level", channel=channel)["peakDb"] == pytest.approx(-6.02, abs=0.05)
    assert run(path, mode="level", channel="side")["peak"] == 0


def test_loudness_reads_every_channel_unless_a_channel_is_named(tmp_path):
    x = tone(4, db=-20)
    path = write(tmp_path / "s.wav", x, x)
    whole = run(path, mode="loudness")
    assert (whole["analyzedChannel"], whole["channelLayout"]) == ("all", "stereo")
    assert whole["integratedLufs"] == pytest.approx(-20.0, abs=0.05)
    mid = run(path, mode="loudness", channel="mid")
    assert (mid["analyzedChannel"], mid["channelLayout"]) == ("mid", "mono")
    assert mid["integratedLufs"] == pytest.approx(-23.01, abs=0.05)  # one front channel: 3 dB under two speakers


def test_sections_in_beats_give_one_result_each_with_their_bounds(tmp_path):
    path = write(tmp_path / "s.wav", *[steps(-30, -20, -10)] * 2)
    sections = [{"name": "quiet", "startBeat": 0, "endBeat": 4}, {"name": "loud", "startBeat": 8, "endBeat": 12}]
    out = run(path, mode="loudness", bpm=BPM, sections=sections)
    quiet, loud = out["sections"]
    bounds = {"name": "quiet", "startBeat": 0, "endBeat": 4, "startSeconds": 0.0, "endSeconds": 2.0}
    assert {k: quiet[k] for k in bounds} == bounds
    assert (loud["startSeconds"], loud["endSeconds"]) == (4.0, 6.0)
    assert quiet["integratedLufs"] == pytest.approx(-30.0, abs=0.05)
    assert loud["integratedLufs"] == pytest.approx(-10.0, abs=0.05)
    assert "limits" in out  # shared fields are stated once
    assert "limits" not in quiet
    assert out["channelLayout"] == "stereo"
    assert "channelLayout" not in loud
    assert out["provenance"]["metric"] == "audio.loudness"
    assert out["units"]["integratedLufs"] == "LUFS"


def test_offset_beats_is_the_beat_at_the_first_sample(tmp_path):
    path = write(tmp_path / "o.wav", steps(-30, -20, -10))
    out = run(path, mode="level", bpm=BPM, offsetBeats=-4, startBeat=0, endBeat=4)  # one bar of lead-in
    assert (out["startSeconds"], out["endSeconds"], out["startBeat"]) == (2.0, 4.0, 0)
    assert out["rmsDb"] == pytest.approx(-23.01, abs=0.05)
    assert out["windows"][0]["t"] == 2.0


def test_bars_give_the_loudness_of_every_full_bar_on_the_beat_grid(tmp_path):
    x = np.concatenate([steps(-30, -20, -10), tone(0.5, -10)])  # half a bar left over at the end
    path = write(tmp_path / "b.wav", x, x)
    out = run(path, mode="loudness", bpm=BPM, bars=True, offsetBeats=8)  # the file starts on bar 3
    assert [(b["bar"], b["startBeat"], b["endBeat"]) for b in out["bars"]] == [(3, 8, 12), (4, 12, 16), (5, 16, 20)]
    assert [b["integratedLufs"] for b in out["bars"]] == pytest.approx([-30, -20, -10], abs=0.05)
    assert any("restarts at the bar start" in line for line in out["limits"])
    three = run(path, mode="loudness", bpm=BPM, bars=True, beatsPerBar=3, offsetBeats=8)["bars"]
    assert [(b["bar"], b["startBeat"]) for b in three] == [(4, 9), (5, 12), (6, 15), (7, 18)]  # bar 1 at beat 0


def test_bars_are_cut_per_section_and_only_full_bars_count(tmp_path):
    x = steps(-30, -20, -10)
    path = write(tmp_path / "b.wav", x, x)
    sections = [{"name": "a", "startBeat": 2, "endBeat": 12}]  # bar 1 is only half inside
    (row,) = run(path, mode="loudness", bpm=BPM, bars=True, sections=sections)["sections"]
    assert [b["bar"] for b in row["bars"]] == [2, 3]


def test_bar_loudness_agrees_with_pyloudnorm(tmp_path):
    rng = np.random.default_rng(3)
    x = rng.normal(0, 0.1, 6 * RATE) * np.repeat([0.3, 1.0, 0.6], 2 * RATE)
    path = write(tmp_path / "n.wav", x, 0.7 * x)
    rows = run(path, mode="loudness", bpm=BPM, bars=True)["bars"]
    meter = reference("pyloudnorm").Meter(RATE)
    data = np.stack([x, 0.7 * x], axis=1)
    expected = [meter.integrated_loudness(data[i * 2 * RATE : (i + 1) * 2 * RATE]) for i in range(3)]
    assert [b["integratedLufs"] for b in rows] == pytest.approx(expected, abs=0.1)


def test_a_seconds_span_reports_its_bounds_and_clamps_an_end_past_the_file(tmp_path):
    path = write(tmp_path / "c.wav", steps(-30, -20))
    out = run(path, mode="level", startSeconds=2, endSeconds=9)
    assert (out["startSeconds"], out["endSeconds"], out["endClamped"]) == (2.0, 4.0, True)
    assert out["rmsDb"] == pytest.approx(-23.01, abs=0.05)
    inside = run(path, mode="level", startSeconds=0.5, endSeconds=1.5)
    assert "endClamped" not in inside


def test_every_mode_honours_the_span(tmp_path):
    clicks = np.zeros(4 * RATE)
    for start in range(int(0.1 * RATE), len(clicks), RATE // 2):
        clicks[start : start + 2400] = 0.8 * np.exp(-np.arange(2400) / 400) * np.sin(np.arange(2400) * 0.13)
    path = write(tmp_path / "k.wav", clicks, clicks)
    onsets = run(path, mode="onsets", startSeconds=1, endSeconds=2)["onsets"]
    assert onsets
    assert all(1 <= t < 2 for t in onsets)
    pitch = run(path, mode="mono_pitch", startSeconds=1, endSeconds=3)
    assert pitch["notes"]
    assert all(1 <= n["t"] < 3 for n in pitch["notes"])
    probe = run(path, mode="probe", startSeconds=1, endSeconds=1.5)
    assert (probe["startSeconds"], probe["count"]) == (1.0, 50)
    bands = run(path, mode="bands", startSeconds=1, endSeconds=3, windowSeconds=1.0)
    assert [w["t"] for w in bands["windows"]] == [1.0, 2.0]


def test_bands_correlation_is_over_the_span(tmp_path):
    x = tone(4)
    right = np.concatenate([x[: 2 * RATE], -x[2 * RATE :]])
    path = write(tmp_path / "p.wav", x, right)
    sections = [
        {"name": "same", "startSeconds": 0, "endSeconds": 2},
        {"name": "flipped", "startSeconds": 2, "endSeconds": 4},
    ]
    same, flipped = run(path, mode="bands", sections=sections)["sections"]
    assert (same["stereoCorrelation"], flipped["stereoCorrelation"]) == (1.0, -1.0)


def test_reference_compares_the_same_span_and_channel(tmp_path):
    path = write(tmp_path / "a.wav", steps(-30, -20), np.zeros(4 * RATE))
    ref = write(tmp_path / "r.wav", steps(-36, -26), np.zeros(4 * RATE))
    out = run(path, mode="level", startSeconds=2, windowSeconds=1.0, reference=str(ref), channel="left")
    assert [w["deltaDb"] for w in out["windows"]] == pytest.approx([6.0, 6.0], abs=0.05)


def test_window_bounds_stay_on_the_exact_grid():
    seconds = 60 / 155 * 4  # a bar at 155 bpm is not a whole number of samples
    bounds = analysis.window_bounds(100 * 74322 + 10, RATE, seconds)
    assert bounds[99][0] == round(99 * seconds * RATE)  # no drift after 99 bars
    assert bounds[-1] == (bounds[-2][1], 100 * 74322 + 10)


@pytest.mark.parametrize(
    ("args", "message"),
    [
        ({"startBeat": 0}, "need bpm"),
        ({"bpm": 120, "offsetBeats": 2}, None),
        ({"offsetBeats": 2}, "need bpm"),
        ({"sections": [{"name": "a", "startBeat": 0, "endBeat": 4}]}, "need bpm"),
        ({"startSeconds": 1, "skipSeconds": 1}, "replace skipSeconds"),
        ({"sections": [{"name": "a", "startSeconds": 0, "endSeconds": 1}], "startSeconds": 1}, "sections replaces"),
        ({"bpm": 120, "startBeat": 0, "startSeconds": 1}, "not both"),
        ({"startSeconds": 2, "endSeconds": 1}, "must be after"),
        ({"sections": [{"name": "a", "startSeconds": 0}]}, "needs a start"),
        ({"sections": [{"name": "a", "startSeconds": 1, "endSeconds": 1}]}, "must be after"),
        ({"bars": True}, "apply to mode=loudness"),
        ({"bars": True, "mode": "loudness"}, "need bpm"),
        ({"beatsPerBar": 3, "mode": "loudness", "bpm": 120}, None),
    ],
)
def test_span_arguments_are_validated(tmp_path, args, message):
    call = {"path": str(tmp_path / "a.wav"), "mode": "level", **args}
    if message is None:
        validate_call("audio.analyze", call)
        return
    with pytest.raises(ValidationError, match=message):
        validate_call("audio.analyze", call)


def test_spectrogram_takes_one_span_not_sections(tmp_path):
    call = {"path": str(tmp_path / "a.wav"), "mode": "bands", "spectrogramPath": str(tmp_path / "s.png")}
    validate_call("audio.analyze", {**call, "startSeconds": 1})
    with pytest.raises(ValidationError, match="sections replaces"):
        validate_call("audio.analyze", {**call, "sections": [{"name": "a", "startSeconds": 0, "endSeconds": 1}]})


@pytest.mark.parametrize(
    ("args", "message"),
    [
        ({"startSeconds": 5}, r"the span \(5-2\) lies outside the input \(0-2 seconds\)"),
        ({"skipSeconds": 2}, "lies outside the input"),
        ({"bpm": BPM, "startBeat": 2, "endSeconds": 0.5}, "is empty"),
        ({"sections": [{"name": "late", "startSeconds": 3, "endSeconds": 4}]}, "section 'late' .* lies outside"),
        ({"startSeconds": 1, "endSeconds": 1.000001}, "shorter than one sample"),
    ],
)
def test_spans_outside_the_file_or_empty_are_refused(tmp_path, args, message):
    path = write(tmp_path / "a.wav", tone(2))
    with pytest.raises(BridgeError, match=message):
        run(path, mode="level", **args)


def test_spans_past_either_end_of_the_file_are_clamped_and_say_so(tmp_path):
    path = write(tmp_path / "a.wav", tone(2))
    early = run(path, mode="level", bpm=BPM, offsetBeats=4, startBeat=0, endSeconds=1)
    assert (early["startClamped"], early["startSeconds"], early["endSeconds"]) == (True, 0, 1)
    rows = run(path, mode="level", sections=[{"name": "a", "startSeconds": 1, "endSeconds": 9}])["sections"]
    assert (rows[0]["endClamped"], rows[0]["endSeconds"], "startClamped" in rows[0]) == (True, 2, False)


MODES = (
    "level",
    "onsets",
    "mono_pitch",
    "probe",
    "loudness",
    "bands",
    "stereo",
    "pump",
    "dynamics",
    "spectrum",
    "key_fit",
)
SILENT_NULLS = {
    "loudness": ("integratedLufs", "momentaryMaxLufs", "shortTermMaxLufs", "loudnessRangeLu", "truePeakDbtp"),
    "dynamics": ("integratedLufs", "shortTermMaxLufs", "truePeakDbtp", "plrLu", "psrLu", "rmsDbfs"),
}


def _strict_json(value):
    """The value as the wire carries it: a -inf, inf or NaN anywhere raises."""
    return json.loads(json.dumps(value, allow_nan=False))


@pytest.mark.parametrize("mode", MODES)
def test_a_silent_section_does_not_fail_the_call_and_reports_null_for_what_it_cannot_measure(tmp_path, mode):
    x = np.concatenate([tone(8), np.zeros(8 * RATE)])
    path = write(tmp_path / "gap.wav", x, x)
    sections = [{"name": "tone", "startBeat": 0, "endBeat": 16}, {"name": "gap", "startBeat": 16, "endBeat": 32}]
    out = _strict_json(run(path, mode=mode, bpm=BPM, sections=sections))
    sounding, gap = out["sections"]
    assert (sounding["name"], gap["name"]) == ("tone", "gap")
    for field in SILENT_NULLS.get(mode, ()):
        assert gap[field] is None
    if mode in SILENT_NULLS:
        assert "digital silence" in (gap.get("silenceNote") or gap.get("loudnessNote"))
        assert sounding["integratedLufs"] is not None


@pytest.mark.parametrize("mode", MODES)
def test_a_wholly_silent_file_is_valid_json_in_every_mode(tmp_path, mode):
    z = np.zeros(4 * RATE)
    path = write(tmp_path / "zero.wav", z, z)
    _strict_json(run(path, mode=mode, bpm=BPM))


def test_sections_include_whole_span_overall_summary(tmp_path):
    path = write(tmp_path / "ov.wav", *[steps(-24, -18, -12)] * 2)
    spans = [
        {"name": "first", "startSeconds": 0, "endSeconds": 2},
        {"name": "last", "startSeconds": 4, "endSeconds": 6},
    ]
    out = run(path, mode="loudness", bpm=BPM, sections=spans)
    whole = run(path, mode="loudness", bpm=BPM)
    assert out["overall"]["integratedLufs"] == whole["integratedLufs"]
    assert out["overall"]["truePeakDbtp"] == whole["truePeakDbtp"]
    assert "limits" not in out["overall"]
    assert "channelLayout" not in out["overall"]

    level_out = run(path, mode="level", sections=spans)
    level_whole = run(path, mode="level")
    assert level_out["overall"]["peakDb"] == level_whole["peakDb"]
    assert level_out["overall"]["rmsDb"] == level_whole["rmsDb"]

    pump_out = run(
        path,
        mode="pump",
        tempoChanges=[[0, 120], [8, 150]],
        sections=[{"name": "a", "startBeat": 0, "endBeat": 8}, {"name": "b", "startBeat": 8, "endBeat": 16}],
    )
    assert len(pump_out["sections"]) == 2
    assert "unavailable" in pump_out["overall"]


def test_audio_analyze_accepts_all_soundfile_extensions_and_decodes_aiff_and_ogg(tmp_path):
    for ext in (".wav", ".flac", ".ogg", ".opus", ".aiff", ".aif", ".mp3"):
        validate_call("audio.analyze", {"path": f"/tmp/sample{ext}", "mode": "level"})
    with pytest.raises(ValidationError):
        validate_call("audio.analyze", {"path": "/tmp/sample.m4a", "mode": "level"})

    x = tone(1, db=-6)
    data = np.stack([x, x], axis=1)
    for name, fmt, subtype in (("clip.aiff", "AIFF", "PCM_16"), ("clip.ogg", "OGG", "VORBIS")):
        p = tmp_path / name
        sf.write(p, data, RATE, format=fmt, subtype=subtype)
        out = run(p, mode="level")
        assert out["peakDb"] == pytest.approx(-6.0, abs=0.5)
        assert out["durationSeconds"] == pytest.approx(1.0, abs=0.05)

    corrupt = tmp_path / "broken.mp3"
    corrupt.write_bytes(b"not valid mp3 bytes")
    with pytest.raises(BridgeError, match="Cannot decode"):
        run(corrupt, mode="level")


def test_whole_file_analysis_preserves_final_sample_on_non_integer_second_length(tmp_path):
    frames = 48005  # (48005 / 48000) * 48000 = 48004.99999999999 -> int(...) previously truncated to 48004
    x = np.zeros(frames)
    x[-1] = 0.8
    path = write(tmp_path / "last_sample.wav", x, x)
    assert run(path, mode="level")["peak"] == pytest.approx(0.8, abs=1e-3)
    assert run(path, mode="level", endSeconds=5.0)["peak"] == pytest.approx(0.8, abs=1e-3)
    self_ref = run(path, mode="level", windowSeconds=2.0, reference=str(path))
    assert self_ref["windows"][0]["deltaDb"] == 0.0


def test_envelope_onsets_exclude_pre_skip_samples_and_stay_inside_span(tmp_path):
    # Pre-skip click at 6 ms (sample 288) lies in hop 1 [5 ms, 10 ms), before skipSeconds=0.007 (sample 336).
    pre_only = np.zeros(RATE)
    pre_only[int(0.006 * RATE)] = 0.9
    pre_path = write(tmp_path / "pre_only.wav", pre_only, pre_only)
    out = run(pre_path, mode="onsets", method="envelope", skipSeconds=0.007)
    assert out["silent"] is True
    assert out["peak"] == 0.0
    assert out["onsets"] == []

    # Pre-skip click + real burst at 100 ms: only the post-skip burst is detected, at >= skipSeconds.
    with_real = pre_only.copy()
    with_real[int(0.1 * RATE) : int(0.12 * RATE)] = 0.8
    real_path = write(tmp_path / "with_real.wav", with_real, with_real)
    out_real = run(real_path, mode="onsets", method="envelope", skipSeconds=0.007)
    assert out_real["count"] == 1
    assert all(t >= 0.007 for t in out_real["onsets"])
    assert out_real["onsets"][0] == pytest.approx(0.1, abs=0.01)

    # Burst at 8 ms (same 5 ms grid hop as 5 ms, after skipSeconds=0.007): timestamp must not precede skipSeconds.
    post_click = np.zeros(RATE)
    post_click[int(0.008 * RATE) : int(0.02 * RATE)] = 0.8
    post_path = write(tmp_path / "post_click.wav", post_click, post_click)
    out_post = run(post_path, mode="onsets", method="envelope", skipSeconds=0.007)
    assert out_post["count"] == 1
    assert out_post["onsets"][0] >= 0.007

    # Fractional sub-0.1 ms skipSeconds (0.00701) never rounds emitted onset below skipSeconds.
    out_frac = run(post_path, mode="onsets", method="envelope", skipSeconds=0.00701)
    assert out_frac["count"] == 1
    assert out_frac["onsets"][0] >= 0.00701

    # Continuous tone already active before skipSeconds does not emit a false boundary onset.
    steady = write(tmp_path / "steady.wav", tone(1), tone(1))
    assert run(steady, mode="onsets", method="envelope", skipSeconds=0.007)["onsets"] == []

    # Very short body (< 1 hop) with signal returns empty onsets without falsely marking silent.
    tiny = np.full(100, 0.5)
    assert analysis.onsets(tiny, RATE, 0.15, 0.0) == ([], {"silent": False, "peak": 0.5})


def test_level_reference_comparison_nulls_incomplete_trailing_windows(tmp_path):
    target = write(tmp_path / "target.wav", tone(2.0, db=-12), tone(2.0, db=-12))
    short_ref = write(tmp_path / "ref_short.wav", tone(1.2, db=-18), tone(1.2, db=-18))
    out = run(target, mode="level", windowSeconds=1.0, reference=str(short_ref))
    assert len(out["windows"]) == 2
    assert out["windows"][0]["referenceRmsDb"] is not None
    assert out["windows"][0]["deltaDb"] == pytest.approx(6.0, abs=0.05)
    assert out["windows"][1]["referenceRmsDb"] is None
    assert out["windows"][1]["deltaDb"] is None
    assert out["summary"] == pytest.approx({"meanDeltaDb": 6.0, "minDeltaDb": 6.0, "maxDeltaDb": 6.0}, abs=0.05)

    # Cross-sample-rate matching partial trailing window (both 1.5s) is still compared, while a shorter ref is nulled.
    target_15 = write(tmp_path / "t15.wav", tone(1.5, db=-12), tone(1.5, db=-12))
    ref_44_15 = write(tmp_path / "r44_15.wav", tone(1.5, db=-18, rate=44100), tone(1.5, db=-18, rate=44100), rate=44100)
    matched = run(target_15, mode="level", windowSeconds=1.0, reference=str(ref_44_15))
    assert [w["deltaDb"] for w in matched["windows"]] == pytest.approx([6.0, 6.0], abs=0.05)

    ref_44_12 = write(tmp_path / "r44_12.wav", tone(1.2, db=-18, rate=44100), tone(1.2, db=-18, rate=44100), rate=44100)
    partial = run(target, mode="level", windowSeconds=1.0, reference=str(ref_44_12))
    assert partial["windows"][0]["deltaDb"] == pytest.approx(6.0, abs=0.05)
    assert partial["windows"][1]["referenceRmsDb"] is None
    assert partial["windows"][1]["deltaDb"] is None


def test_short_spectral_windows_preserve_overall_chroma(tmp_path):
    x = tone(1.0, db=-6, hz=440)
    path = write(tmp_path / "short_win.wav", x, x)
    out = run(path, mode="bands", key="A:aeolian", windowSeconds=0.5)
    assert len(out["windows"]) == 2
    assert all(w["chroma"]["inKeyShare"] is None for w in out["windows"])
    assert out["chroma"]["inKeyShare"] == 1.0
    assert out["chroma"]["topPitchClasses"][0] == {"name": "A", "share": 1.0}


def test_close_custom_bands_have_unique_keys_and_duplicate_bands_are_rejected(tmp_path):
    x = tone(1.0, db=-6, hz=1050)
    path = write(tmp_path / "bands.wav", x, x)
    close = [[1000.001, 1124.999], [1000.002, 1125.001]]
    out = run(path, mode="bands", windowSeconds=1.0, bands=close)
    assert list(out["bandEdgesHz"]) == ["1000.001-1124.999", "1000.002-1125.001"]
    assert list(out["windows"][0]["bandsDb"]) == ["1000.001-1124.999", "1000.002-1125.001"]

    with pytest.raises(BridgeError, match="duplicate frequency band") as exc:
        run(path, mode="bands", windowSeconds=1.0, bands=[[100, 500], [100.0, 500.0]])
    assert exc.value.error["reason"] == "invalid_params"

    with pytest.raises(analysis.WavError, match="duplicate frequency band"):
        analysis.bands(x, RATE, 1.0, None, 0.0, (("dup", 100.0, 500.0), ("dup", 500.0, 1000.0)))


def test_level_silence_ratio_uses_unrounded_window_rms(tmp_path):
    quiet = np.full(RATE, 0.00099)
    path = write(tmp_path / "near_quiet.wav", quiet, quiet)
    out = run(path, mode="level", windowSeconds=0.5)
    assert out["rms"] == 0.001
    assert out["silenceRatio"] == 1.0


def test_envelope_onsets_include_trailing_partial_hop(tmp_path):
    x = np.zeros(RATE)
    x[int(0.999 * RATE)] = 0.9
    path = write(tmp_path / "trailing_click.wav", x, x)
    out = run(path, mode="onsets", method="envelope", skipSeconds=0.007)
    assert out["silent"] is False
    assert out["peak"] == pytest.approx(0.9, abs=1e-3)
    assert out["count"] == 1
    assert 0.99 <= out["onsets"][0] < 1.0


def test_whole_span_chroma_preserves_trailing_pitched_content_beyond_max_block(tmp_path):
    x = np.zeros(17 * RATE)
    tail = tone(0.5, db=-6, hz=440)
    x[int(16.5 * RATE) : int(16.5 * RATE) + len(tail)] = tail
    path = write(tmp_path / "trailing_tone_17s.wav", x, x)
    out = run(path, mode="bands", key="A:aeolian", windowSeconds=1.0)
    assert out["windows"][-1]["chroma"]["topPitchClasses"][0]["name"] == "A"
    assert out["chroma"]["inKeyShare"] > 0.9
    assert out["chroma"]["topPitchClasses"][0]["name"] == "A"
    assert out["chroma"]["topPitchClasses"][0]["share"] > 0.9


def test_whole_span_chroma_floor_stays_duration_invariant_across_blocks(tmp_path):
    carrier = tone(34.0, db=-6, hz=3000)
    quiet_a = tone(34.0, db=-69, hz=440)
    mix = carrier + quiet_a
    path = write(tmp_path / "below_floor_34s.wav", mix, mix)
    out = run(path, mode="bands", key="A:aeolian", windowSeconds=2.0)
    assert all(w["chroma"]["inKeyShare"] is None and w["chroma"]["topPitchClasses"] == [] for w in out["windows"])
    assert out["chroma"]["inKeyShare"] is None
    assert out["chroma"]["topPitchClasses"] == []

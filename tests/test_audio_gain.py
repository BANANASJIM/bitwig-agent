from __future__ import annotations

import os
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from bitwig_agent.audio import gain
from bitwig_agent.presets_audition import deliver

RATE = 48000


def _write_source(path: Path, seconds: float = 0.2) -> Path:
    frames = round(seconds * RATE)
    t = np.arange(frames, dtype=np.float64) / RATE
    wave = 0.5 * np.sin(2 * np.pi * 440.0 * t)
    sf.write(path, np.stack([wave, wave], axis=1), RATE, format="WAV", subtype="PCM_24")
    return path


def test_attenuate_writes_flac_and_wav_formats_with_expected_scaling(tmp_path):
    src = _write_source(tmp_path / "src.wav")
    flac_out = tmp_path / "out.flac"
    wav_out = tmp_path / "out.wav"
    gain.attenuate(src, -6.0, flac_out)
    gain.attenuate(src, -6.0, wav_out)

    assert sf.info(flac_out).format == "FLAC"
    assert sf.info(flac_out).subtype == "PCM_24"
    assert sf.info(wav_out).format == "WAV"
    assert sf.info(wav_out).subtype == "PCM_24"

    orig, _ = sf.read(src, always_2d=True)
    scaled, _ = sf.read(wav_out, always_2d=True)
    assert float(np.abs(scaled).max()) == pytest.approx(float(np.abs(orig).max()) * 10 ** (-6.0 / 20), rel=1e-3)


def test_trim_writes_exact_length_and_full_copy_when_none(tmp_path):
    src = _write_source(tmp_path / "src.wav", seconds=0.2)
    short_wav = tmp_path / "short.wav"
    full_flac = tmp_path / "full.flac"
    gain.trim(src, 0.05, short_wav)
    gain.trim(src, None, full_flac)

    assert sf.info(short_wav).format == "WAV"
    assert sf.info(short_wav).frames == round(0.05 * RATE)
    assert sf.info(full_flac).format == "FLAC"
    assert sf.info(full_flac).frames == round(0.2 * RATE)


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf"), True, False])
def test_attenuate_rejects_non_finite_gain(tmp_path, bad):
    src = _write_source(tmp_path / "src.wav")
    with pytest.raises(ValueError, match="finite"):
        gain.attenuate(src, bad, tmp_path / "out.flac")


@pytest.mark.parametrize("bad", [0, 0.0, -0.5, float("nan"), float("inf"), float("-inf"), True, False])
def test_trim_rejects_non_positive_or_non_finite_seconds(tmp_path, bad):
    src = _write_source(tmp_path / "src.wav")
    with pytest.raises(ValueError, match="positive"):
        gain.trim(src, bad, tmp_path / "out.flac")


def test_gain_rejects_unsupported_suffix_and_cleans_up_on_atomic_failure(tmp_path, monkeypatch):
    src = _write_source(tmp_path / "src.wav")
    with pytest.raises(ValueError, match="unsupported output format"):
        gain.attenuate(src, -3.0, tmp_path / "out.mp3")
    with pytest.raises(ValueError, match="unsupported output format"):
        gain.trim(src, 0.1, tmp_path / "out.txt")

    target = tmp_path / "existing.wav"
    target.write_bytes(b"keep")
    before = sorted(p.name for p in tmp_path.iterdir())
    monkeypatch.setattr(os, "replace", lambda _src, _dst: (_ for _ in ()).throw(OSError("replace failed")))
    with pytest.raises(OSError, match="replace failed"):
        gain.attenuate(src, -3.0, target)
    assert target.read_bytes() == b"keep"
    assert sorted(p.name for p in tmp_path.iterdir()) == before


def test_deliver_write_clamps_zero_file_seconds_to_one_frame(tmp_path):
    src = _write_source(tmp_path / "src.flac")
    row = {"index": 0, "label": 1, "fileSeconds": 0.0}
    deliver.write([row], {"0": src}, tmp_path, blind=False)
    assert sf.info(row["file"]).frames == 1

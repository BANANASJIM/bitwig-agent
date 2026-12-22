"""Offline audio loading and platform boundaries."""

import asyncio
import os
import subprocess
import sys

import pytest
from fakes import write_wav

from bitwig_agent.audio import offline
from bitwig_agent.errors import BridgeError


def test_ensure_windows_dll_path_prepends_library_bin_once(tmp_path, monkeypatch):
    monkeypatch.setattr(offline.sys, "prefix", str(tmp_path))
    monkeypatch.setenv("PATH", "existing")
    monkeypatch.setattr(offline.sys, "platform", "linux")
    offline.ensure_windows_dll_path()
    assert os.environ["PATH"] == "existing"

    monkeypatch.setattr(offline.sys, "platform", "win32")
    offline.ensure_windows_dll_path()
    assert os.environ["PATH"] == "existing"

    dll_dir = tmp_path / "Library" / "bin"
    dll_dir.mkdir(parents=True)
    offline.ensure_windows_dll_path()
    expected = f"{dll_dir}{os.pathsep}existing"
    assert os.environ["PATH"] == expected

    offline.ensure_windows_dll_path()
    assert os.environ["PATH"] == expected


def test_load_audio_module_reports_native_library_oserror_as_unsupported_platform(monkeypatch):
    def fail(_name):
        raise OSError("cannot load library 'libsndfile.dll': error 0x7e")

    monkeypatch.setattr(offline.importlib, "import_module", fail)
    with pytest.raises(BridgeError) as e:
        offline.load_audio_module("analysis")
    assert e.value.error["reason"] == "unsupported_platform"
    assert "libsndfile.dll" in e.value.error["message"]


def test_composed_audio_loads_only_the_selected_live_driver(tmp_path):
    path = tmp_path / "tone.wav"
    write_wav(path, [0.5] * 4800)
    script = """
import asyncio
import sys
from unittest.mock import patch

for name in ("pipewire", "coreaudio", "mac_app"):
    sys.modules[f"bitwig_agent.audio.{name}"] = None

from bitwig_agent.core import composed
from bitwig_agent.audio import live
from bitwig_agent.protocol import validate_call

args, timeout = validate_call("audio.analyze", {"path": sys.argv[1], "mode": "level"})
stats = asyncio.run(composed.run("audio.analyze", None, args, timeout))
assert stats["peak"] > 0.49

del sys.modules["bitwig_agent.audio.pipewire"]
with patch.object(live, "platform", "linux"), patch("shutil.which", return_value="fake"):
    assert asyncio.run(live.preflight()).prepare.__module__ == "bitwig_agent.audio.pipewire"

sys.modules["bitwig_agent.audio.pipewire"] = None
del sys.modules["bitwig_agent.audio"].pipewire
del sys.modules["bitwig_agent.audio.coreaudio"], sys.modules["bitwig_agent.audio.mac_app"]
with patch.object(live, "platform", "darwin"), patch("shutil.which", side_effect=AssertionError):
    assert asyncio.run(live.preflight()).prepare.__module__ == "bitwig_agent.audio.coreaudio"
"""
    subprocess.run([sys.executable, "-c", script, str(path)], check=True, timeout=60)


def test_offline_source_helpers_and_wav_error_translation(tmp_path):
    path = tmp_path / "tone.wav"
    write_wav(path, [0.5] * 4800)
    source = asyncio.run(offline.load_source(str(path)))
    stats = asyncio.run(offline.analyze_source(source, {"path": str(path), "mode": "level"}))
    assert stats["peak"] > 0.49

    with pytest.raises(BridgeError) as missing:
        offline.load_source_sync(str(tmp_path / "missing.wav"))
    assert missing.value.error["reason"] == "invalid_params"

    with pytest.raises(BridgeError) as bad_span:
        offline.analyze_source_sync(source, {"path": str(path), "mode": "level", "startSeconds": 10.0})
    assert bad_span.value.error["reason"] == "invalid_params"

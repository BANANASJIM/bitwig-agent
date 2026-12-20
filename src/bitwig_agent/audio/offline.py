"""Load the optional audio dependencies on demand and analyze local files."""

from __future__ import annotations

import asyncio
import importlib
import os
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

from bitwig_agent.errors import bridge_error

AUDIO_EXTRA = "pip install 'bitwig-agent[audio]'"
AUDIO_MODULES = ("numpy", "scipy", "soundfile")


def ensure_windows_dll_path() -> None:
    if sys.platform != "win32":
        return
    dll_dir = Path(sys.prefix) / "Library" / "bin"
    if not dll_dir.is_dir():
        return
    text = str(dll_dir)
    target = os.path.normcase(os.path.normpath(text))
    current = os.environ.get("PATH", "")
    entries = current.split(os.pathsep) if current else []
    if not any(os.path.normcase(os.path.normpath(entry)) == target for entry in entries if entry):
        os.environ["PATH"] = text + (os.pathsep + current if current else "")


def duration_seconds(path: str) -> float | None:
    ensure_windows_dll_path()
    try:
        soundfile = importlib.import_module("soundfile")
    except (ImportError, OSError):
        return None
    try:
        return float(soundfile.info(path).duration)
    except (OSError, RuntimeError, ValueError):
        return None


def load_audio_module(name: str) -> ModuleType:
    """A module of bitwig_agent.audio whose numpy/scipy/soundfile imports are the optional [audio] extra."""
    ensure_windows_dll_path()
    try:
        return importlib.import_module(f"bitwig_agent.audio.{name}")
    except ImportError as exc:
        if (exc.name or "").partition(".")[0] not in AUDIO_MODULES:
            raise
        raise bridge_error(
            "unsupported_platform",
            f"Audio analysis needs the optional audio dependencies (numpy, scipy, soundfile); {exc.name} is missing. "
            f"Install them with {AUDIO_EXTRA} (Arch: python-numpy python-scipy python-soundfile).",
        ) from exc
    except OSError as exc:
        raise bridge_error(
            "unsupported_platform",
            f"Audio analysis could not load a native audio library ({exc}). "
            f"Ensure the optional audio dependencies ({AUDIO_EXTRA}) and libsndfile are installed and on PATH.",
        ) from exc


def load_analysis() -> ModuleType:
    return load_audio_module("analysis")


def analyze_sync(args: dict[str, Any]) -> dict[str, Any]:
    analysis = load_analysis()
    try:
        result: dict[str, Any] = analysis.analyze(args)
        return result
    except analysis.WavError as exc:
        raise bridge_error("invalid_params", str(exc)) from exc


async def analyze(args: dict[str, Any]) -> dict[str, Any]:
    return await asyncio.to_thread(analyze_sync, args)

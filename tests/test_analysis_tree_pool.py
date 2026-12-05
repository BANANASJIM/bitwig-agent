"""The measurement of a tree's files in a process pool: the same envelopes and cache as one file after another."""

import asyncio
import os
import pickle

import numpy as np
import pytest
from audio_support import RATE, tone, write

from bitwig_agent.analysis_tree import cache, execute, pool
from bitwig_agent.errors import BridgeError

MODES = ["loudness", "stereo", "dynamics", "spectrum"]
MEASURING = {"bpm": 120.0, "offsetBeats": 0.0, "endBeat": 8.0}


def stems(tmp_path):
    seconds = 4 * RATE
    sound = 0.2 * np.random.default_rng(1).standard_normal(RATE)
    return {
        "mix": write(tmp_path / "mix.wav", tone(4, -9, 220), tone(4, -12, 330)),
        "mostly_silent": write(tmp_path / "quiet.wav", np.pad(sound, (0, seconds - len(sound))), np.zeros(seconds)),
        "silent": write(tmp_path / "silent.wav", np.zeros(seconds), np.zeros(seconds)),
    }


def test_the_pool_measures_what_one_file_after_another_does_and_caches_it(tmp_path):
    files = stems(tmp_path)
    project = tmp_path / "project"
    project.mkdir()
    serial = {node: execute.analyze_modes(str(path), MODES, MEASURING) for node, path in files.items()}
    pooled, hits = asyncio.run(execute.measure(files, MODES, MEASURING, project))
    assert (list(pooled), hits) == (list(files), 0)
    assert pooled == serial
    assert sorted(p.suffix for p in (project / cache.METRICS).iterdir()) == [".json"] * 3

    again, hits = asyncio.run(execute.measure(files, MODES, MEASURING, project))
    assert hits == 3
    assert again == serial


def test_a_failing_file_ends_the_measurement_with_its_own_error(tmp_path):
    (tmp_path / "broken.wav").write_text("not audio", encoding="utf-8")
    files = {**stems(tmp_path), "broken": tmp_path / "broken.wav"}
    with pytest.raises(BridgeError) as raised:
        asyncio.run(execute.measure(files, MODES, MEASURING, tmp_path))
    assert raised.value.error["reason"] == "invalid_params"


def test_a_worker_runs_single_threaded_and_the_parent_keeps_its_environment(monkeypatch):
    monkeypatch.setenv("OMP_NUM_THREADS", "7")
    monkeypatch.delenv("OPENBLAS_NUM_THREADS", raising=False)

    tasks = {"a": ("OMP_NUM_THREADS",), "b": ("OPENBLAS_NUM_THREADS",)}

    async def collect():
        return {key: value async for key, value in pool.completed(os.getenv, tasks)}

    assert asyncio.run(collect()) == {"a": "1", "b": "1"}
    assert (os.environ["OMP_NUM_THREADS"], "OPENBLAS_NUM_THREADS" in os.environ) == ("7", False)


def test_no_files_start_no_pool():
    async def collect():
        return [item async for item in pool.completed(os.getenv, {})]

    assert asyncio.run(collect()) == []


def test_a_bridge_error_survives_the_trip_between_processes():
    error = BridgeError({"code": -32602, "reason": "invalid_params", "message": "m", "next": "n"})
    assert pickle.loads(pickle.dumps(error)).error == error.error


def test_workers_are_niced_below_the_parent():
    async def collect():
        return [value async for _, value in pool.completed(os.nice, {"a": (0,)})]

    assert asyncio.run(collect()) == [os.nice(0) + pool.NICE]

"""The measurement of a tree's files in a process pool: the same envelopes and cache as one file after another."""

import asyncio
import gc
import os
import pickle
import subprocess
import sys
import time
import types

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


@pytest.mark.usefixtures("spawn_pool")
def test_the_pool_measures_what_one_file_after_another_does_and_caches_it(tmp_path):
    files = stems(tmp_path)
    project = tmp_path / "project"
    project.mkdir()
    serial = {
        node: execute.analyze_modes(str(path), MODES, dict.fromkeys(MODES, MEASURING)) for node, path in files.items()
    }
    pooled, hits = asyncio.run(execute.measure(files, MODES, MEASURING, project))
    assert (list(pooled), hits) == (list(files), 0)
    assert pooled == serial
    assert sorted(p.suffix for p in (project / cache.METRICS).iterdir()) == [".json"] * 3

    again, hits = asyncio.run(execute.measure(files, MODES, MEASURING, project))
    assert hits == 3
    assert again == serial


@pytest.mark.usefixtures("spawn_pool")
def test_a_failing_file_ends_the_measurement_with_its_own_error(tmp_path):
    (tmp_path / "broken.wav").write_text("not audio", encoding="utf-8")
    files = {**stems(tmp_path), "broken": tmp_path / "broken.wav"}
    with pytest.raises(BridgeError) as raised:
        asyncio.run(execute.measure(files, MODES, MEASURING, tmp_path))
    assert raised.value.error["reason"] == "invalid_params"


@pytest.fixture
def two_cpus(monkeypatch):
    monkeypatch.setattr(pool, "usable_cpus", lambda: 2)


@pytest.fixture
def spawn_pool(monkeypatch, two_cpus):
    monkeypatch.setattr(pool, "can_spawn", lambda _start="spawn": True)


async def collect(fn, tasks):
    return {key: value async for key, value in pool.completed(fn, tasks)}


@pytest.mark.usefixtures("spawn_pool")
def test_a_worker_runs_single_threaded_and_the_parent_environment_is_never_touched(monkeypatch):
    monkeypatch.setenv("OMP_NUM_THREADS", "7")
    monkeypatch.delenv("OPENBLAS_NUM_THREADS", raising=False)
    tasks = {"a": ("OMP_NUM_THREADS",), "b": ("OPENBLAS_NUM_THREADS",)}

    async def overlapping():
        return await asyncio.gather(collect(os.getenv, tasks), collect(os.getenv, tasks))

    assert asyncio.run(overlapping()) == [{"a": "1", "b": "1"}] * 2
    assert (os.environ["OMP_NUM_THREADS"], "OPENBLAS_NUM_THREADS" in os.environ) == ("7", False)


def test_no_files_start_no_pool():
    assert asyncio.run(collect(os.getenv, {})) == {}


def test_one_task_or_one_cpu_runs_in_this_process(monkeypatch):
    tasks = {"a": (), "b": ()}
    assert asyncio.run(collect(os.getpid, {"a": ()})) == {"a": os.getpid()}
    monkeypatch.setattr(pool, "usable_cpus", lambda: 1)
    assert asyncio.run(collect(os.getpid, tasks)) == {"a": os.getpid(), "b": os.getpid()}


@pytest.mark.skipif(not hasattr(os, "nice"), reason="no process priority on this platform")
@pytest.mark.usefixtures("spawn_pool")
def test_workers_are_niced_below_the_parent():
    if sys.platform != "win32":
        assert asyncio.run(collect(os.nice, {"a": (0,), "b": (0,)})) == dict.fromkeys("ab", os.nice(0) + pool.NICE)


@pytest.mark.usefixtures("spawn_pool")
def test_abandoning_the_measurement_does_not_block_the_event_loop():
    async def abandon():
        finished = pool.completed(time.sleep, {"a": (5,), "b": (5,)})
        task = asyncio.ensure_future(finished.__anext__())
        await asyncio.sleep(0.5)
        started = time.monotonic()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await finished.aclose()
        return time.monotonic() - started

    assert asyncio.run(abandon()) < 2.5


def _fail_after(delay: float, label: str) -> None:
    if delay:
        time.sleep(delay)
    raise ValueError(label)


@pytest.mark.usefixtures("spawn_pool")
def test_sibling_failure_logs_no_unretrieved_task_exceptions():
    async def run() -> list[dict[str, object]]:
        errors: list[dict[str, object]] = []
        loop = asyncio.get_running_loop()
        loop.set_exception_handler(lambda _loop, context: errors.append(context))
        with pytest.raises(ValueError, match="boom"):
            await collect(_fail_after, {"a": (0.0, "boom-a"), "b": (0.0, "boom-b"), "c": (0.05, "boom-c")})
        await asyncio.sleep(0.1)
        gc.collect()
        return errors

    assert asyncio.run(run()) == []


def test_a_bridge_error_survives_the_trip_between_processes():
    error = BridgeError({"code": -32602, "reason": "invalid_params", "message": "m", "next": "n"})
    assert pickle.loads(pickle.dumps(error)).error == error.error


def test_the_worker_initializer_limits_math_threads_and_lowers_priority(monkeypatch):
    niced: list[int] = []
    monkeypatch.setattr(os, "nice", niced.append, raising=False)
    for name in pool.SINGLE_THREAD:
        monkeypatch.setenv(name, "9")
    pool.initialize_worker()
    assert [os.environ[name] for name in pool.SINGLE_THREAD] == ["1"] * len(pool.SINGLE_THREAD)
    assert niced == [pool.NICE]


def test_usable_cpus_falls_back_to_the_cpu_count_where_there_is_no_affinity(monkeypatch):
    monkeypatch.delattr(os, "sched_getaffinity", raising=False)
    monkeypatch.setattr(os, "cpu_count", lambda: 6)
    assert pool.usable_cpus() == 6


@pytest.mark.parametrize("main_file", [None, "", "<stdin>", "<string>", "/nonexistent/script.py"])
@pytest.mark.parametrize("start_method", ["spawn", "forkserver"])
def test_can_spawn_rejects_missing_or_non_file_main_under_spawn_and_forkserver(monkeypatch, main_file, start_method):
    fake_main = types.ModuleType("__main__")
    if main_file is not None:
        fake_main.__file__ = main_file
    monkeypatch.setitem(sys.modules, "__main__", fake_main)
    assert pool.can_spawn(start_method) is False
    assert pool.can_spawn("fork") is True


def test_can_spawn_rejects_user_scripts_and_allows_packaged_entrypoints(monkeypatch, tmp_path):
    user_script = tmp_path / "user_script.py"
    user_script.write_text("", encoding="utf-8")
    fake_main = types.ModuleType("__main__")
    fake_main.__file__ = str(user_script)
    fake_main.__package__ = None
    monkeypatch.setitem(sys.modules, "__main__", fake_main)
    assert pool.can_spawn("spawn") is False
    assert pool.can_spawn("forkserver") is False
    assert pool.can_spawn("fork") is True

    fake_main.__package__ = "bitwig_agent_user"
    assert pool.can_spawn("spawn") is False

    for pkg in ("bitwig_agent", "bitwig_agent.frontends"):
        fake_main.__package__ = pkg
        assert pool.can_spawn("spawn") is True
        assert pool.can_spawn("forkserver") is True

    fake_main.__package__ = None
    for name in ("bitwig-agent", "bitwig-agent-mcp", "bitwig-agent.exe", "bitwig-agent-script.py"):
        entrypoint = tmp_path / name
        entrypoint.write_text("", encoding="utf-8")
        fake_main.__file__ = str(entrypoint)
        assert pool.can_spawn("spawn") is True


def test_completed_runs_from_unguarded_user_script_without_broken_process_pool(tmp_path):
    script = tmp_path / "user_script.py"
    script.write_text(
        "import asyncio, os\n"
        "from bitwig_agent.analysis_tree import pool\n"
        "pool.usable_cpus = lambda: 2\n"
        "async def run():\n"
        "    return {k: v async for k, v in pool.completed(os.getpid, {'a': (), 'b': ()})}\n"
        "res = asyncio.run(run())\n"
        "assert res == {'a': os.getpid(), 'b': os.getpid()}, res\n",
        encoding="utf-8",
    )
    proc = subprocess.run([sys.executable, str(script)], text=True, capture_output=True, check=False)
    assert proc.returncode == 0, proc.stderr


@pytest.mark.usefixtures("two_cpus")
@pytest.mark.parametrize("main_file", [None, "<stdin>", "<string>"])
def test_spawn_without_file_falls_back_to_thread_pool_without_spawning(monkeypatch, main_file):
    fake_main = types.ModuleType("__main__")
    if main_file is not None:
        fake_main.__file__ = main_file
    monkeypatch.setitem(sys.modules, "__main__", fake_main)
    monkeypatch.setattr(
        pool,
        "ProcessPoolExecutor",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("ProcessPoolExecutor must not be called")),
    )
    assert asyncio.run(collect(os.getpid, {"a": (), "b": ()})) == {"a": os.getpid(), "b": os.getpid()}


@pytest.mark.parametrize("mode", ["stdin", "dash_c"])
def test_completed_runs_from_stdin_and_dash_c_without_broken_process_pool(mode):
    snippet = (
        "import asyncio, os\n"
        "from bitwig_agent.analysis_tree import pool\n"
        "pool.usable_cpus = lambda: 2\n"
        "async def run():\n"
        "    return {k: v async for k, v in pool.completed(os.getpid, {'a': (), 'b': ()})}\n"
        "res = asyncio.run(run())\n"
        "assert res == {'a': os.getpid(), 'b': os.getpid()}, res\n"
    )
    cmd = [sys.executable, "-"] if mode == "stdin" else [sys.executable, "-c", snippet]
    proc = subprocess.run(
        cmd,
        input=snippet if mode == "stdin" else None,
        text=True,
        capture_output=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr

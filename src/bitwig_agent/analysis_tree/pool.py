"""Run one task per file in a process pool of single-threaded, niced workers."""

from __future__ import annotations

import asyncio
import multiprocessing
import os
import sys
from collections.abc import AsyncGenerator, Callable, Mapping
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from pathlib import Path
from typing import Any

NICE = 10
SINGLE_THREAD = ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "VECLIB_MAXIMUM_THREADS")
SAFE_MAIN_NAMES = frozenset(
    {
        "bitwig-agent",
        "bitwig-agent-mcp",
        "bitwig-agent.exe",
        "bitwig-agent-mcp.exe",
        "bitwig-agent-script.py",
        "bitwig-agent-mcp-script.py",
    }
)


def initialize_worker() -> None:
    os.environ.update(dict.fromkeys(SINGLE_THREAD, "1"))
    if hasattr(os, "nice"):
        os.nice(NICE)


def usable_cpus() -> int:
    if hasattr(os, "sched_getaffinity"):
        return len(os.sched_getaffinity(0))
    return os.cpu_count() or 1


def _consume(task: asyncio.Task[Any]) -> None:
    if not task.cancelled():
        task.exception()


def _is_packaged_main(main: object, main_file: str) -> bool:
    package = getattr(main, "__package__", None)
    if isinstance(package, str) and (package == "bitwig_agent" or package.startswith("bitwig_agent.")):
        return True
    return Path(main_file).name in SAFE_MAIN_NAMES


def can_spawn(start_method: str = "spawn") -> bool:
    if start_method not in ("spawn", "forkserver"):
        return True
    main = sys.modules.get("__main__")
    main_file = getattr(main, "__file__", None)
    if not isinstance(main_file, str) or not main_file or main_file.startswith("<"):
        return False
    return Path(main_file).is_file() and _is_packaged_main(main, main_file)


async def completed(fn: Callable[..., Any], tasks: Mapping[str, tuple[Any, ...]]) -> AsyncGenerator[tuple[str, Any]]:
    """(key, fn(*args)) of each task as it finishes; one task or one usable CPU runs in this process."""
    workers = min(len(tasks), usable_cpus())
    if workers <= 1:
        for key, args in tasks.items():
            yield key, await asyncio.to_thread(fn, *args)
        return
    loop = asyncio.get_running_loop()
    ctx = multiprocessing.get_context("spawn")
    pool: ProcessPoolExecutor | ThreadPoolExecutor = (
        ProcessPoolExecutor(max_workers=workers, mp_context=ctx, initializer=initialize_worker)
        if can_spawn(ctx.get_start_method())
        else ThreadPoolExecutor(max_workers=workers)
    )

    async def run(key: str, args: tuple[Any, ...]) -> tuple[str, Any]:
        return key, await loop.run_in_executor(pool, fn, *args)

    pending = [asyncio.create_task(run(key, args)) for key, args in tasks.items()]
    try:
        for done in asyncio.as_completed(pending):
            yield await done
    finally:
        for task in pending:
            if task.done():
                _consume(task)
            else:
                task.cancel()
                task.add_done_callback(_consume)
        pool.shutdown(wait=False, cancel_futures=True)

"""Run one task per file in a process pool of single-threaded, niced workers."""

from __future__ import annotations

import asyncio
import contextlib
import multiprocessing
import os
from collections.abc import AsyncIterator, Callable, Iterator, Mapping
from concurrent.futures import ProcessPoolExecutor
from typing import Any

NICE = 10
SINGLE_THREAD = ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "VECLIB_MAXIMUM_THREADS")


@contextlib.contextmanager
def single_threaded_math() -> Iterator[None]:
    before = {name: os.environ.get(name) for name in SINGLE_THREAD}
    os.environ.update(dict.fromkeys(SINGLE_THREAD, "1"))
    try:
        yield
    finally:
        for name, value in before.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


async def completed(fn: Callable[..., Any], tasks: Mapping[str, tuple[Any, ...]]) -> AsyncIterator[tuple[str, Any]]:
    """(key, fn(*args)) of each task as it finishes."""
    if not tasks:
        return
    loop = asyncio.get_running_loop()
    with single_threaded_math():
        pool = ProcessPoolExecutor(
            max_workers=min(len(tasks), os.cpu_count() or 1),
            mp_context=multiprocessing.get_context("spawn"),
            initializer=os.nice,
            initargs=(NICE,),
        )

        async def run(key: str, args: tuple[Any, ...]) -> tuple[str, Any]:
            return key, await loop.run_in_executor(pool, fn, *args)

        try:
            for done in asyncio.as_completed([run(key, args) for key, args in tasks.items()]):
                yield await done
        finally:
            pool.shutdown(wait=True, cancel_futures=True)

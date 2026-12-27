from __future__ import annotations

import asyncio
import copy
import difflib
import json
import keyword
import weakref
from collections.abc import Callable, Coroutine, Mapping, Sequence
from typing import TYPE_CHECKING, Any, cast

from bitwig_agent.core import jobs, text_views, views
from bitwig_agent.core.invoke import (
    BridgeError,
    Envelope,
    Error,
    FollowOptions,
    HostClient,
    NotApplied,
    Outcome,
    Running,
    UnknownOutcome,
    ask_help,
    follow_running,
    invalid_params_error,
    is_read_only,
    make_client,
    stopped,
    wrap,
)
from bitwig_agent.core.invoke import invoke as core_invoke
from bitwig_agent.core.invoke import validate_batch as core_validate_batch

if TYPE_CHECKING:
    from bitwig_agent.frontends._namespaces import _AsyncNamespaces, _SyncNamespaces

    class _SyncBase(_SyncNamespaces):
        pass

    class _AsyncBase(_AsyncNamespaces):
        pass
else:

    class _SyncBase:
        pass

    class _AsyncBase:
        pass


def _unescape(segment: str) -> str:
    if segment.endswith("_") and keyword.iskeyword(segment[:-1]):
        return segment[:-1]
    return segment


def _escape(segment: str) -> str:
    return f"{segment}_" if keyword.iskeyword(segment) else segment


def _merge_params(params: Mapping[str, Any] | None, kwargs: Mapping[str, Any]) -> dict[str, Any]:
    if params is not None and not isinstance(params, Mapping):
        raise TypeError("params must be a mapping or None")
    merged: dict[str, Any] = dict(params) if params is not None else {}
    for key, value in kwargs.items():
        field = _unescape(key)
        if field in merged:
            raise TypeError(f"Duplicate argument: {field}")
        merged[field] = value
    return merged


def _build_tree() -> tuple[frozenset[str], dict[str, tuple[str, ...]]]:
    exposed = frozenset(views.names())
    children: dict[str, set[str]] = {"": set()}
    for method in exposed:
        parts = method.split(".")
        for index in range(len(parts)):
            prefix = ".".join(parts[:index])
            children.setdefault(prefix, set()).add(parts[index])
    return exposed, {prefix: tuple(sorted(names)) for prefix, names in children.items()}


_EXPOSED, _CHILDREN = _build_tree()


class RunningJob(dict[str, Any]):
    def __init__(
        self,
        mapping: Mapping[str, Any],
        *,
        method: str | None = None,
        params: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(mapping)
        self._method = method
        self._params = copy.deepcopy(dict(params)) if params is not None else {}

    @property
    def id(self) -> str:
        return str(self["job"]["id"])

    @property
    def method(self) -> str | None:
        if self._method is not None:
            return self._method
        value = self["job"].get("method")
        return str(value) if value is not None else None

    @property
    def params(self) -> dict[str, Any]:
        return copy.deepcopy(self._params)

    @property
    def progress(self) -> dict[str, Any] | None:
        value = self["job"].get("progress")
        return value if isinstance(value, dict) else None

    @property
    def next(self) -> str | None:
        value = self.get("next")
        return str(value) if value is not None else None


def _unwrap(
    envelope: Envelope,
    *,
    method: str | None = None,
    params: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    if isinstance(envelope, Error):
        raise BridgeError(envelope.error)
    if isinstance(envelope, Running):
        return RunningJob(envelope.result, method=method, params=params)
    outcome = envelope.result.get("outcome")
    if outcome == Outcome.UNKNOWN:
        raise UnknownOutcome(envelope.result)
    if outcome == Outcome.NOT_APPLIED:
        raise NotApplied(envelope.result)
    return envelope.result


def validate_batch(calls: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    error = core_validate_batch(calls)
    if error is not None:
        raise BridgeError(error.error)
    return {"valid": True, "calls": len(calls)}


def _row_name(row: Mapping[str, Any]) -> Any:
    if "name" in row:
        return row["name"]
    ref = row.get("ref")
    if isinstance(ref, Mapping):
        return ref.get("name")
    return None


def find_one(rows: Sequence[Mapping[str, Any]], *, name: str) -> dict[str, Any]:
    matches = [dict(row) for row in rows if _row_name(row) == name]
    if not matches:
        raise LookupError(f"No row named {name!r} among {len(rows)} rows.")
    if len(matches) > 1:
        raise LookupError(f"Ambiguous name {name!r}: matched {len(matches)} rows.")
    return matches[0]


def _extract_rows(
    rows_or_result: Sequence[Mapping[str, Any]] | Mapping[str, Any], key: str | None
) -> Sequence[Mapping[str, Any]]:
    if isinstance(rows_or_result, Mapping):
        if key is not None:
            value = rows_or_result.get(key)
            if not isinstance(value, Sequence) or isinstance(value, str | bytes):
                raise LookupError(f"Result has no row list under {key!r}.")
            return value
        candidates: list[tuple[str, list[Mapping[str, Any]]]] = [
            (name, value)
            for name, value in rows_or_result.items()
            if isinstance(value, list) and all(isinstance(item, Mapping) for item in value)
        ]
        if len(candidates) != 1:
            detail = (
                f"multiple row lists ({', '.join(sorted(name for name, _ in candidates))})"
                if candidates
                else "no row list"
            )
            raise LookupError(f"Cannot infer row list from result ({detail}); pass key= explicitly.")
        return candidates[0][1]
    if key is not None:
        raise TypeError("key= can only be used with a result mapping, not a sequence of rows.")
    return rows_or_result


def ref_of(
    rows_or_result: Sequence[Mapping[str, Any]] | Mapping[str, Any],
    name: str,
    *,
    key: str | None = None,
) -> dict[str, Any]:
    row = find_one(_extract_rows(rows_or_result, key), name=name)
    ref = row.get("ref")
    if not isinstance(ref, Mapping):
        raise LookupError(f"Row named {name!r} carries no ref.")
    return dict(ref)


def song_intent(view: Mapping[str, Any]) -> dict[str, Any]:
    return cast(dict[str, Any], json.loads(text_views.render("song.view", "intent", dict(view))))


Dispatch = Callable[[str, Mapping[str, Any] | None, dict[str, Any]], Any]


class _Namespace:
    def __init__(self, dispatch: Dispatch, prefix: str = "") -> None:
        self._dispatch = dispatch
        self._prefix = prefix

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_"):
            raise AttributeError(name)
        segment = _unescape(name)
        full = f"{self._prefix}.{segment}" if self._prefix else segment
        if full in _EXPOSED and full not in _CHILDREN:
            return lambda _params=None, /, **kwargs: self._dispatch(full, _params, kwargs)
        if full in _CHILDREN:
            return _Namespace(self._dispatch, full)
        options = _CHILDREN.get(self._prefix, ())
        close = difflib.get_close_matches(segment, options, n=3, cutoff=0.5)
        hint = f" (did you mean {', '.join(_escape(item) for item in close)}?)" if close else ""
        raise AttributeError(f"Unknown method or namespace {full!r}{hint}")

    def __dir__(self) -> list[str]:
        return [_escape(name) for name in _CHILDREN.get(self._prefix, ())]


class _NamespaceOwner:
    _root: _Namespace

    if not TYPE_CHECKING:

        def __getattr__(self, name: str) -> Any:
            return getattr(self._root, name)

    def __dir__(self) -> list[str]:
        return sorted({*super().__dir__(), *dir(self._root)})


class _BatcherBase(_NamespaceOwner):
    def __init__(self, expect_view_hash: str | None, timeout_ms: int | None) -> None:
        self.calls: list[dict[str, Any]] = []
        self.result: dict[str, Any] | None = None
        self._expect_view_hash = expect_view_hash
        self._timeout_ms = timeout_ms
        self._entered = False
        self._consumed = False
        self._root = _Namespace(self._record)

    def _begin(self) -> None:
        if self._entered or self._consumed:
            raise RuntimeError("Batcher is single-use and cannot be re-entered; create a new batcher with batcher().")
        self._entered = True

    def _finish(self, exc_type: type[BaseException] | None) -> dict[str, Any] | None:
        if self._consumed:
            raise RuntimeError("Batcher has already been consumed; create a new batcher with batcher().")
        self._consumed = True
        if exc_type is not None or not self.calls:
            return None
        return self._batch_args()

    def _record(self, method: str, params: Mapping[str, Any] | None, kwargs: dict[str, Any]) -> None:
        if self._consumed:
            raise RuntimeError("Batcher has already been consumed; create a new batcher with batcher().")
        self.calls.append({"method": method, "params": _merge_params(params, kwargs)})

    def call(self, method: str, params: Mapping[str, Any] | None = None, **kwargs: Any) -> None:
        self._record(method, params, kwargs)

    def _batch_args(self) -> dict[str, Any]:
        args: dict[str, Any] = {"calls": list(self.calls)}
        if self._expect_view_hash is not None:
            args["expectViewHash"] = self._expect_view_hash
        if self._timeout_ms is not None:
            args["timeoutMs"] = self._timeout_ms
        return args

    if TYPE_CHECKING:

        def __getattr__(self, name: str) -> Any: ...


class _Batcher(_BatcherBase):
    def __init__(self, owner: Bitwig, *, expect_view_hash: str | None = None, timeout_ms: int | None = None) -> None:
        super().__init__(expect_view_hash, timeout_ms)
        self._owner = owner

    def __enter__(self) -> _Batcher:
        self._begin()
        return self

    def __exit__(self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: Any) -> None:
        args = self._finish(exc_type)
        if args is not None:
            self.result = self._owner.call("batch", args)


class _AsyncBatcher(_BatcherBase):
    def __init__(
        self,
        owner: AsyncBitwig,
        *,
        expect_view_hash: str | None = None,
        timeout_ms: int | None = None,
    ) -> None:
        super().__init__(expect_view_hash, timeout_ms)
        self._owner = owner

    async def __aenter__(self) -> _AsyncBatcher:
        self._begin()
        return self

    async def __aexit__(self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: Any) -> None:
        args = self._finish(exc_type)
        if args is not None:
            self.result = await self._owner.call("batch", args)


class _ClientBase(_NamespaceOwner):
    def __init__(
        self,
        port: int | None = None,
        *,
        read_only: bool = False,
        allow_local_files: bool = True,
        response_grace_seconds: float | None = None,
        client: HostClient | None = None,
    ) -> None:
        self._port = port
        self._read_only = is_read_only(client, read_only)
        self._allow_local_files = allow_local_files
        self._response_grace_seconds = response_grace_seconds
        self._client = client
        self._root = _Namespace(self._dispatch)

    def _dispatch(self, method: str, params: Mapping[str, Any] | None, kwargs: dict[str, Any]) -> Any:
        raise NotImplementedError

    @property
    def read_only(self) -> bool:
        return self._read_only

    @property
    def allow_local_files(self) -> bool:
        return self._allow_local_files

    def _get_client(self) -> HostClient:
        if self._client is None:
            self._client = make_client(
                self._port,
                response_grace_seconds=self._response_grace_seconds,
                read_only=self._read_only,
            )
        return self._client

    async def _invoke_async(self, method: str, merged: dict[str, Any]) -> Envelope:
        client = self._client
        if client is None and (self._port is not None or self._response_grace_seconds is not None):
            client = self._get_client()
        return await core_invoke(
            method,
            merged,
            client,
            read_only=self._read_only,
            allow_local_files=self._allow_local_files,
        )

    async def _wait_async(self, result: Mapping[str, Any], *, timeoutMs: int | None = None) -> dict[str, Any]:
        if timeoutMs is not None and (type(timeoutMs) is not int or timeoutMs <= 0):
            raise BridgeError(invalid_params_error("timeoutMs must be a positive integer").error)
        raw = dict(result)
        origin_method = result.method if isinstance(result, RunningJob) else None
        origin_params = result.params if isinstance(result, RunningJob) else None
        envelope = wrap(raw)
        if not isinstance(envelope, Running):
            return _unwrap(envelope, method=origin_method, params=origin_params)
        resolved_method = (
            "batch"
            if jobs.running_batch_index(raw) is not None
            else (jobs.resume_method(raw, origin_method) or origin_method)
        )
        client = self._get_client()
        settled = await follow_running(
            envelope,
            FollowOptions(
                method=origin_method,
                params=origin_params,
                client=client,
                timeout_ms=timeoutMs,
                read_only=self._read_only,
                allow_local_files=self._allow_local_files,
            ),
        )
        return _unwrap(settled, method=resolved_method, params=origin_params)

    def help(self, topic: str | None = None) -> dict[str, Any]:
        return _unwrap(ask_help({} if topic is None else {"topic": topic}))

    def validate_batch(self, calls: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
        return validate_batch(calls)


class AsyncBitwig(_AsyncBase, _ClientBase):
    async def __aenter__(self) -> AsyncBitwig:
        return self

    async def __aexit__(self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: Any) -> None:
        return None

    async def _dispatch(self, method: str, params: Mapping[str, Any] | None, kwargs: dict[str, Any]) -> dict[str, Any]:
        return await self.call(method, _merge_params(params, kwargs))

    async def invoke(self, method: str, params: Mapping[str, Any] | None = None, **kwargs: Any) -> Envelope:
        return await self._invoke_async(method, _merge_params(params, kwargs))

    async def call(self, method: str, params: Mapping[str, Any] | None = None, **kwargs: Any) -> dict[str, Any]:
        merged = _merge_params(params, kwargs)
        return _unwrap(await self._invoke_async(method, merged), method=method, params=merged)

    async def wait(self, result: Mapping[str, Any], *, timeoutMs: int | None = None) -> dict[str, Any]:
        return await self._wait_async(result, timeoutMs=timeoutMs)

    def batcher(self, *, expectViewHash: str | None = None, timeoutMs: int | None = None) -> _AsyncBatcher:
        return _AsyncBatcher(self, expect_view_hash=expectViewHash, timeout_ms=timeoutMs)


def _close_runner(runner: asyncio.Runner) -> None:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        runner.close()
        return
    loop = getattr(runner, "_loop", None)
    if loop is not None and not loop.is_closed() and not loop.is_running():
        loop.close()


class Bitwig(_SyncBase, _ClientBase):
    _runner: asyncio.Runner | None = None
    _runner_finalizer: weakref.finalize[Any, Any] | None = None
    _closed: bool = False

    def _run(self, coro: Coroutine[Any, Any, Any]) -> Any:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            pass
        else:
            coro.close()
            raise RuntimeError("Sync Bitwig cannot run inside an active asyncio event loop; use AsyncBitwig instead.")
        if self._closed:
            coro.close()
            raise RuntimeError("Bitwig client is closed.")
        if self._runner is None:
            runner = asyncio.Runner()
            self._runner = runner
            self._runner_finalizer = weakref.finalize(self, _close_runner, runner)
        return self._runner.run(coro)

    def close(self) -> None:
        if self._runner_finalizer is not None:
            self._runner_finalizer.detach()
            self._runner_finalizer = None
        if self._runner is not None:
            self._runner.close()
            self._runner = None
        self._closed = True

    def __enter__(self) -> Bitwig:
        return self

    def __exit__(self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: Any) -> None:
        self.close()

    def _dispatch(self, method: str, params: Mapping[str, Any] | None, kwargs: dict[str, Any]) -> dict[str, Any]:
        return self.call(method, _merge_params(params, kwargs))

    def invoke(self, method: str, params: Mapping[str, Any] | None = None, **kwargs: Any) -> Envelope:
        merged = _merge_params(params, kwargs)
        inflight_write = (
            views.exists(method)
            and not views.read_only(method)
            and merged.get("dryRun") is not True
            and not self._read_only
        )
        try:
            envelope: Envelope = self._run(self._invoke_async(method, merged))
            return envelope
        except KeyboardInterrupt:
            if inflight_write:
                return stopped(
                    method,
                    "cancelled",
                    f"Interrupted while {method} was in flight; its outcome is unknown. "
                    "Inspect the real state and never resend.",
                )
            raise

    def call(self, method: str, params: Mapping[str, Any] | None = None, **kwargs: Any) -> dict[str, Any]:
        merged = _merge_params(params, kwargs)
        return _unwrap(self.invoke(method, merged), method=method, params=merged)

    def wait(self, result: Mapping[str, Any], *, timeoutMs: int | None = None) -> dict[str, Any]:
        settled: dict[str, Any] = self._run(self._wait_async(result, timeoutMs=timeoutMs))
        return settled

    def batcher(self, *, expectViewHash: str | None = None, timeoutMs: int | None = None) -> _Batcher:
        return _Batcher(self, expect_view_hash=expectViewHash, timeout_ms=timeoutMs)


def connect(
    port: int | None = None,
    *,
    read_only: bool = False,
    allow_local_files: bool = True,
    response_grace_seconds: float | None = None,
    client: HostClient | None = None,
) -> Bitwig:
    return Bitwig(
        port,
        read_only=read_only,
        allow_local_files=allow_local_files,
        response_grace_seconds=response_grace_seconds,
        client=client,
    )


__all__ = [
    "AsyncBitwig",
    "Bitwig",
    "BridgeError",
    "NotApplied",
    "RunningJob",
    "UnknownOutcome",
    "connect",
    "find_one",
    "ref_of",
    "song_intent",
    "validate_batch",
]

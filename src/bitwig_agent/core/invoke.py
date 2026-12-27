"""The single call path: validate, dispatch to the host or a composed handler, wrap in an envelope."""

from __future__ import annotations

import copy
import importlib
from collections.abc import Callable, Coroutine, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, TypeVar

from bitwig_agent.client import BridgeClient, HostClient, configured_port, is_read_only
from bitwig_agent.core import composed, jobs, views
from bitwig_agent.core.jobs import follow, is_running
from bitwig_agent.core.serialize import load_json
from bitwig_agent.errors import BridgeError, HostChanged, NotApplied, UnknownOutcome, bridge_error, unknown_result
from bitwig_agent.protocol import (
    TOOLS,
    invalid_params_message,
    invalid_params_reason,
    unknown_method_message,
    validate_call,
)
from bitwig_agent.protocol.alternatives import alternatives_for
from bitwig_agent.protocol.base import SUCCEEDED, InputError, Outcome, timeout_default
from bitwig_agent.protocol.limits import DEFAULT_TIMEOUT_MS, MIN_TIMEOUT_MS

__all__ = [
    "BridgeClient",
    "BridgeError",
    "Envelope",
    "Error",
    "FollowOptions",
    "HostClient",
    "NotApplied",
    "Outcome",
    "Result",
    "Running",
    "UnknownOutcome",
    "ask_help",
    "check",
    "decode",
    "execution_failure",
    "follow",
    "follow_running",
    "invalid_params",
    "invalid_params_error",
    "invoke",
    "is_read_only",
    "is_running",
    "make_client",
    "offer_alternatives",
    "prepare",
    "refuse_timeout",
    "stopped",
    "unknown_method",
    "validate_batch",
    "wrap",
]


@dataclass(frozen=True)
class Result:
    result: dict[str, Any]

    @property
    def payload(self) -> dict[str, Any]:
        return {"result": self.result}

    @property
    def failed(self) -> bool:
        """A write whose outcome is not a success; reads carry no outcome."""
        return "outcome" in self.result and self.result["outcome"] not in SUCCEEDED

    @property
    def stops(self) -> bool:
        return self.failed


@dataclass(frozen=True)
class Running:
    result: dict[str, Any]

    failed = False
    stops = True


@dataclass(frozen=True)
class Error:
    error: dict[str, Any]
    usage: bool = False

    @property
    def payload(self) -> dict[str, Any]:
        return {"error": self.error}

    failed = True
    stops = True


Envelope = Result | Running | Error
E = TypeVar("E", bound=Envelope)


def wrap(result: dict[str, Any]) -> Result | Running:
    return Running(result) if jobs.is_running(result) else Result(result)


def decode(text: str) -> Any:
    """Strict JSON: duplicate keys and non-finite numbers are rejected."""
    return load_json(text)


def invalid_params_error(message: str) -> Error:
    return Error(bridge_error("invalid_params", message).error, usage=True)


def invalid_params(name: str, exc: Exception) -> Error:
    reason, next = invalid_params_reason(exc)
    return Error(bridge_error(reason, invalid_params_message(name, exc), next).error, usage=True)


def execution_failure(name: str, exc: Exception, *, dry_run: bool = False) -> Envelope:
    """Keep explicit input refusals distinct from a failure while a validated write was running."""
    if isinstance(exc, InputError):
        return Error(bridge_error(exc.reason, str(exc), exc.next).error, usage=True)
    message = (
        f"{name} failed inside the toolkit ({type(exc).__name__}: {exc}). "
        "The call was valid, so do not change its arguments to avoid this."
    )
    if dry_run or views.read_only(name):
        return Error(bridge_error("internal", message).error)
    return stopped(
        name, "internal", message + " The write may have taken effect. Stop, inspect state and never resend it."
    )


def ask_help(arguments: Mapping[str, Any], *, include_timeout: bool = True) -> Envelope:
    topic = arguments.get("topic")
    unknown = sorted(set(arguments) - {"topic"})
    if unknown or not (topic is None or isinstance(topic, str)):
        return invalid_params_error(
            f"help takes only an optional string topic, got {', '.join(unknown) or type(topic).__name__}"
        )
    try:
        return Result(views.help(topic, include_timeout=include_timeout))
    except ValueError as exc:
        return invalid_params_error(str(exc))


def refuse_timeout(name: str) -> Error:
    """For a front end that leaves the wait to the method's default."""
    return invalid_params_error(views.unknown_field_message(name, "timeoutMs"))


def unknown_method(name: str) -> Error:
    return Error(bridge_error("unknown_method", unknown_method_message(name)).error, usage=True)


def stopped(method: str | None, reason: str, message: str) -> Envelope:
    """A call cut short on the caller's side: unknown when it was a write, else a refusal that changed nothing."""
    if method is None:
        return Error(bridge_error(reason, message).error)
    return Result(
        unknown_result(reason, message, next=TOOLS[method].inspect if method in TOOLS else None, method=method)
    )


def prepare(name: str, args: Mapping[str, Any]) -> tuple[dict[str, Any], int] | Error:
    """The validated host arguments and timeout, or the error the call is refused with before dispatch."""
    if not views.exists(name):
        return unknown_method(name)
    try:
        return validate_call(name, dict(args))
    except (ValueError, TypeError, RecursionError) as exc:
        return invalid_params(name, exc)


def check(name: str, args: Mapping[str, Any]) -> Error | None:
    prepared = prepare(name, args)
    return offer_alternatives(name, args, prepared) if isinstance(prepared, Error) else None


def offer_alternatives(name: str, args: Mapping[str, Any], envelope: E) -> E:
    """Name the other paths to a refused call's goal; only a refusal that changed nothing gets them, never unknown."""
    body = envelope.error if isinstance(envelope, Error) else envelope.result
    if not isinstance(envelope, Error) and body.get("outcome") != Outcome.NOT_APPLIED:
        return envelope
    alternatives = alternatives_for(name, args, body)
    if alternatives:
        body["alternatives"] = alternatives
    return envelope


def make_client(
    port: int | None = None,
    *,
    response_grace_seconds: float | None = None,
    read_only: bool = False,
) -> BridgeClient:
    resolved_port = configured_port() if port is None else port
    if response_grace_seconds is None:
        return BridgeClient(resolved_port, read_only=read_only)
    return BridgeClient(resolved_port, response_grace_seconds=response_grace_seconds, read_only=read_only)


def validate_batch(calls: Sequence[Mapping[str, Any]]) -> Error | None:
    error: Error | None = composed.validate_batch(calls)
    return error


def _read_only_error(detail: str) -> Error:
    return Error(
        bridge_error(
            "read_only",
            detail,
            "Reconnect without read_only=True to run mutating calls.",
        ).error
    )


def _check_analyze_tree_read_only(args: Mapping[str, Any]) -> tuple[dict[str, Any], int] | Error:
    if "run" not in args:
        return _read_only_error(
            "project.analyzeTree is disabled in read-only mode unless reading an already-finished run."
        )
    prepared = prepare("project.analyzeTree", args)
    if isinstance(prepared, Error) or composed.is_finished_analyze_tree_run(prepared[0]):
        return prepared
    return _read_only_error("project.analyzeTree run is not already finished and is disabled in read-only mode.")


def _check_read_only(
    name: str,
    args: Mapping[str, Any],
    *,
    allow_local_files: bool,
) -> tuple[dict[str, Any], int] | Error | None:
    if name == "project.analyzeTree":
        return _check_analyze_tree_read_only(args)
    if name == "audio.analyze" and not allow_local_files and args.get("spectrogramPath") is not None:
        return _read_only_error(
            "audio.analyze with spectrogramPath writes a local file and is disabled when allow_local_files=False."
        )
    if views.read_only_allowed(name, allow_local_files=allow_local_files):
        return None
    if name in views.LOCAL_FILE_TOOLS:
        return _read_only_error(f"{name} writes local files and is disabled when allow_local_files=False.")
    return _read_only_error(f"{name} is disabled in read-only mode.")


def _prepare_call(
    name: str,
    args: Mapping[str, Any],
    *,
    effective_read_only: bool,
    allow_local_files: bool,
) -> tuple[dict[str, Any], int] | Error:
    if not views.exists(name):
        return unknown_method(name)
    if effective_read_only:
        checked = _check_read_only(name, args, allow_local_files=allow_local_files)
        if checked is not None:
            return checked
    return prepare(name, args)


class _ReadOnlyClient:
    """HostClient adapter that enforces read-only gating on nested host calls."""

    read_only = True

    def __init__(self, inner: HostClient) -> None:
        self._inner = inner

    async def call(self, method: str, params: dict[str, Any], timeout_ms: int = DEFAULT_TIMEOUT_MS) -> dict[str, Any]:
        if method not in TOOLS or not TOOLS[method].read_only:
            raise bridge_error(
                "read_only",
                f"{method} is disabled in read-only mode.",
                "Reconnect without read_only=True to run mutating calls.",
            )
        return await self._inner.call(method, params, timeout_ms)


def _select_bridge(client: HostClient | None, *, read_only: bool) -> HostClient:
    if client is not None:
        if not read_only or type(client) is _ReadOnlyClient:
            return client
        if type(client) is BridgeClient and client.read_only:
            return client
        return _ReadOnlyClient(client)
    return BridgeClient(configured_port(), read_only=True) if read_only else BridgeClient(configured_port())


async def invoke(
    name: str,
    args: Mapping[str, Any],
    client: HostClient | None = None,
    *,
    read_only: bool = False,
    allow_local_files: bool = True,
) -> Envelope:
    return offer_alternatives(
        name,
        args,
        await _invoke(name, args, client, read_only=read_only, allow_local_files=allow_local_files),
    )


async def _invoke(
    name: str,
    args: Mapping[str, Any],
    client: HostClient | None,
    *,
    read_only: bool = False,
    allow_local_files: bool = True,
) -> Envelope:
    effective_read_only = is_read_only(client, read_only)
    prepared = _prepare_call(
        name,
        args,
        effective_read_only=effective_read_only,
        allow_local_files=allow_local_files,
    )
    if isinstance(prepared, Error):
        return prepared
    arguments, timeout_ms = prepared
    try:
        bridge = _select_bridge(client, read_only=effective_read_only)
        if name in composed.HANDLERS:
            return wrap(await composed.run(name, bridge, arguments, timeout_ms))
        return wrap(await bridge.call(name, arguments, timeout_ms))
    except BridgeError as exc:
        return Error(exc.error)
    except HostChanged as exc:
        return wrap(exc.result)
    except Exception as exc:  # noqa: BLE001
        return execution_failure(name, exc, dry_run=arguments.get("dryRun") is True)


@dataclass(frozen=True)
class FollowOptions:
    method: str | None = None
    params: Mapping[str, Any] | None = None
    client: HostClient | None = None
    timeout_ms: int | None = None
    read_only: bool = False
    allow_local_files: bool = True
    on_step: Callable[[Envelope], None] | None = None
    follow_job: Callable[..., Coroutine[Any, Any, dict[str, Any]]] | None = None


async def _resume_loop(target: str, envelope: Running, opts: FollowOptions) -> Envelope:
    budget_seconds = opts.timeout_ms / 1000 if opts.timeout_ms is not None else jobs.FOLLOW_TIMEOUT_SECONDS
    until = jobs.clock() + budget_seconds
    current: Envelope = envelope
    while (
        isinstance(current, Running)
        and not jobs.is_acknowledged(current.result)
        and isinstance(current.result.get("runId"), str)
        and jobs.clock() < until
    ):
        before = jobs.clock()
        call_args = jobs.resume_args(target, current.result, opts.params)
        remaining_ms = int((until - before) * 1000)
        capped_ms = max(MIN_TIMEOUT_MS, min(remaining_ms, TOOLS[target].max_timeout_ms))
        if opts.timeout_ms is not None:
            call_args["timeoutMs"] = capped_ms
        else:
            effective = call_args.get("timeoutMs", timeout_default(TOOLS[target].model))
            if isinstance(effective, int) and not isinstance(effective, bool) and remaining_ms < effective:
                call_args["timeoutMs"] = capped_ms
        current = await invoke(
            target,
            call_args,
            opts.client,
            read_only=opts.read_only,
            allow_local_files=opts.allow_local_files,
        )
        if opts.on_step is not None:
            opts.on_step(current)
        if isinstance(current, Running) and not jobs.is_acknowledged(current.result):
            now = jobs.clock()
            remaining = until - now
            if remaining <= 0:
                break
            delay = jobs.POLL_SECONDS - max(0.0, now - before)
            if delay > 0:
                await jobs.sleep(min(delay, remaining))
    return current


def _settle_running_batch(
    entries: Sequence[Mapping[str, Any]],
    stop: int,
    method: str,
    settled: Result | Running,
) -> Result | Running:
    batch_mod = importlib.import_module("bitwig_agent.core.batch")
    reconstructed: Result | Running = batch_mod.settle_running(entries, stop, method, settled)
    return reconstructed


async def _follow_single_running(envelope: Running, opts: FollowOptions) -> Envelope:
    if jobs.is_acknowledged(envelope.result):
        return envelope
    target = jobs.resume_method(envelope.result, opts.method)
    if target is not None:
        return await _resume_loop(target, envelope, opts)
    effective_read_only = is_read_only(opts.client, opts.read_only)
    follower = follow if opts.follow_job is None else opts.follow_job
    try:
        bridge = _select_bridge(opts.client, read_only=effective_read_only)
        settled = await (
            follower(bridge, envelope.result)
            if opts.timeout_ms is None
            else follower(bridge, envelope.result, opts.timeout_ms)
        )
    except BridgeError as exc:
        return Error(exc.error)
    except InputError as exc:
        return Error(bridge_error(exc.reason, str(exc), exc.next).error, usage=True)
    return wrap(settled)


async def _follow_running_batch(envelope: Running, stop: int, opts: FollowOptions) -> Envelope:
    entries = copy.deepcopy(list(envelope.result["entries"]))
    entry = dict(entries[stop])
    entry_method = jobs.batch_entry_method(envelope.result, stop, opts.params)
    raw_entry_params = jobs.batch_entry_params(stop, opts.params)
    entry_params = copy.deepcopy(dict(raw_entry_params)) if raw_entry_params is not None else None

    def _on_step(current: Envelope) -> None:
        if opts.on_step is not None:
            opts.on_step(
                current if isinstance(current, Error) else _settle_running_batch(entries, stop, entry_method, current)
            )

    entry_opts = FollowOptions(
        method=entry_method,
        params=entry_params,
        client=opts.client,
        timeout_ms=opts.timeout_ms,
        read_only=opts.read_only,
        allow_local_files=opts.allow_local_files,
        on_step=None if opts.on_step is None else _on_step,
        follow_job=opts.follow_job,
    )
    settled = await _follow_single_running(Running(entry), entry_opts)
    if isinstance(settled, Error):
        return settled
    return _settle_running_batch(entries, stop, entry_method, settled)


async def follow_running(envelope: Running, options: FollowOptions | None = None) -> Envelope:
    opts = options or FollowOptions()
    if jobs.is_acknowledged(envelope.result):
        return envelope
    stop = jobs.running_batch_index(envelope.result)
    if stop is not None:
        return await _follow_running_batch(envelope, stop, opts)
    return await _follow_single_running(envelope, opts)

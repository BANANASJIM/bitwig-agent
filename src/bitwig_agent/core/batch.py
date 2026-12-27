"""batch: N writes in order under the batch rule, exactly N entries out, for every front end.

Every call is checked first; one refusal refuses the batch and runs nothing. Then each call runs through the single
call path, in order: applied, already_matched and sent continue; the first error, other outcome or still-running job stops it, and
every later call is not_reached. The result is the calls' own results in input order, under the worst outcome.
"""

from __future__ import annotations

import math
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, NamedTuple

from pydantic import ValidationError

from bitwig_agent.client import METHODS, HostClient, _encode_request
from bitwig_agent.core import composed, views
from bitwig_agent.core import invoke as call_path
from bitwig_agent.errors import NOT_REACHED, BridgeError, bridge_error, not_applied, unknown_result
from bitwig_agent.protocol import TOOLS, validate_call
from bitwig_agent.protocol.base import REASONS, ErrorCode, Outcome, shared_verification, worst
from bitwig_agent.protocol.batch import BatchCall
from bitwig_agent.protocol.clips import plain
from bitwig_agent.protocol.limits import MIN_TIMEOUT_MS

Emit = Callable[["call_path.Envelope"], None]
Start = Callable[[int], None]

UNBATCHABLE = {
    "batch": "batch cannot contain batch: put its calls in this one",
    "ack": "ack cannot be batched: it releases a hold after you inspected what it covers; call it on its own",
}


CALL_SHAPE = 'expected {"method":"a.b","params":{...}} (method non-empty, params optional, an object)'


def parse_call(item: Any) -> tuple[str, dict[str, Any]]:
    """One decoded batch row as (method, params), by the same model the MCP batch tool validates."""
    try:
        call = BatchCall.model_validate(item)
    except ValidationError as exc:
        raise ValueError(CALL_SHAPE) from exc
    return call.method, call.params or {}


def refusal(method: str, params: Mapping[str, Any]) -> call_path.Error | None:
    """Why one call cannot run in a batch: not a write the batch rule can judge, or not a valid call."""
    if method in UNBATCHABLE:
        return call_path.invalid_params_error(UNBATCHABLE[method])
    if views.exists(method) and views.read_only(method):
        return call_path.invalid_params_error(
            f"{method} is a read: a batch runs writes (a read has no outcome to continue or stop on, and later "
            "calls cannot use what it returns); call it on its own"
        )
    prepared = call_path.prepare(method, params)
    if isinstance(prepared, call_path.Error):
        return call_path.offer_alternatives(method, params, prepared)
    arguments, timeout_ms = prepared
    if method in METHODS and method not in composed.HANDLERS:
        try:
            _encode_request(method, arguments, timeout_ms)
        except ValueError as exc:
            return call_path.invalid_params_error(str(exc))
    return None


ARRANGER_OVERLAP_EPS = 1e-6


class _ArrangerClip(NamedTuple):
    position: int
    track_id: str
    track_name: str
    name: str
    start: float
    end: float


def _arranger_clip(position: int, call: Mapping[str, Any]) -> _ArrangerClip | None:
    if call["method"] != "clips.insert":
        return None
    params = call["params"]
    to = params["to"]
    if "start" not in to:
        return None
    track = to["track"]
    start = float(to["start"])
    return _ArrangerClip(position, track["id"], track["name"], params["name"], start, start + float(params["length"]))


def _beat_range(start: float, end: float) -> str:
    return f"{plain(Decimal(str(start)))}..{plain(Decimal(str(end)))}"


def _overlap_refusals(calls: Sequence[Mapping[str, Any]], refusals: list[call_path.Error | None]) -> None:
    seen: dict[str, list[_ArrangerClip]] = {}
    for position, call in enumerate(calls):
        if refusals[position] is not None:
            continue
        clip = _arranger_clip(position, call)
        if clip is None:
            continue
        hits = [
            prev
            for prev in seen.get(clip.track_id, ())
            if prev.start < clip.end - ARRANGER_OVERLAP_EPS and clip.start < prev.end - ARRANGER_OVERLAP_EPS
        ]
        seen.setdefault(clip.track_id, []).append(clip)
        if hits:
            others = ", ".join(
                f"call {prev.position + 1} ({prev.name!r}, beats {_beat_range(prev.start, prev.end)})" for prev in hits
            )
            refusals[position] = call_path.Error(
                bridge_error(
                    "overlap",
                    f"Clip {clip.name!r} on track {clip.track_name!r} "
                    f"(beats {_beat_range(clip.start, clip.end)}) overlaps {others}.",
                ).error
            )


def _call_label(call: Any) -> str:
    if not isinstance(call, Mapping):
        return "<invalid>"
    method = call.get("method")
    return method if isinstance(method, str) and method else "<missing>"


def refused(calls: Sequence[Any], refusals: list[call_path.Error | None]) -> call_path.Error:
    failed = [(i, why.error) for i, why in enumerate(refusals) if why is not None]
    _, first = failed[0]
    reasons = {err["reason"] for _, err in failed}
    if reasons == {"overlap"}:
        reason = "overlap"
    else:
        reason = first["reason"] if REASONS[first["reason"]] is ErrorCode.INVALID_PARAMS else "invalid_params"
    details = "; ".join(f"Call {i + 1} ({_call_label(calls[i])}): {err['message']}" for i, err in failed)
    message = f"{len(failed)} of {len(calls)} calls refused, nothing ran. {details}"
    entries = [why.error if why is not None else NOT_REACHED for why in refusals]
    return call_path.Error(
        bridge_error(
            reason, message, "Fix the refused calls and send the batch again.", fields={"entries": entries}
        ).error
    )


def entry(envelope: call_path.Envelope) -> dict[str, Any]:
    """A call's own result; an error (nothing changed) as not_applied with its reason, the error kept whole."""
    if isinstance(envelope, call_path.Error):
        return not_applied(envelope.error["reason"], envelope.error["message"], error=envelope.error)
    return envelope.result


def _remaining(total: int, stop: int) -> str:
    after = range(stop + 2, total + 1)
    return f"call {after[0]}" if len(after) == 1 else f"calls {after[0]}-{after[-1]}" if after else ""


def _not_run_clause(total: int, stop: int) -> str:
    left = _remaining(total, stop)
    return f"{left.capitalize()} {'was' if left.startswith('call ') else 'were'} not run." if left else ""


def _next_hint_for(total: int, stop: int, method: str, stopped: Mapping[str, Any]) -> str:
    own = stopped.get("next") or stopped.get("error", {}).get("next")
    advice = own or "Inspect this entry and the current state before any further write."
    never = " Never resend it." if stopped.get("outcome") == Outcome.UNKNOWN else ""
    not_run = _not_run_clause(total, stop)
    suffix = f" {not_run}" if not_run else ""
    return f"Call {stop + 1} ({method}) stopped: {advice}{never}{suffix}"


def next_hint(calls: Sequence[Mapping[str, Any]], stop: int, stopped: Mapping[str, Any]) -> str:
    """Keep the stopping call's recovery instructions and identify any calls that never ran."""
    return _next_hint_for(len(calls), stop, calls[stop]["method"], stopped)


def _running_report(running: Mapping[str, Any], next_text: str, entries: list[dict[str, Any]]) -> dict[str, Any]:
    top: dict[str, Any] = {"job": running["job"], "next": next_text, "entries": entries}
    run_id = running.get("runId")
    if isinstance(run_id, str) and run_id:
        top["runId"] = run_id
    return top


VALID_OUTCOMES = frozenset(item.value for item in Outcome)


def _summarize_entries(entries: list[dict[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    outcomes = [e["outcome"] for e in entries if "outcome" in e]
    if outcomes:
        outcome = worst(outcomes)
        result["outcome"] = outcome.value
        shared = shared_verification(entries) if outcome is Outcome.APPLIED else None
        if shared is not None:
            result["verification"] = shared.value
    return result


def _validated_settled(method: str, settled: call_path.Result) -> call_path.Result:
    outcome = settled.result.get("outcome")
    if isinstance(outcome, str) and outcome in VALID_OUTCOMES:
        return settled
    preserved = {key: settled.result[key] for key in ("job", "runId") if key in settled.result}
    next_inspect = TOOLS[method].inspect if method in TOOLS else None
    return call_path.Result(
        unknown_result(
            "transport",
            f"{method} returned a missing or invalid write outcome; its state is unknown. "
            "Inspect the real state and never resend it.",
            next=next_inspect,
            **preserved,
        )
    )


def report(calls: Sequence[Mapping[str, Any]], envelopes: list[call_path.Envelope]) -> dict[str, Any]:
    """Outcome the worst entry, verification by the leaf rule, reason and next at a stop, then the N entries."""
    entries = [entry(envelope) for envelope in envelopes]
    stop = next((i for i, envelope in enumerate(envelopes) if envelope.stops), None)
    if stop is not None and isinstance(envelopes[stop], call_path.Running):
        return _running_report(entries[stop], next_hint(calls, stop, entries[stop]), entries)
    result = _summarize_entries(entries)
    if stop is not None:
        stopped = entries[stop]
        if "reason" in stopped:
            result["reason"] = stopped["reason"]
        result["next"] = next_hint(calls, stop, stopped)
    return result | {"entries": entries}


def settle_running(
    entries: Sequence[Mapping[str, Any]],
    stop: int,
    method: str,
    settled: call_path.Result | call_path.Running,
) -> call_path.Result | call_path.Running:
    """Reconstruct a batch envelope after following its running entry at `stop`."""
    updated = [dict(item) for item in entries]
    if isinstance(settled, call_path.Running):
        updated[stop] = settled.result
        return call_path.Running(
            _running_report(settled.result, _next_hint_for(len(updated), stop, method, settled.result), updated)
        )
    checked = _validated_settled(method, settled)
    updated[stop] = checked.result
    result = _summarize_entries(updated)
    if checked.failed:
        if "reason" in checked.result:
            result["reason"] = checked.result["reason"]
        result["next"] = _next_hint_for(len(updated), stop, method, checked.result)
    elif stop < len(updated) - 1:
        if "reason" in updated[stop + 1]:
            result["reason"] = updated[stop + 1]["reason"]
        result["next"] = f"Call {stop + 1} ({method}) completed; {_not_run_clause(len(updated), stop)}"
    return call_path.Result(result | {"entries": updated})


def _preflight(calls: Sequence[Mapping[str, Any]]) -> call_path.Error | None:
    refusals = [refusal(call["method"], call.get("params", {})) for call in calls]
    _overlap_refusals(calls, refusals)
    if any(why is not None for why in refusals):
        return refused(calls, refusals)
    return None


def validate_batch(calls: Sequence[Mapping[str, Any]]) -> call_path.Error | None:
    shape = call_path.check("batch", {"calls": list(calls)})
    if shape is not None:
        return shape
    return _preflight(calls)


async def _check_view_hash(expect_view_hash: str, client: HostClient | None) -> call_path.Error | None:
    view = await call_path.invoke("song.view", {"level": 0}, client)
    if isinstance(view, call_path.Error):
        return view
    actual = view.result.get("source", {}).get("viewHash")
    if actual != expect_view_hash:
        return call_path.Error(
            bridge_error(
                "target_changed",
                f"Project viewHash changed before batch ran: expected {expect_view_hash}, observed {actual}.",
                "Re-read song.view (level 0) and rebuild the batch.",
                fields={"observed": {"viewHash": actual}},
            ).error
        )
    return None


@dataclass(frozen=True)
class _RunOptions:
    emit: Emit | None = None
    start: Start | None = None
    expect_view_hash: str | None = None
    timeout_ms: int | None = None


def _remaining_ms(deadline: float | None, timeout_ms: int | None = None) -> int | None:
    if deadline is None:
        return None
    remaining = math.ceil((deadline - time.monotonic()) * 1000)
    return min(timeout_ms, remaining) if timeout_ms is not None else remaining


def _bounded_params(call: Mapping[str, Any], remaining_ms: int | None) -> dict[str, Any]:
    params: dict[str, Any] = dict(call.get("params") or {})
    if remaining_ms is None:
        return params
    _, effective = validate_call(call["method"], params)
    if remaining_ms < effective:
        params["timeoutMs"] = min(remaining_ms, TOOLS[call["method"]].max_timeout_ms)
    return params


async def _execute(
    calls: Sequence[Mapping[str, Any]], client: HostClient | None, options: _RunOptions
) -> call_path.Envelope:
    error = _preflight(calls)
    if error is not None:
        return error
    deadline = None if options.timeout_ms is None else time.monotonic() + options.timeout_ms / 1000.0
    if options.expect_view_hash is not None:
        stale = await _check_view_hash(options.expect_view_hash, client)
        if stale is not None:
            return stale
    envelopes: list[call_path.Envelope] = []
    for index, call in enumerate(calls):
        remaining_ms = (
            options.timeout_ms
            if index == 0 and options.expect_view_hash is None
            else _remaining_ms(deadline, options.timeout_ms)
        )
        if (envelopes and envelopes[-1].stops) or (remaining_ms is not None and remaining_ms < MIN_TIMEOUT_MS):
            envelope: call_path.Envelope = call_path.Result(dict(NOT_REACHED))
        else:
            if options.start is not None:
                options.start(len(envelopes))
            envelope = await call_path.invoke(call["method"], _bounded_params(call, remaining_ms), client)
        envelopes.append(envelope)
        if options.emit is not None:
            options.emit(envelope)
    return call_path.wrap(report(calls, envelopes))


async def run(
    calls: Sequence[Mapping[str, Any]],
    client: HostClient | None = None,
    emit: Emit | None = None,
    start: Start | None = None,
    *,
    expect_view_hash: str | None = None,
) -> call_path.Envelope:
    """The batch's envelope. A front end streaming rows gets start(index) as a call is sent and emit(envelope) for
    every row as it is final, the not_reached ones included."""
    return await _execute(calls, client, _RunOptions(emit=emit, start=start, expect_view_hash=expect_view_hash))


def refuse_call_timeouts(args: Mapping[str, Any]) -> call_path.Error | None:
    """For a front end that leaves every wait to the method's default (MCP): a call's own timeoutMs is refused too,
    as every other validation refusal: one entry per call."""
    calls = args.get("calls")
    if not isinstance(calls, list):
        return None
    refusals = [
        call_path.invalid_params_error("timeoutMs is not accepted here; each call waits for its method's default")
        if isinstance(call, dict) and isinstance(call.get("params"), dict) and "timeoutMs" in call["params"]
        else None
        for call in calls
    ]
    return refused(calls, refusals) if any(refusals) else None


async def handle(client: HostClient | None, args: dict[str, Any], timeout_ms: int) -> dict[str, Any]:
    """The composed method: a refused batch is the call's error (nothing ran), else its result."""
    envelope = await _execute(
        args["calls"],
        client,
        _RunOptions(expect_view_hash=args.get("expectViewHash"), timeout_ms=timeout_ms),
    )
    if isinstance(envelope, call_path.Error):
        raise BridgeError(envelope.error)
    return envelope.result

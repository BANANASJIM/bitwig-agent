"""devices.insert {params}, modulators.insert {params, map} and chains.insert {insert}: create, then configure or fill,
in one call.

The insert, each parameters.set, each modulators.map and the devices.insert that fills a new chain (entry "fill") run
as the standalone calls would, one entry each, under
the batch rule: every step is resolved first, then they run in order and stop at the first that does not succeed.
Once the insert applied, the result keeps the new object's ref and, after a failed step, a next naming the calls
that finish the job on it: the object exists, so repeating the insert would duplicate it. An unknown step may have
happened, so next says to inspect it and never names it among the calls to resend. Nothing is rolled back.
"""

from __future__ import annotations

import dataclasses
import difflib
from collections.abc import Awaitable, Callable, Mapping
from pathlib import PurePath
from typing import Any

from bitwig_agent.errors import NOT_REACHED, BridgeError, not_applied
from bitwig_agent.grid.bundled import device_parameters
from bitwig_agent.protocol import TOOLS
from bitwig_agent.protocol.base import SUCCEEDED, Outcome, ReasonError, shared_verification, worst

MAX_CANDIDATES = 8
PARAMETER_READ = {
    "devices.insert": "parameters.list",
    "modulators.insert": "modulators.get",
    "chains.insert": "chains.list",
}
"""Where the refs of the new object, or of its parameters, are read, by insert method."""
CREATED_STEP = {"chains.insert": "chain"}
"""The entry name of the create step where it is not "insert" (chains.insert's fill step is "fill")."""


@dataclasses.dataclass(frozen=True)
class Call:
    """A resolved configure step: its entry name and the call that makes it."""

    name: str
    method: str
    params: dict[str, Any]


@dataclasses.dataclass(frozen=True)
class Refused:
    """A configure step that cannot be made, and why."""

    name: str
    method: str
    refusal: dict[str, Any]


Step = Call | Refused


Planner = Callable[[Any, dict[str, Any], dict[str, Any], int], Awaitable[list[Step]]]


def refuse_all(extra: Mapping[str, Any], why: dict[str, Any]) -> list[Step]:
    """Every step the request asks for, in run order, refused for one reason."""
    fill = [("fill", "devices.insert")] if "insert" in extra else []
    params = [(f"params.{name}", "parameters.set") for name in extra.get("params", {})]
    maps = [(f"map[{i}]", "modulators.map") for i in range(len(extra.get("map", [])))]
    return [Refused(name, method, why) for name, method in fill + params + maps]


def param_steps(params: Mapping[str, Any], rows: list[Mapping[str, Any]]) -> list[Step]:
    """A parameters.set per name or ref id, resolved against the new object's parameter rows; a missing key or one
    that several rows answer to refuses."""
    settable = [row for row in rows if "ref" in row]
    names = list(dict.fromkeys(str(row.get("name")) for row in settable))
    steps: list[Step] = []
    for name, value in params.items():
        step, method = f"params.{name}", "parameters.set"
        hits = [row["ref"] for row in settable if name in (row.get("name"), row["ref"]["id"])]
        if len(hits) == 1:
            steps.append(Call(step, method, {"target": hits[0], "value": value}))
        elif hits:
            why = not_applied("ambiguous_name", f"{len(hits)} parameters answer to {name!r}.", candidates=hits)
            steps.append(Refused(step, method, why))
        else:
            close = difflib.get_close_matches(name, names, MAX_CANDIDATES, 0.5) or names[:MAX_CANDIDATES]
            steps.append(
                Refused(
                    step,
                    method,
                    not_applied("unknown_name", f"No parameter has the name or id {name!r}.", candidates=close),
                )
            )
    return steps


async def device_steps(client: Any, created: dict[str, Any], extra: dict[str, Any], timeout_ms: int) -> list[Step]:
    try:
        listed = await client.call("parameters.list", {"target": created["ref"]}, timeout_ms)
    except BridgeError as exc:
        return refuse_all(extra, not_applied(exc.error["reason"], exc.error["message"], error=exc.error))
    return param_steps(extra["params"], listed["parameters"])


async def modulator_steps(client: Any, created: dict[str, Any], extra: dict[str, Any], timeout_ms: int) -> list[Step]:
    """Controls resolve against the row the insert returned; the new modulator is every mapping's source."""
    steps = param_steps(extra.get("params", {}), created["modulator"]["parameters"])
    return steps + [
        Call(f"map[{i}]", "modulators.map", {"source": created["ref"], **mapping})
        for i, mapping in enumerate(extra.get("map", []))
    ]


async def chain_steps(client: Any, created: dict[str, Any], extra: dict[str, Any], timeout_ms: int) -> list[Step]:
    """The new chain is filled by a devices.insert into it."""
    return [Call("fill", "devices.insert", {"to": created["ref"], "insert": extra["insert"]})]


async def run(client: Any, step: Call, timeout_ms: int) -> dict[str, Any]:
    """The step's entry: the call's own result, or its error (nothing changed) as not_applied with that reason."""
    try:
        return {"step": step.name, **await client.call(step.method, step.params, timeout_ms)}
    except BridgeError as exc:
        return {"step": step.name, **not_applied(exc.error["reason"], exc.error["message"], error=exc.error)}
    except ValueError as exc:  # a ref the host returned fails the client's own validation
        return {"step": step.name, **not_applied("invalid_params", str(exc))}


async def execute(client: Any, steps: list[Step], timeout_ms: int) -> list[dict[str, Any]]:
    """Nothing runs when a step was refused; otherwise in order, up to the first step that does not succeed."""
    calls = [step for step in steps if isinstance(step, Call)]
    if len(calls) < len(steps):
        return [{"step": s.name, **(s.refusal if isinstance(s, Refused) else NOT_REACHED)} for s in steps]
    entries: list[dict[str, Any]] = []
    for step in calls:
        stopped = entries and Outcome(entries[-1]["outcome"]) not in SUCCEEDED
        entries.append({"step": step.name, **NOT_REACHED} if stopped else await run(client, step, timeout_ms))
    return entries


def finish_hint(method: str, created: dict[str, Any], steps: list[Step], entries: list[dict[str, Any]]) -> str:
    """The calls that finish the job on the object the insert created."""
    if Outcome(created["outcome"]) is Outcome.ALREADY_MATCHED:
        return f"{method} found it already there, so nothing ran on it: finish with {steps[0].method} on its ref if you still want it."
    if Outcome(created["outcome"]) is not Outcome.APPLIED:
        return str(created.get("next", f"Inspect with {TOOLS[method].inspect} before any further write."))
    read = PARAMETER_READ[method] if "ref" in created else TOOLS[method].inspect
    open_steps = [(s, e) for s, e in zip(steps, entries, strict=True) if Outcome(e["outcome"]) not in SUCCEEDED]
    unknown = [s for s, e in open_steps if e["outcome"] == Outcome.UNKNOWN]
    rest = [s for s, e in open_steps if e["outcome"] != Outcome.UNKNOWN]
    found = "its ref is in this result" if "ref" in created else f"it was not identified: find it with {read}"
    hint = f"{method} applied and {found}; do not repeat {method}."
    undone = [e["step"] for e in entries if restored_value(e)]
    if undone:
        hint += f" Put back to their value before the write (a new object's own default): {', '.join(undone)}."
    for step in unknown:
        hint += f" {step.name} is unknown: inspect with {TOOLS[step.method].inspect} before any further write; never resend it."
    if not rest:
        return hint
    calls = " and ".join(dict.fromkeys(s.method for s in rest))  # in run order
    refs = (
        f"refs: parameters[].ref, or from {read}"
        if any(s.name.startswith("params.") for s in rest)
        else f"refs from {read}"
    )
    return f"{hint} Not done: {', '.join(s.name for s in rest)}; finish with {calls} on the new object ({refs})."


def restored_value(entry: Mapping[str, Any]) -> bool:
    """A display write that missed and was put back: the parameter holds its value from before the write."""
    return bool(entry.get("displayWrite", {}).get("restored"))


def parameter_outcome(step: str, entry: dict[str, Any], requested: Mapping[str, Any]) -> dict[str, Any]:
    """One `params` key's outcome: what was asked, what the write showed, the value it ended on when that is known."""
    name = step.removeprefix("params.")
    field = entry.get("fields", {}).get("value", {})
    item: dict[str, Any] = {"name": name, "outcome": entry["outcome"], "requested": requested[name]}
    for key in ("ref", "verification", "reason"):
        if key in entry:
            item[key] = entry[key]
    if "observed" in field:
        item["observed"] = field["observed"]
    written = Outcome(entry["outcome"])
    if written in SUCCEEDED:
        item["final"] = field.get("observed", item["requested"])
    write = entry.get("displayWrite", {})
    if "restored" in write:
        item["restored"] = write["restored"]
        if write["restored"] and "originalNormalized" in write:
            item["final"] = {"value": write["originalNormalized"]}
    return item


def parameter_outcomes(entries: list[dict[str, Any]], requested: Mapping[str, Any]) -> list[dict[str, Any]]:
    return [parameter_outcome(e["step"], e, requested) for e in entries if e["step"].startswith("params.")]


def report(
    method: str, created: dict[str, Any], steps: list[Step], entries: list[dict[str, Any]], requested: Mapping[str, Any]
) -> dict[str, Any]:
    """Outcome the worst entry, verification by the leaf rule, whether the object exists, the new ref, each `params`
    key's own outcome, and the next that finishes the job."""
    every = [{"step": CREATED_STEP.get(method, "insert"), **created}, *entries]
    outcome = worst(entry["outcome"] for entry in every)
    result: dict[str, Any] = {"outcome": outcome.value}
    if Outcome(created["outcome"]) is Outcome.APPLIED:
        result["created"] = True
    shared = shared_verification(every) if outcome is Outcome.APPLIED else None
    if shared is not None:
        result["verification"] = shared.value
    if "ref" in created:
        result["ref"] = created["ref"]
    if parameters := parameter_outcomes(entries, requested):
        result["parameters"] = parameters
    if outcome not in SUCCEEDED:
        failed = [e for e in every if Outcome(e["outcome"]) not in SUCCEEDED]
        result["reason"] = next((e for e in failed if e["reason"] != "not_reached"), failed[0])["reason"]
        result["next"] = finish_hint(method, created, steps, entries)
    return result | {"entries": every}


async def insert_then(
    planner: Planner, method: str, client: Any, args: dict[str, Any], timeout_ms: int
) -> dict[str, Any]:
    spec = TOOLS[method]
    composed = spec.model.model_fields.keys() - spec.host_model.model_fields.keys()
    extra: dict[str, Any] = {key: args.pop(key) for key in sorted(composed) if key in args}
    # an error from the insert changed nothing: it stays the call's error
    created: dict[str, Any] = await client.call(method, args, timeout_ms)
    if not extra:
        return created
    outcome = Outcome(created["outcome"])
    if outcome is Outcome.APPLIED and "ref" in created:
        steps = await planner(client, created, extra, timeout_ms)
    elif outcome is Outcome.ALREADY_MATCHED:
        steps = refuse_all(
            extra, not_applied("target_exists", f"{method} found it already there; nothing was added to it.")
        )
    else:
        steps = refuse_all(extra, NOT_REACHED)
    return report(method, created, steps, await execute(client, steps, timeout_ms), extra.get("params", {}))


async def refuse_unknown_names(client: Any, args: dict[str, Any], timeout_ms: int) -> None:
    insert = args["insert"]
    if "params" not in args or insert["kind"] != "file" or not insert["path"].endswith(".bwdevice"):
        return
    status = await client.call("status", {"detail": "full"}, timeout_ms)
    file = PurePath(insert["path"]).name
    known = device_parameters(status["grid"].get("hostVersion")).get(file)
    if known is None:
        return
    unknown = [key for key in args["params"] if key not in known["names"] + known["ids"]]
    if unknown:
        close = (
            difflib.get_close_matches(unknown[0], known["names"], MAX_CANDIDATES, 0.5)
            or known["names"][:MAX_CANDIDATES]
        )
        has = f"Names it has include: {', '.join(close)}." if close else "It has no parameters."
        raise ReasonError(
            "unknown_name",
            f"{file} has no parameter named {', '.join(map(repr, unknown))}; nothing was inserted. {has}",
            "devices.catalog {query, parameters: true} lists a device's parameter names; repeat devices.insert with those.",
        )


FX_LAYER_NOTE = (
    "A new FX Layer includes an empty Layer 1 passing dry signal at 0 dB; "
    "inspect or mute it with chains.list and chains.set."
)


def _is_fx_layer(insert: Mapping[str, Any], result: Mapping[str, Any]) -> bool:
    if insert.get("kind") == "file":
        name = PurePath(str(insert.get("path", ""))).name
        if name.lower().endswith(".bwpreset"):
            return False
        if name == "FX Layer.bwdevice":
            return True
    ref = result.get("ref")
    return isinstance(ref, Mapping) and ref.get("name") == "FX Layer"


async def devices_insert(client: Any, args: dict[str, Any], timeout_ms: int) -> dict[str, Any]:
    await refuse_unknown_names(client, args, timeout_ms)
    insert = args["insert"]
    result = await insert_then(device_steps, "devices.insert", client, args, timeout_ms)
    if (result.get("created") or result.get("outcome") == Outcome.APPLIED) and _is_fx_layer(insert, result):
        return {**result, "note": FX_LAYER_NOTE}
    return result


async def modulators_insert(client: Any, args: dict[str, Any], timeout_ms: int) -> dict[str, Any]:
    return await insert_then(modulator_steps, "modulators.insert", client, args, timeout_ms)


async def chains_insert(client: Any, args: dict[str, Any], timeout_ms: int) -> dict[str, Any]:
    """Bitwig renames a chain after the file it is filled with: the filled device's ref carries the chain as read then,
    and it replaces the chain entry's earlier ref too."""
    filling = "insert" in args  # insert_then takes it out of args
    result = await insert_then(chain_steps, "chains.insert", client, args, timeout_ms)
    if filling and result["entries"][1]["outcome"] == Outcome.APPLIED:
        result["ref"] = result["entries"][0]["ref"] = result["entries"][1]["ref"]["chain"]
    return result

import dataclasses
import difflib
import json
from collections.abc import Iterator
from typing import Any

from pydantic import ValidationError

from bitwig_agent.protocol import (
    actions,
    analysis,
    arranger,
    audio,
    automation,
    batch,
    clips,
    devices,
    diagnostics,
    grid,
    grid_workflow,
    launcher,
    markers,
    modulators,
    parameters,
    presets,
    project,
    recovery,
    render,
    routing,
    sampler,
    scenes,
    song,
    tracks,
    transport,
)
from bitwig_agent.protocol.annotations import resolve
from bitwig_agent.protocol.base import Outcome, ToolSpec
from bitwig_agent.protocol.capabilities import CAPABILITIES, PARTIAL, check_capabilities
from bitwig_agent.protocol.refs import ArrangerClipRef, SceneRef, tag

_DOMAINS = (
    project,
    analysis,
    song,
    diagnostics,
    recovery,
    tracks,
    markers,
    routing,
    transport,
    devices,
    parameters,
    presets,
    sampler,
    grid,
    grid_workflow,
    modulators,
    launcher,
    clips,
    scenes,
    arranger,
    automation,
    render,
    audio,
    actions,
    batch,
)


INSPECT: dict[str, str] = {
    "project.save": "status",
    "project.saveAs": "status",
    "project.open": "status",
    "project.activateEngine": "status",
    "project.key.set": "project.key.get",
    "ack": "status",
    "tracks.set": "tracks.get",
    "tracks.sends.set": "tracks.get",
    "tracks.select": "tracks.get",
    "tracks.insert": "tracks.list",
    "tracks.group": "tracks.list",
    "tracks.delete": "tracks.list",
    "tracks.duplicate": "tracks.list",
    "tracks.convert": "tracks.get",
    "tracks.ungroup": "tracks.list",
    "tracks.routing.set": "tracks.routing.get",
    "tracks.bounce": "jobs.get",
    "export.audio": "jobs.get",
    "export.midi": "status",
    "presets.save": "status",
    "devices.sampler.slices.insert": "devices.sampler.get",
    "devices.sampler.slices.move": "devices.sampler.get",
    "devices.sampler.slices.delete": "devices.sampler.get",
    "devices.sampler.slicing.set": "devices.sampler.get",
    "devices.sampler.load": "devices.sampler.get",
    "devices.sampler.zones.set": "devices.sampler.get",
    "devices.sampler.set": "devices.sampler.get",
    "markers.insert": "markers.list",
    "markers.set": "markers.list",
    "markers.delete": "markers.list",
    "devices.sidechain.set": "devices.sidechain.get",
    "transport.set": "transport.get",
    "chains.set": "chains.list",
    "chains.insert": "chains.list",
    "devices.set": "devices.get",
    "devices.select": "devices.get",
    "devices.insert": "devices.list",
    "devices.delete": "devices.list",
    "devices.move": "devices.list",
    "devices.duplicate": "devices.list",
    "devices.replace": "devices.list",
    "devices.remote.define": "devices.remote.get",
    "devices.remote.delete": "devices.remote.get",
    "parameters.set": "parameters.list",
    "grid.parameters.set": "grid.get",
    "grid.voicing.set": "grid.voicing.get",
    "grid.modules.insert": "grid.get",
    "grid.modules.replace": "grid.get",
    "grid.modules.set": "grid.get",
    "grid.modules.move": "grid.get",
    "grid.modules.delete": "grid.get",
    "grid.connections.set": "grid.get",
    "modulators.insert": "modulators.list",
    "modulators.delete": "modulators.list",
    "modulators.map": "modulators.get",
    "modulators.unmap": "modulators.get",
    "modulators.steps.set": "modulators.get",
    "launcher.stop": "launcher.list",
    "launcher.returnToArrangement": "launcher.list",
    "clips.insert": "launcher.list",
    "clips.import": "launcher.list",
    "clips.delete": "launcher.list",
    "clips.copy": "launcher.list",
    "clips.move": "arranger.list",
    "clips.set": "clips.get",
    "clips.launch": "clips.get",
    "clips.record": "launcher.list",
    "clips.transpose": "clips.get",
    "clips.quantize": "clips.get",
    "clips.transform": "clips.get",
    "clips.duplicate": "launcher.list",
    "clips.slice": "tracks.list",
    "clips.stretch": "clips.get",
    "clips.fades.set": "arranger.list",
    "clips.pitch": "clips.get",
    "clips.consolidate": "arranger.list",
    "clips.gain": "clips.get",
    "clips.split": "arranger.list",
    "arranger.time": "arranger.list",
    "arranger.selection.set": "arranger.selection.get",
    "notes.get": "clips.get",
    "notes.set": "clips.get",
    "scenes.insert": "scenes.list",
    "scenes.set": "scenes.list",
    "scenes.launch": "scenes.list",
    "scenes.duplicate": "scenes.list",
    "scenes.delete": "scenes.list",
    "automation.points.set": "automation.points.get",
    "automation.clips.insert": "automation.points.get",
    "actions.invoke": "context.get",
    "dialog.answer": "status",
}
"""By host write, the read method an `unknown` result points at: the place to look before another write.

For a write that takes launcher and arranger targets this is the launcher read; `inspect_for` swaps it per request."""

PLACE_READS = {ArrangerClipRef.TAG: "arranger.list", SceneRef.TAG: "scenes.list"}
"""Where a write that lands off the launcher slots is read, by the tag of the place it lands on."""
LAUNCHER_READS = frozenset({"clips.get", "launcher.list"})
EVERY_TRACK = "tracks.list, then launcher.list for each track"
"""A write on "all" tracks has no single read: launcher.list takes one track."""


def with_inspect(specs: dict[str, ToolSpec], table: dict[str, str]) -> dict[str, ToolSpec]:
    """The specs with each host write's `inspect` set from `table`; every write needs a host read."""
    stray = table.keys() - specs.keys()
    if stray:
        raise ValueError(f"INSPECT names unknown methods: {sorted(stray)}")
    out = dict(specs)
    for name, spec in specs.items():
        write = spec.host and not spec.read_only
        target = table.get(name)
        if write and target is None:
            raise ValueError(f"Host write without an inspect method: {name}")
        if target is None:
            continue
        if not write:
            raise ValueError(f"INSPECT names a method that is not a host write: {name}")
        if target not in specs or not specs[target].host or not specs[target].read_only:
            raise ValueError(f"{name} inspects {target}, which is not a host read")
        out[name] = dataclasses.replace(spec, inspect=target)
    return out


def _places(params: dict[str, Any]) -> list[dict[str, Any]]:
    """The objects a write names, the one it lands on first (`to`, then `target`, `targets`, `from`)."""
    found = [params.get("to"), params.get("target"), *params.get("targets", ()), params.get("from")]
    return [value for value in found if isinstance(value, dict)]


def _refs(value: Any) -> Iterator[dict[str, Any]]:
    """Every ref inside value, outermost first: the owner of a parameter, the track of a device."""
    if isinstance(value, dict):
        if "kind" in value:
            yield value
        value = list(value.values())
    if isinstance(value, list):
        for item in value:
            yield from _refs(item)


def inspect_for(method: str, params: dict[str, Any]) -> str:
    """The read an unknown result of this request points at, with the arguments that show its own target."""
    read = TOOLS[method].inspect
    if read is None:
        raise ValueError(f"{method} is not a host write")
    if params.get("target") == "all":
        return EVERY_TRACK
    places = _places(params)
    if read in LAUNCHER_READS and places:
        # A destination without a kind is an arranger position: the arranger holds what it adds.
        place_tag = tag(places[0]) or (ArrangerClipRef.TAG if "start" in places[0] else None)
        read = PLACE_READS.get(place_tag or "", read)
    args: dict[str, Any] = {}
    if read == "clips.get":
        args = {"target": places[0]}
    else:
        for candidate in _refs([params.get(key) for key in ("target", "targets", "source", "to")]):
            try:
                TOOLS[read].model.model_validate({"target": candidate})
            except ValidationError:
                continue
            args = {"target": candidate}
            break
    return f"{read} {json.dumps(args, separators=(',', ':'))}" if args else read


ROW_WRITERS = frozenset({"presets.audition"})
"""Writes that still list records: each row is one of the call's own temporary tracks, added and deleted inside the call."""


def changes_content(name: str, spec: ToolSpec) -> bool:
    """Whether a call can change the project's content (a read that only selects, like notes.get, does not)."""
    hints = resolve(name, spec.annotations)
    return hints.destructive or not hints.idempotent


def _collect() -> dict[str, ToolSpec]:
    specs: dict[str, ToolSpec] = {}
    for domain in _DOMAINS:
        duplicated = specs.keys() & domain.SPECS.keys()
        if duplicated:
            raise ValueError(f"Tools declared twice: {sorted(duplicated)}")
        specs.update(domain.SPECS)
    writes = [
        name
        for name, spec in specs.items()
        if (spec.records or spec.views) and changes_content(name, spec) and name not in ROW_WRITERS
    ]
    if writes:
        raise ValueError(f"Only reads declare a record list or a text view: {writes}")
    check_capabilities(specs, CAPABILITIES, PARTIAL)
    return with_inspect(specs, INSPECT)


TOOLS: dict[str, ToolSpec] = _collect()


CLIENT_SIDE = frozenset(name for name, spec in TOOLS.items() if not spec.host)
COMPOSED = CLIENT_SIDE | {name for name, spec in TOOLS.items() if spec.wire}
"""Methods the client runs itself: the client-side tools, and the host writes it composes with configure steps."""


HOST_WRITES = frozenset(
    name for name, spec in TOOLS.items() if spec.host and not spec.read_only and name != "notes.get"
)
"""Completed host writes carry an outcome. notes.get can select a clip, but its successful result is a read."""
JOB_WRITES = frozenset({"export.audio", "tracks.bounce", "project.save", "project.saveAs"})


def validate_host_outcome(method: str, result: dict[str, Any]) -> None:
    """Reject an unsettled write unless the host returned a running handle for that call."""
    if method not in HOST_WRITES:
        return
    job = result.get("job")
    if isinstance(job, dict) and job.get("state") == "running":
        job_id = job.get("id")
        if (
            method in JOB_WRITES
            and job.get("method") == method
            and isinstance(job_id, str)
            and job_id.strip()
            and "outcome" not in result
        ):
            return
        raise ValueError(f"{method} returned an invalid running job")
    if result.get("outcome") not in tuple(Outcome):
        raise ValueError(f"{method} returned a missing or invalid write outcome")


MAX_SUGGESTIONS = 3
READ_VERBS = frozenset({"read", "fetch", "show"})


def suggest_methods(method: str) -> list[str]:
    """The close spelling of method (a read verb as get), unless it has another verb: then the same verb under other
    resources."""
    resource, _, verb = method.rpartition(".")
    if verb in READ_VERBS:
        method, verb = f"{resource}.get", "get"
    exposed = [name for name, spec in TOOLS.items() if spec.expose]
    close = difflib.get_close_matches(method, exposed, n=1, cutoff=0.6)
    if close and close[0].rpartition(".")[2] == verb:
        return close
    same_verb = [name for name in exposed if name.rpartition(".")[2] == verb and name != method]
    return same_verb[:MAX_SUGGESTIONS] or close


def unknown_method_message(method: str) -> str:
    names = suggest_methods(method)
    hint = f" (did you mean {', '.join(names[:-1])} or {names[-1]}?)" if len(names) > 1 else ""
    hint = hint or (f" (did you mean {names[0]}?)" if names else "")
    return f"Unknown method: {method}{hint}. Call help to list the available methods."


def validate_call(method: str, arguments: dict[str, Any], *, host: bool = False) -> tuple[dict[str, Any], int]:
    """The arguments as the tool takes them, or with host=True as the extension receives them."""
    if method not in TOOLS:
        raise ValueError(unknown_method_message(method))
    spec = TOOLS[method]
    args: Any = (spec.host_model if host else spec.model).model_validate(arguments)
    return args.model_dump(exclude={"timeoutMs"}, exclude_unset=True, by_alias=True), args.timeoutMs

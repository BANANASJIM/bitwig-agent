"""Other paths to the same goal, offered with a refusal that changed nothing; docs/recipes.md is the human-readable map."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass
from typing import Any


@dataclass(frozen=True)
class Alternative:
    methods: tuple[str, ...]
    """The methods the other path calls, in order."""
    steps: str
    """How to take it."""
    cost: str
    """What it costs or loses against the refused call."""
    verify: str
    """How its result is confirmed."""

    def as_json(self) -> dict[str, Any]:
        return asdict(self) | {"methods": list(self.methods)}


@dataclass(frozen=True)
class Rule:
    method: str
    reasons: frozenset[str]
    applies: Callable[[Mapping[str, Any]], bool]
    """Whether the refused call's own arguments ask for what the alternatives give."""
    alternatives: tuple[Alternative, ...]
    message: str = ""
    """Text the refusal's message must contain, where the reason alone covers other refusals too."""


def _display_value(args: Mapping[str, Any]) -> bool:
    """A {display} write to a host parameter: a modulator control's refusal names its own form ({label})."""
    value, target = args.get("value"), args.get("target")
    owner = target.get("owner") if isinstance(target, Mapping) else None
    modulator = isinstance(owner, Mapping) and owner.get("kind") == "modulator"
    return isinstance(value, Mapping) and "display" in value and not modulator


def _realtime(args: Mapping[str, Any]) -> bool:
    return "realtime" in args


def _arranger_start(args: Mapping[str, Any]) -> bool:
    target = args.get("target")
    return "start" in args and isinstance(target, Mapping) and "lane" in target


def _wrap(args: Mapping[str, Any]) -> bool:
    return "wrap" in str(args.get("op", "")).lower()


def _new_zone(args: Mapping[str, Any]) -> bool:
    expect, index = args.get("expect"), args.get("index")
    count = expect.get("count") if isinstance(expect, Mapping) else None
    return type(index) is int and type(count) is int and index >= count


def _always(_: Mapping[str, Any]) -> bool:
    return True


def _group_targets(args: Mapping[str, Any]) -> bool:
    return bool(args.get("targets"))


NORMALIZED_VALUE = Alternative(
    ("parameters.list", "parameters.set"),
    "Read the parameter's value and display with parameters.list, then write a normalized value 0..1 and step it "
    "until fields.value.observed.display shows what you want. A stepped parameter takes its numbered step as a "
    'display ("2 oct"); a text step ("LP 24") takes the value it is read at, or one option value where the read '
    "carries options.",
    "You search the value yourself: the display is reached by reading it back after each write, not solved, and is "
    "as close as your steps. Works while the transport plays.",
    "Each write's fields.value.observed {value, display} (native_readback where the host has a name table).",
)
OFFLINE_EXPORT = Alternative(
    ("export.audio",),
    "Call export.audio without realtime: Bitwig renders the range offline.",
    "Not a real-time pass: the audio is the same for Bitwig's own devices and plug-ins, but external audio paths "
    "(hardware through Hardware Instrument or HW FX) need Bitwig's real-time export, which this toolkit does not "
    "offer.",
    "The result's files read back (file_readback); audio.analyze a file to measure it.",
)
TRIM_START = Alternative(
    ("clips.split", "clips.delete"),
    "With the transport stopped and the project settled (both calls need it), clips.split the arranger clip at the "
    "new start, then clips.delete the first part (the clip's own ref); the second part, created[0] of the split, "
    "keeps its content at the same time.",
    "Only moves the start later: what lies before the cut is deleted, and nothing moves the start earlier (Bitwig "
    "does that only as a GUI drag). The kept part has a new ref.",
    "Both calls read back natively (native_readback); arranger.list shows the clip starting at the cut, its end "
    "unchanged.",
)
AUTOMATION_CLIP = Alternative(
    ("automation.points.get", "automation.clips.insert"),
    "For each parameter lane to wrap, automation.clips.insert with scope {automationClip: {start, length}} creates "
    "an arranger automation clip there (Bitwig's Insert Clip); automation.points.set with that scope writes into it. "
    "Observed on 6.1.7 and 6.1.4 (PROTOCOL.md, Arranger automation clips): the lane's automation over the range is "
    "copied into the clip and the lane outside it plays as before.",
    "One parameter per call (find the lanes with automation.points.get); a range overlapping another automation clip "
    "is refused as overlap.",
    "The result's points and lane {count, pointsHash} (native_readback); automation.points.get with that scope.",
)
SLICE_TO_MULTISAMPLE = Alternative(
    ("clips.slice", "devices.sampler.get", "devices.sampler.zones.set"),
    "clips.slice an audio clip with to:multisample: a new track gets a Sampler with one zone per slice and a note "
    "clip that plays them; then edit each zone with devices.sampler.zones.set.",
    "Makes a new track and Sampler from one audio clip; it does not add zones to an existing Sampler, and zones "
    "cannot be removed. Its zones do not key-track until zones.set keyTracking:true. Not yet in a native "
    "verification record.",
    "devices.sampler.get on the new Sampler lists the zones (this path is not yet natively verified).",
)
ROUTE_TO_BUS = Alternative(
    ("tracks.routing.get", "tracks.routing.set"),
    "Pick an existing audio or group track as the bus (tracks.list), read a layer's routing with tracks.routing.get, "
    "then tracks.routing.set its output to the bus; repeat per layer. The group folder itself cannot be made while "
    "the tree is incomplete.",
    "The layers stay where they are and are not folded in a group: they share a bus, not a folder. Needs the "
    "transport stopped.",
    "Each call's fields.output readback (native_readback); tracks.routing.get shows the output.",
)

RULES: tuple[Rule, ...] = (
    Rule(
        "parameters.set",
        frozenset({"unsupported_unit", "not_observed", "readback_mismatch", "deadline", "unsafe_state"}),
        _display_value,
        (NORMALIZED_VALUE,),
    ),
    Rule(
        "tracks.group",
        frozenset({"unsupported_scope"}),
        _group_targets,
        (ROUTE_TO_BUS,),
        message="group_parent_ambiguous",
    ),
    Rule("export.audio", frozenset({"invalid_params"}), _realtime, (OFFLINE_EXPORT,)),
    Rule("clips.set", frozenset({"invalid_params"}), _arranger_start, (TRIM_START,)),
    Rule("arranger.time", frozenset({"invalid_params"}), _wrap, (AUTOMATION_CLIP,)),
    Rule("devices.sampler.zones.set", frozenset({"invalid_params"}), _new_zone, (SLICE_TO_MULTISAMPLE,)),
    Rule(
        "devices.sampler.zones.set",
        frozenset({"invalid_target"}),
        _always,
        (SLICE_TO_MULTISAMPLE,),
        message="does not play a multisample",
    ),
)
"""Only paths that work today; each names the reasons it answers, and the server never takes one on its own."""


def alternatives_for(method: str, args: Mapping[str, Any], refusal: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The other paths for a refusal of method (its reason and message), given the refused call's arguments."""
    reason, message = refusal.get("reason"), str(refusal.get("message", ""))
    return [
        alternative.as_json()
        for rule in RULES
        if rule.method == method and reason in rule.reasons and rule.message in message and rule.applies(args)
        for alternative in rule.alternatives
    ]

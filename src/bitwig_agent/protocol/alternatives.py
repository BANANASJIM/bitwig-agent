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


def _display_value(args: Mapping[str, Any]) -> bool:
    value = args.get("value")
    return isinstance(value, Mapping) and "display" in value


def _given(*keys: str) -> Callable[[Mapping[str, Any]], bool]:
    return lambda args: any(key in args for key in keys)


def _wrap(args: Mapping[str, Any]) -> bool:
    return "wrap" in str(args.get("op", "")).lower()


def _new_zone(args: Mapping[str, Any]) -> bool:
    expect, index = args.get("expect"), args.get("index")
    count = expect.get("count") if isinstance(expect, Mapping) else None
    return type(index) is int and type(count) is int and index >= count


def _always(_: Mapping[str, Any]) -> bool:
    return True


NORMALIZED_VALUE = Alternative(
    ("parameters.list", "parameters.set"),
    "Read the parameter's value and display with parameters.list, then write a normalized value 0..1 and step it "
    "until fields.value.observed.display shows what you want.",
    "You search the value yourself: the display is reached by reading it back after each write, not solved, and is "
    "as close as your steps. Works while the transport plays.",
    "Each write's fields.value.observed {value, display} (native_readback where the host has a name table).",
)
OFFLINE_EXPORT = Alternative(
    ("export.audio",),
    "Call export.audio without the real-time flag: Bitwig renders the range offline.",
    "Not a real-time pass: the audio is the same for Bitwig's own devices and plug-ins, but external audio paths "
    "(hardware through Hardware Instrument or HW FX) need Bitwig's real-time export, which this toolkit does not "
    "offer.",
    "The result's files read back (file_readback); audio.analyze a file to measure it.",
)
TRIM_START = Alternative(
    ("clips.split", "clips.delete"),
    "clips.split the arranger clip at the new start, then clips.delete the first part (the clip's own ref); the "
    "second part, created[0] of the split, keeps its content at the same time.",
    "Only moves the start later: what lies before the cut is deleted, and nothing moves the start earlier (Bitwig "
    "does that only as a GUI drag). The kept part has a new ref.",
    "Both calls read back natively (native_readback); arranger.list shows the clip starting at the cut, its end "
    "unchanged.",
)
AUTOMATION_CLIP = Alternative(
    ("automation.points.get", "automation.clips.insert"),
    "For each parameter lane to wrap, automation.clips.insert with scope {automationClip: {start, length}}: Bitwig's "
    "Insert Clip copies the lane's automation over that range into a new arranger automation clip and keeps the lane "
    "outside it playing as before.",
    "One parameter per call (find the lanes with automation.points.get); an existing automation clip in the range is "
    "refused as overlap.",
    "The result's points and lane {count, pointsHash} (native_readback); automation.points.get with that scope.",
)
SLICE_TO_MULTISAMPLE = Alternative(
    ("clips.slice", "devices.sampler.get", "devices.sampler.zones.set"),
    "clips.slice an audio clip with to:multisample: a new track gets a Sampler with one zone per slice and a note "
    "clip that plays them; then edit each zone with devices.sampler.zones.set.",
    "Makes a new track and Sampler from one audio clip; it does not add zones to an existing Sampler, and zones "
    "cannot be removed. Its zones do not key-track until zones.set keyTracking:true.",
    "devices.sampler.get on the new Sampler lists the zones (native_readback); the result names the note clip.",
)

RULES: tuple[Rule, ...] = (
    Rule(
        "parameters.set",
        frozenset({"unsupported_unit", "not_observed", "readback_mismatch", "deadline", "unsafe_state"}),
        _display_value,
        (NORMALIZED_VALUE,),
    ),
    Rule("export.audio", frozenset({"invalid_params"}), _given("realtime", "realTime"), (OFFLINE_EXPORT,)),
    Rule("clips.set", frozenset({"invalid_params"}), _given("start"), (TRIM_START,)),
    Rule("arranger.time", frozenset({"invalid_params"}), _wrap, (AUTOMATION_CLIP,)),
    Rule("devices.sampler.zones.set", frozenset({"invalid_params"}), _new_zone, (SLICE_TO_MULTISAMPLE,)),
    Rule("devices.sampler.zones.set", frozenset({"invalid_target"}), _always, (SLICE_TO_MULTISAMPLE,)),
)
"""Only paths that work today; each names the reasons it answers, and the server never takes one on its own."""


def alternatives_for(method: str, args: Mapping[str, Any], reason: str | None) -> list[dict[str, Any]]:
    """The other paths for a refusal of method with this reason, given the refused call's arguments."""
    return [
        alternative.as_json()
        for rule in RULES
        if rule.method == method and reason in rule.reasons and rule.applies(args)
        for alternative in rule.alternatives
    ]

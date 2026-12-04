"""Refusals name the other paths to their goal (PROTOCOL.md "Alternatives"); the table only names paths that exist."""

import asyncio
from pathlib import Path
from typing import Any

import pytest

from bitwig_agent.core.invoke import Error, Result, invoke
from bitwig_agent.errors import BridgeError, bridge_error
from bitwig_agent.protocol import TOOLS
from bitwig_agent.protocol.alternatives import RULES, alternatives_for
from bitwig_agent.protocol.base import REASONS
from bitwig_agent.protocol.launcher import ARRANGER_CLIP_REF, CLIP_REF
from bitwig_agent.protocol.parameters import PARAMETER_REF

RECIPES = (Path(__file__).parents[1] / "docs" / "recipes.md").read_text(encoding="utf-8")
DISPLAY = {"target": PARAMETER_REF, "value": {"display": "-3 dB"}}


class Host:
    """Answers every call with one result, or raises one host error."""

    def __init__(self, answer: dict[str, Any] | BridgeError):
        self.answer = answer

    async def call(self, method, params, timeout_ms=5000):
        if isinstance(self.answer, BridgeError):
            raise self.answer
        return dict(self.answer)


def call(method: str, args: dict[str, Any], answer: dict[str, Any] | BridgeError | None = None):
    host: Any = Host(answer or {"outcome": "applied"})
    return asyncio.run(invoke(method, args, host))


def offered(envelope) -> list[str]:
    body = envelope.error if isinstance(envelope, Error) else envelope.result
    return [method for alternative in body.get("alternatives", []) for method in alternative["methods"]]


def example(method: str, **changes: Any) -> dict[str, Any]:
    return {**TOOLS[method].examples[0], **changes}


@pytest.mark.parametrize("rule", RULES, ids=lambda rule: rule.method)
def test_every_rule_names_exposed_methods_known_reasons_and_a_recipe(rule):
    assert TOOLS[rule.method].expose
    assert rule.reasons <= REASONS.keys()
    for alternative in rule.alternatives:
        assert all(TOOLS[method].expose for method in alternative.methods)
        assert alternative.steps
        assert alternative.cost
        assert alternative.verify
        assert all(f"`{method}`" in RECIPES for method in alternative.methods), alternative.methods


@pytest.mark.parametrize(
    ("method", "args", "expected"),
    [
        ("export.audio", example("export.audio", realtime=True), ["export.audio"]),
        ("clips.set", {"target": ARRANGER_CLIP_REF, "start": 68}, ["clips.split", "clips.delete"]),
        ("arranger.time", example("arranger.time", op="wrapAsAutomationClip"), ["automation.points.get", "automation.clips.insert"]),
        ("devices.sampler.zones.set", example("devices.sampler.zones.set", index=example("devices.sampler.zones.set")["expect"]["count"]), ["clips.slice", "devices.sampler.get", "devices.sampler.zones.set"]),
    ],
)  # fmt: skip
def test_a_refused_call_that_asks_for_a_missing_capability_names_the_path_that_has_it(method, args, expected):
    envelope = call(method, args)
    assert isinstance(envelope, Error)
    assert envelope.error["code"] == "invalid_params"
    assert offered(envelope) == expected
    assert set(envelope.error["alternatives"][0]) == {"methods", "steps", "cost", "verify"}


@pytest.mark.parametrize(
    ("method", "args"),
    [
        ("export.audio", example("export.audio", bitDepth=12)),
        ("export.audio", example("export.audio", realTime=True)),
        ("clips.set", {"target": CLIP_REF, "start": 4}),
        ("clips.set", {"target": ARRANGER_CLIP_REF, "colour": "#ff0000"}),
        ("arranger.time", example("arranger.time", op="cut")),
        ("devices.sampler.zones.set", example("devices.sampler.zones.set", lowKey=200)),
    ],
)
def test_a_refusal_for_another_mistake_offers_nothing(method, args):
    envelope = call(method, args)
    assert isinstance(envelope, Error)
    assert "alternatives" not in envelope.error


@pytest.mark.parametrize(
    "reason", ["unsupported_unit", "not_observed", "readback_mismatch", "deadline", "unsafe_state"]
)
def test_a_display_write_that_did_not_solve_offers_the_normalized_value(reason):
    result = call("parameters.set", DISPLAY, {"outcome": "not_applied", "reason": reason})
    error = call("parameters.set", DISPLAY, BridgeError(bridge_error(reason, "refused").error))
    assert offered(result) == offered(error) == ["parameters.list", "parameters.set"]


def test_only_a_refusal_that_changed_nothing_offers_alternatives():
    for answer in ({"outcome": "unknown", "reason": "readback_mismatch"}, {"outcome": "applied"}):
        envelope = call("parameters.set", DISPLAY, answer)
        assert isinstance(envelope, Result)
        assert "alternatives" not in envelope.result
    bare = call(
        "parameters.set", {"target": PARAMETER_REF, "value": 0.5}, {"outcome": "not_applied", "reason": "not_observed"}
    )
    assert "alternatives" not in bare.result


def test_a_sampler_without_a_multisample_offers_slicing_one_and_another_device_nothing():
    refusal = BridgeError(bridge_error("invalid_target", "The Sampler does not play a multisample.").error)
    assert offered(call("devices.sampler.zones.set", example("devices.sampler.zones.set"), refusal))[0] == "clips.slice"
    eq = BridgeError(bridge_error("invalid_target", "EQ+ is not a Sampler.").error)
    assert offered(call("devices.sampler.zones.set", example("devices.sampler.zones.set"), eq)) == []


def test_the_sampler_rule_matches_the_text_the_host_sends():
    zone_edit = Path(__file__).parent.parent / "extension/src/main/java/dev/bitwigagent/device/ZoneEdit.java"
    (rule,) = (rule for rule in RULES if rule.method == "devices.sampler.zones.set" and rule.message)
    assert rule.message in zone_edit.read_text(encoding="utf-8")


def test_an_ambiguous_group_parent_offers_routing_to_a_bus_and_another_refusal_nothing():
    args = example("tracks.group")
    ambiguous = BridgeError(
        bridge_error(
            "unsupported_scope",
            "Grouping needs every track's parent observed (group_parent_ambiguous); nothing changed.",
        ).error
    )
    assert offered(call("tracks.group", args, ambiguous)) == ["tracks.routing.get", "tracks.routing.set"]
    adjacent = BridgeError(
        bridge_error("unsupported_scope", "The targets must be adjacent tracks of one parent.").error
    )
    assert offered(call("tracks.group", args, adjacent)) == []
    tree = Path(__file__).parent.parent / "extension/src/main/java/dev/bitwigagent/mix/TrackTree.java"
    (rule,) = (rule for rule in RULES if rule.method == "tracks.group")
    assert rule.message in tree.read_text(encoding="utf-8")


def test_a_batch_entry_carries_its_calls_alternatives():
    envelope = call(
        "batch",
        {"calls": [{"method": "parameters.set", "params": DISPLAY}]},
        {"outcome": "not_applied", "reason": "unsupported_unit"},
    )
    assert offered(Result(envelope.result["entries"][0])) == ["parameters.list", "parameters.set"]


def test_a_call_that_refuses_a_whole_batch_carries_its_alternatives():
    envelope = call("batch", {"calls": [{"method": "export.audio", "params": example("export.audio", realtime=True)}]})
    assert isinstance(envelope, Error)
    assert [a["methods"] for a in envelope.error["entries"][0]["alternatives"]] == [["export.audio"]]


def test_a_modulator_control_refusal_names_its_own_form_not_a_normalized_value():
    target = {"kind": "parameter", "owner": {"kind": "modulator"}, "id": "RATE_MODE"}
    refusal = {"reason": "unsupported_unit", "message": "A modulator option control is written by {label}"}
    assert alternatives_for("parameters.set", {"target": target, "value": {"display": "Beats"}}, refusal) == []
    assert alternatives_for("parameters.set", DISPLAY, refusal) != []


def test_an_unlisted_method_or_reason_has_no_alternatives():
    invalid = {"reason": "invalid_params", "message": "x"}
    assert alternatives_for("tracks.set", {}, invalid) == []
    assert alternatives_for("parameters.set", DISPLAY, {"reason": "target_changed"}) == []
    assert alternatives_for("devices.sampler.zones.set", {"index": 1, "expect": "x"}, invalid) == []

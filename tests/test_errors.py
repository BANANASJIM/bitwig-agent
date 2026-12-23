import asyncio

import pytest

from bitwig_agent.analysis_tree.audio_compare import analyze_params
from bitwig_agent.core import composed
from bitwig_agent.core.invoke import Error, Result, invoke, prepare, stopped
from bitwig_agent.errors import BridgeError, HostChanged, bridge_error, unknown_result
from bitwig_agent.frontends.cli import exit_code
from bitwig_agent.protocol import TOOLS, export_bundle
from bitwig_agent.protocol.base import REASONS, SUCCEEDED, ErrorCode, InputError, Outcome, vocabulary
from bitwig_agent.protocol.registry import INSPECT, with_inspect
from bitwig_agent.protocol.topics import LOOP, OUTCOMES

pytestmark = pytest.mark.anyio


def test_every_reason_belongs_to_one_of_the_ten_codes():
    assert len(ErrorCode) == 10
    assert set(REASONS.values()) <= set(ErrorCode)
    assert vocabulary()["outcomes"] == ["already_matched", "applied", "sent", "not_applied", "unknown"]


def test_success_is_three_outcomes():
    assert {Outcome.ALREADY_MATCHED, Outcome.APPLIED, Outcome.SENT} == SUCCEEDED


def test_an_error_carries_the_code_of_its_reason_and_never_an_outcome():
    error = bridge_error("target_changed", "moved", next="Re-read tracks.list.", track="t").error
    assert error == {
        "code": "stale",
        "reason": "target_changed",
        "message": "moved",
        "next": "Re-read tracks.list.",
        "details": {"track": "t"},
    }
    with pytest.raises(KeyError):
        bridge_error("not_a_reason", "x")


def test_an_unknown_result_names_a_closed_reason():
    assert unknown_result("deadline", "late", next="Inspect.", job="render:1") == {
        "outcome": "unknown",
        "reason": "deadline",
        "message": "late",
        "job": "render:1",
        "next": "Inspect.",
    }
    with pytest.raises(KeyError):
        unknown_result("late", "x")


async def test_a_composed_step_that_may_have_changed_state_returns_its_unknown_result(monkeypatch):
    async def step(client, args, timeout_ms):
        raise HostChanged(unknown_result("job_failed", "pw-link may have run"))

    monkeypatch.setitem(composed.HANDLERS, "audio.analyze", step)
    envelope = await invoke("audio.analyze", {"path": "/tmp/x.wav", "mode": "level"})
    assert isinstance(envelope, Result)
    assert envelope.result["outcome"] == "unknown"
    assert envelope.failed


async def test_failed_follows_the_outcome():
    assert not Result({"tracks": []}).failed
    assert not Result({"outcome": "sent"}).failed
    assert Result({"outcome": "not_applied"}).failed
    assert Error(bridge_error("busy", "x").error).failed


def test_every_host_write_names_the_host_read_an_unknown_result_points_at():
    methods = export_bundle()["methods"]
    for name, spec in TOOLS.items():
        if spec.host and not spec.read_only:
            assert spec.inspect is not None
            assert TOOLS[spec.inspect].host
            assert TOOLS[spec.inspect].read_only
            assert methods[name]["inspect"] == spec.inspect
        else:
            assert spec.inspect is None
            assert methods[name]["inspect"] is None


def test_a_write_without_a_host_read_to_inspect_is_refused_when_the_registry_is_built():
    write, read = "transport.set", "transport.get"
    specs = dict(TOOLS)
    with pytest.raises(ValueError, match="without an inspect method"):
        with_inspect(specs, {})
    with pytest.raises(ValueError, match="unknown methods"):
        with_inspect(specs, {**INSPECT, "no.such": read})
    with pytest.raises(ValueError, match="not a host write"):
        with_inspect(specs, {**INSPECT, read: read})
    with pytest.raises(ValueError, match="not a host read"):
        with_inspect(specs, {**INSPECT, write: write})
    with pytest.raises(ValueError, match="not a host read"):
        with_inspect(specs, {**INSPECT, write: "grid.apply"})


def test_a_write_cut_short_on_the_caller_side_points_at_the_methods_read():
    result = stopped("transport.set", "cancelled", "interrupted")
    assert isinstance(result, Result)
    assert result.result["next"] == "transport.get"


async def test_a_toolkit_failure_while_a_valid_call_runs_is_internal_not_invalid_params(monkeypatch):
    async def broken(client, args, timeout_ms):
        raise ValueError("Out of range float values are not JSON compliant: -inf")

    monkeypatch.setitem(composed.HANDLERS, "grid.describe", broken)
    envelope = await invoke("grid.describe", {"query": "filter"})
    assert isinstance(envelope, Error)
    assert (envelope.error["code"], envelope.error["reason"], envelope.usage) == ("internal", "internal", False)
    assert "not JSON compliant" in envelope.error["message"]
    assert "do not change its arguments" in envelope.error["message"]
    assert exit_code(envelope) == 1


@pytest.mark.parametrize("raised", [TypeError("bad operand"), RecursionError("deep")])
async def test_other_unexpected_exceptions_are_internal_too(monkeypatch, raised):
    async def broken(client, args, timeout_ms):
        raise raised

    monkeypatch.setitem(composed.HANDLERS, "grid.describe", broken)
    envelope = await invoke("grid.describe", {"query": "filter"})
    assert isinstance(envelope, Error)
    assert envelope.error["code"] == "internal"


async def test_a_validated_write_that_fails_inside_a_composed_handler_stays_unknown(monkeypatch):
    async def broken(client, args, timeout_ms):
        raise TypeError("bad result")

    monkeypatch.setitem(composed.HANDLERS, "grid.apply", broken)
    spec = TOOLS["grid.apply"].examples[0]
    envelope = await invoke("grid.apply", {**spec, "dryRun": False})
    assert isinstance(envelope, Result)
    assert (envelope.result["outcome"], envelope.result["reason"], exit_code(envelope)) == ("unknown", "internal", 3)
    assert "never resend" in envelope.result["message"]

    preview = await invoke("grid.apply", {**spec, "dryRun": True})
    assert isinstance(preview, Error)
    assert preview.error["code"] == "internal"


async def test_a_cancelled_write_still_propagates_cancellation(monkeypatch):
    async def cancelled(client, args, timeout_ms):
        raise asyncio.CancelledError

    monkeypatch.setitem(composed.HANDLERS, "grid.apply", cancelled)
    with pytest.raises(asyncio.CancelledError):
        await invoke("grid.apply", TOOLS["grid.apply"].examples[0])


async def test_explicit_input_refusal_of_a_write_is_a_usage_error(monkeypatch):
    monkeypatch.setenv("BITWIG_AGENT_PORT", "invalid")
    envelope = await invoke("tracks.insert", {"type": "instrument", "name": "Sketch"})
    assert isinstance(envelope, Error)
    assert (envelope.error["code"], exit_code(envelope)) == ("invalid_params", 2)


async def test_a_handler_naming_bad_input_stays_invalid_params_with_its_reason(monkeypatch):
    async def refuses(client, args, timeout_ms):
        raise InputError("query needs at least one word")

    monkeypatch.setitem(composed.HANDLERS, "grid.describe", refuses)
    envelope = await invoke("grid.describe", {"query": "filter"})
    assert isinstance(envelope, Error)
    assert (envelope.error["code"], envelope.error["message"], envelope.usage) == (
        "invalid_params",
        "query needs at least one word",
        True,
    )
    assert exit_code(envelope) == 2


TRACK = {"kind": "track", "trackId": "11111111-1111-1111-1111-111111111111", "name": "Bass"}


@pytest.mark.parametrize(
    ("method", "args", "expected"),
    [
        (
            "clips.insert",
            {"to": TRACK, "name": "x", "length": 4},
            ["to:", "kind slot", "launcher.list", "object with track, start", "got a track ref"],
        ),
        (
            "notes.set",
            {"target": TRACK, "notes": []},
            ["clip:launcher", "launcher.list", "clip:arranger", "arranger.list"],
        ),
        ("automation.points.get", {"target": TRACK}, ["parameter:track", "tracks.get", "got a track ref"]),
    ],
)
def test_a_ref_of_the_wrong_kind_names_the_expected_kind_and_the_read_that_returns_it(method, args, expected):
    refused = prepare(method, args)
    assert isinstance(refused, Error)
    message = refused.error["message"]
    assert all(part in message for part in expected)
    assert "tag" not in message
    assert "did you mean" not in message


def test_the_outcomes_guide_separates_a_refused_write_from_an_aggregate_not_applied():
    assert "may follow entries that were applied" in OUTCOMES
    assert "read entries and next before repeating" in OUTCOMES


@pytest.mark.parametrize("method", ["grid.describe", "modulators.describe"])
async def test_a_describe_query_without_a_word_is_invalid_params_with_or_without_bitwig_installed(method, tmp_path):
    envelope = await invoke(method, {"query": "!!", "installationRoot": str(tmp_path / "missing")})
    assert isinstance(envelope, Error)
    assert (envelope.error["code"], envelope.error["message"]) == ("invalid_params", "query needs at least one word")


def test_audio_analyze_arguments_built_from_the_callers_stay_invalid_params():
    with pytest.raises(BridgeError) as caught:
        analyze_params({"path": "/tmp/a.wav", "mode": "loudness", "bogusField": 1})
    assert caught.value.error["code"] == "invalid_params"
    assert "bogusField" in caught.value.error["message"]
    assert analyze_params({"path": "/tmp/a.wav", "mode": "loudness"})["mode"] == "loudness"


def test_the_guides_carve_internal_out_of_nothing_changed():
    assert "Every error but internal means nothing changed" in LOOP
    assert "write may have partly applied" in OUTCOMES


@pytest.mark.parametrize(
    ("method", "expected"),
    [
        ("clips.get", ["arranger.list", "notes.get"]),
        ("clips.launch", ["launcher-only", "transport.set"]),
        ("clips.duplicate", ["clips.copy"]),
    ],
)
def test_launcher_clip_methods_give_a_clear_hint_for_an_arranger_clip_ref(method, expected):
    arranger_ref = {
        "kind": "clip",
        "track": {"kind": "track", "id": "11111111-1111-1111-1111-111111111111", "name": "Bass"},
        "lane": "main",
        "start": 16,
        "name": "Hook",
    }
    refused = prepare(method, {"target": arranger_ref})
    assert isinstance(refused, Error)
    assert refused.error["code"] == "invalid_params"
    message = refused.error["message"]
    assert all(part in message for part in expected)
    assert "did you mean" not in message

    start_only = {"kind": "clip", "start": 8}
    refused_start = prepare(method, {"target": start_only})
    assert isinstance(refused_start, Error)
    assert all(part in refused_start.error["message"] for part in expected)
    assert "did you mean" not in refused_start.error["message"]


def test_union_validation_errors_strip_pydantic_wrappers_and_never_suggest_self():
    preset_item = {"insert": {"kind": "file", "path": "/presets/Pad.bwpreset"}}

    bad_note_key = prepare(
        "presets.audition",
        {"items": [preset_item], "phrase": [{"start": 0, "pitch": 60, "velocity": 100, "duration": 1}]},
    )
    assert isinstance(bad_note_key, Error)
    message = bad_note_key.error["message"]
    assert "function-after[" not in message
    assert "tagged-union[" not in message
    assert "did you mean start?" not in message
    assert "phrase.list[ClipNote][0].start" in message
    assert "phrase.list[ClipNote][0].beat" in message
    assert "phrase.LauncherClipRef|ArrangerClipRef" in message
    accepted = message.split("Accepted at phrase.list[ClipNote][]: ")[1].split(";")[0]
    assert "beat" in accepted
    assert "start" not in accepted

    bad_note_value = prepare(
        "presets.audition",
        {"items": [preset_item], "phrase": [{"beat": -1, "pitch": 60, "velocity": 100, "duration": 1}]},
    )
    assert isinstance(bad_note_value, Error)
    value_message = bad_note_value.error["message"]
    assert "function-after[" not in value_message
    assert "tagged-union[" not in value_message
    assert "did you mean" not in value_message
    assert "phrase.list[ClipNote][0].beat" in value_message
    assert "phrase.LauncherClipRef|ArrangerClipRef" in value_message

    bad_phrase_clip = prepare(
        "presets.audition",
        {"items": [preset_item], "phrase": {"kind": "clip", "bad": 1}},
    )
    assert isinstance(bad_phrase_clip, Error)
    clip_message = bad_phrase_clip.error["message"]
    assert "function-after[" not in clip_message
    assert "tagged-union[" not in clip_message
    assert (
        "Accepted at phrase.LauncherClipRef|ArrangerClipRef.clip:arranger: kind, track, lane, start, name"
        in clip_message
    )

    both_item = prepare(
        "presets.audition",
        {
            "items": [
                {
                    **preset_item,
                    "track": {"kind": "track", "id": "11111111-1111-1111-1111-111111111111", "name": "Bass"},
                }
            ]
        },
    )
    assert isinstance(both_item, Error)
    both_message = both_item.error["message"]
    assert "function-after[" not in both_message
    assert "did you mean insert?" not in both_message
    assert "items[0].AuditionItem" in both_message
    assert "items[0].AuditionTrackItem.insert" in both_message

    track_param = {
        "kind": "parameter",
        "owner": {"kind": "track", "id": "11111111-1111-1111-1111-111111111111", "name": "Bass"},
        "id": "volume",
        "name": "Volume",
    }
    extra_param_name = prepare("automation.points.set", {"target": track_param, "points": []})
    assert isinstance(extra_param_name, Error)
    param_message = extra_param_name.error["message"]
    assert "did you mean name?" not in param_message
    assert "Accepted at target.parameter:track: kind, owner, id" in param_message

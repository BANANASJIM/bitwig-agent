import asyncio
import csv
import io
import json
import os
import shlex
import sys

import pytest
from fakes import INVALID_NAMES, LAYER_UNKNOWN_RESULT, assert_rejected_before_tcp, parse_arguments
from fakes import execute_cli as execute
from pydantic import ValidationError
from replay import Replay

from bitwig_agent.core import composed, views
from bitwig_agent.core.invoke import Result
from bitwig_agent.frontends import cli
from bitwig_agent.frontends.cli import main
from bitwig_agent.protocol import TOOLS, invalid_params_message, validate_call
from bitwig_agent.protocol.base import REASONS, TRACK, StatusArgs, ToolSpec
from bitwig_agent.protocol.grid import DEVICE
from bitwig_agent.protocol.grid import TARGET as GRID
from bitwig_agent.protocol.launcher import CLIP_REF, SLOT_REF, TRACK_REF
from bitwig_agent.protocol.refs import TrackRef
from bitwig_agent.protocol.registry import ROW_WRITERS, changes_content

TARGET_FLAG = "--target=" + json.dumps(TRACK_REF)

pytestmark = [pytest.mark.anyio, pytest.mark.usefixtures("all_methods")]  # parser tests cover hidden blocks too


def flags(method, params):
    """The method's arguments as --field=value flags: a string field is literal, any other is JSON."""
    types = views.field_types(method)
    return [
        f"--{key}={value if types[key] == 'string' and isinstance(value, str) else json.dumps(value, ensure_ascii=False)}"
        for key, value in params.items()
    ]


async def test_typed_arguments_forward_without_null_defaults(host, monkeypatch):
    monkeypatch.setenv("BITWIG_AGENT_PORT", str(host.port))
    result = {"outcome": "applied", "verification": "api_readback"}
    host.reply = lambda request: {"id": request["id"], "result": result}
    payload, code = await execute(
        [
            "tracks.set",
            TARGET_FLAG,
            "--mute=false",
            "--volume=0.25",
            "--name=Sketch = \u03b1",
            "--timeoutMs",
            "250",
        ]
    )
    assert code == 0
    assert payload == {"result": result}
    request = host.requests[0]
    assert request["params"] == {"target": TRACK_REF, "mute": False, "volume": 0.25, "name": "Sketch = \u03b1"}
    assert request["timeoutMs"] == 250
    assert host.connections == 1


async def test_nested_note_arguments_and_raw_json_are_equivalent(host, monkeypatch):
    monkeypatch.setenv("BITWIG_AGENT_PORT", str(host.port))
    notes = [
        {"beat": 0, "pitch": 60, "velocity": 90, "duration": 1},
        {"beat": 1, "pitch": 64, "velocity": 70},
    ]
    args = {"target": CLIP_REF, "range": {"start": 0, "end": 4}, "notes": notes}
    host.reply = lambda request: {"id": request["id"], "result": {"outcome": "already_matched"}}
    typed = flags("notes.set", args)
    for argv in [["notes.set", *typed], ["notes.set", json.dumps(args)]]:
        payload, code = await execute(argv)
        assert code == 0, payload
        assert host.requests[-1]["params"] == args
    assert "duration" not in host.requests[-1]["params"]["notes"][1]


@pytest.mark.parametrize(
    "arguments",
    [
        ["status", "--unexpected=1"],
        ["status", "broken"],
        ["transport.set", "--playing=False"],
        ["transport.set", "--playing=1"],
        ["transport.set", "--playing=null"],
        ["transport.set", "--playing=true", "--playing=false"],
        ["transport.set", "--tempo=NaN"],
        ["transport.set", "--tempo=1e9999"],
        ["transport.set", "--tempo=19"],
        ["transport.set"],
        ["tracks.set", TARGET_FLAG, "--mute=true", "--volume=2"],
        ["tracks.insert", "--type=instrument", "--position=1.5", "--name=x"],
        ["clips.import", f"--to={json.dumps(SLOT_REF)}", "--path=relative.wav"],
        ["clips.import", f"--to={json.dumps(SLOT_REF)}", "--path=/tmp/audio.wav", "--overwrite=true"],
        ["status", "[]"],
        ["status", "null"],
        ["transport.set", '{"playing":true,"playing":false}'],
        ["transport.set", '{"playing":true}', "--playing=false"],
        ["status", "--timeoutMs=99"],
        ["status", "--timeoutMs=abc"],
        ["status", "--timeoutMs=500", '{"timeoutMs":500}'],
        ["status", "--unknown"],
        ["status", "-x"],
        ["status", "{}", "{}"],
        ["status", "@/nonexistent/args.json"],
        ["status", "-"],
        ["tracks"],
    ],
)
async def test_invalid_cli_inputs_return_json_error_without_tcp(host, monkeypatch, arguments):
    monkeypatch.setenv("BITWIG_AGENT_PORT", str(host.port))
    payload, code = await execute(arguments)
    assert code == 2
    assert payload["error"]["code"] == "invalid_params"
    assert "outcome" not in payload["error"]
    assert payload["error"]["message"]
    assert host.connections == 0


async def test_cli_preserves_grid_unknown_outcome_and_raw_expected_value_without_retry(host, monkeypatch):
    monkeypatch.setenv("BITWIG_AGENT_PORT", str(host.port))
    unknown = LAYER_UNKNOWN_RESULT
    host.reply = lambda request: {"id": request["id"], "result": unknown}
    payload, code = await execute(
        [
            "grid.parameters.set",
            f"--target={json.dumps(DEVICE)}",
            f"--moduleId={TRACK}",
            "--parameterId=",
            "--expectedKind=float",
            "--expectedValue=9007199254740993",
            "--value=9007199254740994",
        ]
    )
    assert code == 3
    assert payload == {"result": unknown}
    assert host.connections == 1
    assert len(host.requests) == 1
    assert host.requests[0]["params"]["expectedValue"] == 9007199254740993
    assert type(host.requests[0]["params"]["expectedValue"]) is int
    assert host.requests[0]["params"]["parameterId"] == ""


async def test_cli_lost_response_is_unknown_not_replayed(host, monkeypatch):
    monkeypatch.setenv("BITWIG_AGENT_PORT", str(host.port))
    host.reply = lambda request: None
    payload, code = await execute(["transport.set", "--playing=false"])
    assert code == 3
    assert payload["result"]["reason"] == "transport"
    assert payload["result"]["outcome"] == "unknown"
    assert host.connections == 1


@pytest.mark.parametrize("value", ["1.0", "1" + "0" * 400])
async def test_grid_cli_numeric_tokens_fail_cleanly_before_tcp(host, monkeypatch, value):
    monkeypatch.setenv("BITWIG_AGENT_PORT", str(host.port))
    payload, code = await execute(
        [
            "grid.parameters.set",
            f'{{"target":{json.dumps(DEVICE)},'
            f'"moduleId":"{TRACK}","parameterId":"","expectedKind":"integer",'
            f'"expectedValue":0,"value":{value}}}',
        ]
    )
    assert code == 2
    assert_rejected_before_tcp(payload["error"], host)


def token_arguments(method, tokens, raw):
    """JSON-text tokens as one ARGS object, or as flags (a string field's JSON string becomes the literal)."""
    if raw:
        return ["{" + ",".join(f'"{key}":{value}' for key, value in tokens.items()) + "}"]
    types = views.field_types(method)
    return [
        f"--{key}={json.loads(value) if types[key] == 'string' and value.startswith(chr(34)) else value}"
        for key, value in tokens.items()
    ]


@pytest.mark.parametrize("raw", [False, True])
@pytest.mark.parametrize("field", ["expectedX", "expectedY", "x", "y"])
@pytest.mark.parametrize(
    "token",
    [
        "null",
        "true",
        "false",
        "1.0",
        "1e0",
        "-0.0",
        "0e0",
        '"1"',
        "-2147483649",
        "2147483648",
        "1e9999",
    ],
)
async def test_grid_move_cli_rejects_non_integer_tokens_before_tcp(host, monkeypatch, raw, field, token):
    monkeypatch.setenv("BITWIG_AGENT_PORT", str(host.port))
    tokens = {
        "target": json.dumps(DEVICE),
        "moduleId": json.dumps(TRACK),
        "expectedX": "0",
        "expectedY": "0",
        "x": "4",
        "y": "2",
        field: token,
    }
    arguments = token_arguments("grid.modules.move", tokens, raw)
    payload, code = await execute(["grid.modules.move", *arguments])
    assert code == 2
    assert_rejected_before_tcp(payload["error"], host)


@pytest.mark.parametrize("raw", [False, True])
@pytest.mark.parametrize(
    ("expected", "source"),
    [
        (None, {"moduleId": TRACK, "portKey": ""}),
        ({"moduleId": TRACK, "portKey": "out=\u03b1"}, None),
        (None, None),
    ],
)
def test_connection_cli_parses_required_null_and_endpoint_without_defaults(raw, expected, source):
    values = {**GRID, "targetModuleId": TRACK, "targetPortKey": "", "expectedSource": expected, "source": source}
    arguments = [json.dumps(values)] if raw else flags("grid.connections.set", values)
    params, timeout = parse_arguments("grid.connections.set", [*arguments, "--timeoutMs", "250"])
    assert params == values
    assert timeout == 250


@pytest.mark.parametrize("raw", [False, True])
@pytest.mark.parametrize("field", ["expectedSource", "source"])
@pytest.mark.parametrize(
    "token",
    [
        None,
        '"null"',
        "[]",
        "false",
        "{}",
        '{"moduleId":"1-1-1-1-1","portKey":""}',
        '{"moduleId":"' + TRACK + '","portKey":null}',
        '{"moduleId":"' + TRACK + '","portKey":"","extra":1}',
        '{"moduleId":"' + TRACK + '","portKey":"","portKey":"other"}',
    ],
)
async def test_connection_cli_rejects_missing_or_invalid_cas_endpoint_before_tcp(host, monkeypatch, raw, field, token):
    monkeypatch.setenv("BITWIG_AGENT_PORT", str(host.port))
    tokens = {
        key: json.dumps(value)
        for key, value in {
            **GRID,
            "targetModuleId": TRACK,
            "targetPortKey": "",
            "expectedSource": None,
            "source": None,
        }.items()
    }
    if token is None:
        del tokens[field]
    else:
        tokens[field] = token
    arguments = token_arguments("grid.connections.set", tokens, raw)
    payload, code = await execute(["grid.connections.set", *arguments])
    assert code == 2
    assert_rejected_before_tcp(payload["error"], host)


@pytest.mark.parametrize("raw", [False, True])
async def test_grid_insert_cli_preserves_loader_unknown_without_retry(host, monkeypatch, raw):
    monkeypatch.setenv("BITWIG_AGENT_PORT", str(host.port))
    params = {**GRID, "typeId": TRACK, "x": -(2**31), "y": 2**31 - 1}
    arguments = [json.dumps(params)] if raw else flags("grid.modules.insert", params)
    unknown = {
        "outcome": "unknown",
        "reason": "deadline",
        "message": "Inspect actual graph",
        "details": {"loaderDispatched": True, "placementDispatched": False},
    }
    host.reply = lambda request: {"id": request["id"], "result": unknown}
    payload, code = await execute(["grid.modules.insert", *arguments, "--timeoutMs", "250"])
    assert code == 3
    assert payload == {"result": unknown}
    assert len(host.requests) == host.connections == 1


@pytest.mark.parametrize("raw", [False, True])
@pytest.mark.parametrize("field", ["x", "y"])
@pytest.mark.parametrize("token", ["null", "true", "1.0", "1e0", '"1"', "-2147483649", "2147483648"])
async def test_grid_insert_cli_rejects_non_int32_tokens_before_tcp(host, monkeypatch, raw, field, token):
    monkeypatch.setenv("BITWIG_AGENT_PORT", str(host.port))
    tokens = {
        key: json.dumps(value)
        for key, value in {
            **GRID,
            "typeId": TRACK,
            "x": 0,
            "y": 0,
        }.items()
    }
    tokens[field] = token
    arguments = token_arguments("grid.modules.insert", tokens, raw)
    payload, code = await execute(["grid.modules.insert", *arguments])
    assert code == 2
    assert_rejected_before_tcp(payload["error"], host)


async def test_grid_insert_offline_schema_exposes_complete_contract(monkeypatch):
    monkeypatch.setenv("BITWIG_AGENT_PORT", "not-a-port")
    out = await cli.execute(["help", "grid.modules.insert", "--schema"])
    assert out.code == 0
    description = json.loads(out.stdout)
    assert description["readOnly"] is False
    assert set(description["inputSchema"]["required"]) == {"target"}
    assert {tuple(sorted(branch["required"])) for branch in description["inputSchema"]["oneOf"]} == {
        ("x", "y"),
        ("modules",),
    }
    assert description["inputSchema"]["additionalProperties"] is False


def test_main_prints_the_error_on_stderr_only(capsys, monkeypatch):
    monkeypatch.setenv("BITWIG_AGENT_PORT", "bad")
    assert main(["status"]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert len(captured.err.splitlines()) == 1
    assert "outcome" not in json.loads(captured.err)


async def test_offline_entrypoint_and_client_do_not_import_mcp():
    script = "import sys; import bitwig_agent.frontends.cli; import bitwig_agent.client; assert not any(n == 'mcp' or n.startswith('mcp.') for n in sys.modules)"
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-c", script, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
    )
    stdout, stderr = await process.communicate()
    assert process.returncode == 0, stderr.decode()
    assert stdout == b""
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "bitwig_agent.frontends.cli",
        "help",
        "notes.set",
        "--schema",
        env={**os.environ, "BITWIG_AGENT_PORT": "bad"},
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await process.communicate()
    assert process.returncode == 0, stderr.decode()
    assert json.loads(stdout)["method"] == "notes.set"


DEVICE_REF = {"kind": "device", "track": {"kind": "track", "id": TRACK, "name": "Lead"}, "index": 0, "name": "Polymer"}
MODULATOR_REF = {"kind": "modulator", "device": DEVICE_REF, "id": TRACK, "name": "LFO"}


@pytest.mark.parametrize(
    "changes",
    [
        {"target": None},
        {"target": {"kind": "parameter", "owner": {**DEVICE_REF, "index": 1.0}, "id": "p"}},
        {"target": {"kind": "parameter", "owner": {**DEVICE_REF, "index": True}, "id": "p"}},
        {"target": {"kind": "parameter", "owner": DEVICE_REF, "id": "p", "layerId": TRACK}},
        {"target": {"kind": "parameter", "owner": DEVICE_REF, "id": ""}},
        {"value": "0.5"},
        {"value": -0.01},
        {"value": {"label": "Bipolar"}},
        {"contextToken": "c"},
        {"trackId": TRACK},
    ],
)
async def test_parameter_cli_rejects_invalid_nested_params_before_tcp(host, monkeypatch, changes):
    monkeypatch.setenv("BITWIG_AGENT_PORT", str(host.port))
    params = {**TOOLS["parameters.set"].examples[0], **changes}
    payload, code = await execute(["parameters.set", json.dumps(params)])
    assert code == 2
    assert_rejected_before_tcp(payload["error"], host)


async def test_parameter_cli_preserves_unknown_without_retry(host, monkeypatch):
    monkeypatch.setenv("BITWIG_AGENT_PORT", str(host.port))
    unknown = {
        "outcome": "unknown",
        "reason": "deadline",
        "message": "Inspect the parameter before another write",
        "details": {"dispatched": True},
    }
    host.reply = lambda request: {"id": request["id"], "result": unknown}
    params = TOOLS["parameters.set"].examples[1]
    payload, code = await execute(["parameters.set", json.dumps(params)])
    assert code == 3
    assert payload == {"result": unknown}
    assert host.requests[0]["params"] == params
    assert len(host.requests) == host.connections == 1


@pytest.mark.parametrize(
    "method", ["devices.list", "chains.list", "parameters.list", "modulators.list", "modulators.get"]
)
async def test_ref_methods_generated_help_and_parse_work_offline(monkeypatch, method):
    monkeypatch.setenv("BITWIG_AGENT_PORT", "not-a-port")
    out = await cli.execute([*method.split("."), "--help"])
    assert out.code == 0
    assert "(read-only)" in out.stdout
    schema = json.loads((await cli.execute(["help", method, "--schema"])).stdout)
    assert schema == views.method(method)
    args = schema["examples"][0]
    assert parse_arguments(method, flags(method, args)) == (args, 5000)
    field = "target"
    assert field in schema["inputSchema"]["required"]
    assert "trackId" not in schema["inputSchema"]["properties"]
    listing = (await cli.execute(["modulators", "--help"])).stdout
    for name in views.names():
        if name.startswith("modulators."):
            assert f"\n  {name[len('modulators.') :].replace('.', ' ')} " in listing


@pytest.mark.parametrize("raw", [False, True])
async def test_modulator_cli_passes_refs_through_unchanged(host, monkeypatch, raw):
    monkeypatch.setenv("BITWIG_AGENT_PORT", str(host.port))
    params = {"target": MODULATOR_REF}
    result = {"modulators": [{"ref": MODULATOR_REF, "name": "LFO", "parameters": []}], "complete": True}
    host.reply = lambda request: {"id": request["id"], "result": result}
    arguments = [json.dumps(params)] if raw else flags("modulators.get", params)
    payload, code = await execute(["modulators.get", *arguments])
    assert code == 0
    assert payload == {"result": result}
    assert host.requests[0]["params"] == params
    assert len(host.requests) == host.connections == 1


@pytest.mark.parametrize(
    "changes",
    [
        {"target": {**MODULATOR_REF, "id": "Macro"}},
        {"target": DEVICE_REF},
        {"target": {**MODULATOR_REF, "device": {**DEVICE_REF, "index": 1.0}}},
        {"modulatorId": TRACK},
    ],
)
async def test_modulator_cli_invalid_inputs_never_connect(host, monkeypatch, changes):
    monkeypatch.setenv("BITWIG_AGENT_PORT", str(host.port))
    params = {"target": MODULATOR_REF, **changes}
    payload, code = await execute(["modulators.get", json.dumps(params)])
    assert code == 2
    assert_rejected_before_tcp(payload["error"], host)


@pytest.mark.parametrize("error_code", ["native_unavailable", "out_of_bounds", "unsupported_scope", "target_not_found"])
async def test_modulator_cli_preserves_host_error_without_retry(host, monkeypatch, error_code):
    monkeypatch.setenv("BITWIG_AGENT_PORT", str(host.port))
    error = {"code": REASONS[error_code].value, "reason": error_code, "message": "Read rejected"}
    host.reply = lambda request: {"id": request["id"], "error": error}
    payload, code = await execute(["modulators.get", json.dumps({"target": MODULATOR_REF})])
    assert code == (2 if error["code"] == "invalid_params" else 1)
    assert payload == {"error": error}
    assert len(host.requests) == host.connections == 1


@pytest.mark.parametrize("raw", [False, True])
@pytest.mark.parametrize(
    ("expected", "requested"),
    [
        ("", ""),
        (" \t原音=𝄞\n", "  Lead = \u03b1  "),
        ("null", "false"),
        ("𝄞" * 512, ""),
        ("", '"quoted"'),
    ],
)
def test_grid_rename_cli_preserves_raw_cas_and_reset_without_coercion(raw, expected, requested):
    params = {**GRID, "moduleId": TRACK, "expectedCustomName": expected, "customName": requested}
    arguments = [json.dumps(params)] if raw else flags("grid.modules.set", params)
    actual, _ = parse_arguments("grid.modules.set", arguments)
    assert actual == params


@pytest.mark.parametrize("field", ["expectedCustomName", "customName"])
@pytest.mark.parametrize("value", INVALID_NAMES)
async def test_grid_rename_cli_rejects_invalid_raw_json_name_before_tcp(host, monkeypatch, field, value):
    monkeypatch.setenv("BITWIG_AGENT_PORT", str(host.port))
    params = {**GRID, "moduleId": TRACK, "expectedCustomName": "", "customName": "", field: value}
    payload, code = await execute(["grid.modules.set", json.dumps(params)])
    assert code == 2
    assert_rejected_before_tcp(payload["error"], host)


@pytest.mark.parametrize("raw", [False, True])
async def test_grid_rename_cli_unknown_preserves_native_uncertainty_without_retry(host, monkeypatch, raw):
    monkeypatch.setenv("BITWIG_AGENT_PORT", str(host.port))
    params = {**GRID, "moduleId": TRACK, "expectedCustomName": " \t\u03b1 ", "customName": ""}
    arguments = [json.dumps(params)] if raw else flags("grid.modules.set", params)
    unknown = {
        "outcome": "unknown",
        "reason": "target_changed",
        "message": "Inspect actual raw name",
        "details": {"mutationDispatched": True, "rollbackVerified": False},
    }
    host.reply = lambda request: {"id": request["id"], "result": unknown}
    payload, code = await execute(["grid.modules.set", *arguments])
    assert code == 3
    assert payload == {"result": unknown}
    assert host.requests[0]["params"] == params
    assert len(host.requests) == host.connections == 1


def test_unknown_argument_names_closest_field():

    with pytest.raises(ValidationError) as error:
        validate_call("grid.connections.set", {"moduleId": "x"})
    message = invalid_params_message("grid.connections.set", error.value)
    assert "did you mean targetModuleId?" in message
    assert "errors.pydantic.dev" not in message
    assert "timeoutMs" not in message.split("Accepted:")[1]


def test_unknown_argument_synonyms_hint_but_never_alias():

    target = GRID
    for method, bad, want in (
        ("grid.get", {**target, "offset": 0, "limit": 5}, ["moduleOffset", "moduleLimit"]),
        ("transport.set", {"bpm": 120}, ["tempo"]),
        ("grid.connections.set", {**target, "instanceId": "x"}, ["targetModuleId"]),
    ):
        with pytest.raises(ValidationError) as error:
            validate_call(method, bad)
        message = invalid_params_message(method, error.value)
        assert "no alias is accepted" in message, message
        assert all(w in message for w in want), message


def test_nested_unknown_argument_names_full_path_and_siblings():

    args = {
        "to": {"track": TRACK_REF, "start": 0},
        "name": "x",
        "length": 4,
        "notes": [
            {"beat": 0, "pitch": 60, "velocity": 0.8, "duration": 1},
            {"beat": 1, "pitch": 62, "velocity": 0.8, "duration": 1, "chanel": 2},
        ],
    }
    with pytest.raises(ValidationError) as error:
        validate_call("clips.insert", args)
    message = invalid_params_message("clips.insert", error.value)
    assert "notes[1].chanel" in message
    assert "Accepted at notes[]: " in message
    assert "duration" in message
    assert "velocity" in message
    assert "notes (did you mean notes?)" not in message
    assert "notes.1" not in message


ACTIONS = {
    "scope": "host_action_catalog",
    "total": 3,
    "complete": True,
    "actions": [
        {"actionId": "a1", "name": "Plain", "category": {"id": "c", "name": "Edit"}},
        {"actionId": "a2", "name": 'Quote "x", comma', "category": None},
        {"actionId": "a3", "name": "Tab\there\nnewline", "category": {"id": "d", "name": "View"}},
    ],
}


def reply_with(host, result):
    host.reply = lambda request: {"id": request["id"], "result": result}


async def stdout_of(argv, host, monkeypatch, result=ACTIONS):
    monkeypatch.setenv("BITWIG_AGENT_PORT", str(host.port))
    reply_with(host, result)
    return await cli.execute(argv)


@pytest.mark.parametrize("outcome", ["applied", "already_matched", "sent"])
async def test_successful_outcomes_exit_zero(host, monkeypatch, outcome):
    monkeypatch.setenv("BITWIG_AGENT_PORT", str(host.port))
    reply_with(host, {"outcome": outcome})
    payload, code = await execute(["transport", "set", "--playing=false"])
    assert (code, payload) == (0, {"result": {"outcome": outcome}})


@pytest.mark.parametrize(("outcome", "expected"), [("not_applied", 1), ("unknown", 3)])
async def test_unsuccessful_outcomes_keep_the_result_on_stdout(host, monkeypatch, outcome, expected):
    monkeypatch.setenv("BITWIG_AGENT_PORT", str(host.port))
    result = {"outcome": outcome, "reason": "deadline", "message": "m", "entries": [{"outcome": outcome}]}
    reply_with(host, result)
    out = await cli.execute(["transport", "set", "--playing=false"])
    assert (out.code, json.loads(out.stdout), out.stderr) == (expected, result, "")


@pytest.mark.parametrize("code", sorted(set(REASONS.values()), key=str))
async def test_every_error_code_has_an_exit_code(host, monkeypatch, code):
    monkeypatch.setenv("BITWIG_AGENT_PORT", str(host.port))
    reason = next(r for r, c in REASONS.items() if c == code)
    error = {"code": code.value, "reason": reason, "message": "m", "next": "n"}
    host.reply = lambda request: {"id": request["id"], "error": error}
    out = await cli.execute(["status"])
    assert out.stdout == ""
    assert json.loads(out.stderr) == error
    assert out.code == (2 if code.value in {"invalid_params", "unknown_method"} else 1)


async def test_reads_exit_zero_without_outcome(host, monkeypatch):
    monkeypatch.setenv("BITWIG_AGENT_PORT", str(host.port))
    replay = Replay("project.key-signature/set-and-read")
    host.reply = replay.reply
    payload, code = await execute(["project", "key", "get"])
    replay.check()
    assert (payload, code) == ({"result": replay.served[0]["result"]}, 0)
    assert "outcome" not in payload["result"]


async def test_unknown_method_and_verb_are_usage_errors_with_suggestions(host, monkeypatch):
    monkeypatch.setenv("BITWIG_AGENT_PORT", str(host.port))
    for argv in (["trakcs", "list"], ["tracks", "lst"]):
        payload, code = await execute(argv)
        assert code == 2
        assert payload["error"]["code"] == "unknown_method"
        assert "did you mean tracks.list?" in payload["error"]["message"]
    assert host.connections == 0


async def test_json_is_compact_in_a_pipe_and_indented_on_a_terminal(host, monkeypatch):
    monkeypatch.setenv("BITWIG_AGENT_PORT", str(host.port))
    reply_with(host, {"a": {"b": 1}})
    piped = await cli.execute(["tracks", "list"])
    shown = await cli.execute(["tracks", "list"], pretty=True)
    assert piped.stdout == '{"a":{"b":1}}\n'
    assert shown.stdout == '{\n  "a": {\n    "b": 1\n  }\n}\n'


def test_flag_forms_bare_boolean_separate_value_and_operand_end():
    params, timeout = parse_arguments("transport.set", ["--playing", "--timeoutMs", "250", "--", '{"tempo":120}'])
    assert params == {"playing": True, "tempo": 120}
    assert timeout == 250
    assert parse_arguments("tracks.set", [TARGET_FLAG, "--name", "Bass"])[0]["name"] == "Bass"
    with pytest.raises(ValueError, match="needs a value"):
        parse_arguments("tracks.set", [TARGET_FLAG, "--name", "-7 Bass"])


async def test_stdin_feeds_one_value_or_the_whole_operand(host, monkeypatch):
    monkeypatch.setenv("BITWIG_AGENT_PORT", str(host.port))
    reply_with(host, {"outcome": "applied"})
    assert (await execute(["transport", "set", "--tempo=-"], stdin="120.5"))[1] == 0
    assert host.requests[-1]["params"] == {"tempo": 120.5}
    assert (await execute(["transport", "set", "-"], stdin='{"playing": false}'))[1] == 0
    assert host.requests[-1]["params"] == {"playing": False}
    payload, code = await execute(["transport", "set", "--tempo=-", "-"], stdin="1")
    assert code == 2
    assert "stdin can be read once" in payload["error"]["message"]
    assert len(host.requests) == 2


async def test_operand_file_and_flags_merge_and_a_repeat_is_an_error(host, monkeypatch, tmp_path):
    monkeypatch.setenv("BITWIG_AGENT_PORT", str(host.port))
    reply_with(host, {"outcome": "applied"})
    path = tmp_path / "args.json"
    path.write_text('{"playing": true}', encoding="utf-8")
    assert (await execute(["transport", "set", f"@{path}", "--tempo=100"]))[1] == 0
    assert host.requests[-1]["params"] == {"playing": True, "tempo": 100}
    payload, code = await execute(["transport", "set", f"@{path}", "--playing=false"])
    assert code == 2
    assert "Given both as flag and in ARGS: playing" in payload["error"]["message"]


async def test_a_pipeline_feeds_one_result_into_the_next_call(host, monkeypatch):
    monkeypatch.setenv("BITWIG_AGENT_PORT", str(host.port))
    reply_with(host, {"tracks": [{"ref": TRACK_REF, "index": 0}], "scope": "s"})
    listed = await cli.execute(["tracks", "list", "--format=jsonl", "--fields=ref"])
    ref = json.loads(listed.stdout.splitlines()[0])["ref"]
    reply_with(host, {"outcome": "applied"})
    assert (await execute(["tracks", "set", f"--target={json.dumps(ref)}", "--mute"]))[1] == 0
    assert host.requests[-1]["params"] == {"target": TRACK_REF, "mute": True}


async def test_row_formats_print_only_the_records_and_json_keeps_the_rest(host, monkeypatch):
    out = await stdout_of(["actions", "list", "--format=jsonl"], host, monkeypatch)
    assert (out.code, out.stderr) == (0, "")
    assert "host_action_catalog" not in out.stdout
    assert (
        json.loads((await stdout_of(["actions", "list"], host, monkeypatch)).stdout)["scope"] == "host_action_catalog"
    )


PARTIAL = {"actions": [{"actionId": "a1"}], "total": 9, "complete": False}


async def test_a_partial_list_warns_once_on_stderr_and_still_exits_zero(host, monkeypatch):
    out = await stdout_of(["actions", "list", "--format=jsonl"], host, monkeypatch, result=PARTIAL)
    assert (out.code, out.stdout) == (0, '{"actionId":"a1"}\n')
    warning = json.loads(out.stderr)
    assert warning["warning"] == "partial"
    assert "page with limit" in warning["message"]
    assert out.stderr.count("\n") == 1
    windowed = {"tracks": [{"ref": TRACK_REF}], "window": {"complete": False}}
    out = await stdout_of(["tracks", "list", "--format=csv"], host, monkeypatch, result=windowed)
    assert json.loads(out.stderr)["warning"] == "partial"
    plain = await stdout_of(["actions", "list"], host, monkeypatch, result=PARTIAL)
    assert plain.stderr == ""


async def test_jsonl_is_one_record_per_line(host, monkeypatch):
    out = await stdout_of(["actions", "list", "--format=jsonl"], host, monkeypatch)
    assert out.code == 0
    assert [json.loads(line) for line in out.stdout.splitlines()] == ACTIONS["actions"]
    assert out.stdout.count("\n") == 3


async def test_tsv_flattens_nested_fields_and_escapes_separators(host, monkeypatch):
    out = await stdout_of(["actions", "list", "--format=tsv"], host, monkeypatch)
    lines = out.stdout.split("\n")
    assert lines[0] == "actionId\tname\tcategory.id\tcategory.name"
    assert lines[1] == "a1\tPlain\tc\tEdit"
    assert lines[2] == 'a2\tQuote "x", comma\t\t'
    assert lines[3] == "a3\tTab\\there\\nnewline\td\tView"
    assert all(len(line.split("\t")) == 4 for line in lines[:-1])


async def test_csv_quotes_with_rfc_4180_and_selects_fields_in_order(host, monkeypatch):
    out = await stdout_of(
        ["actions", "list", "--format=csv", "--fields=name,category.name,actionId"], host, monkeypatch
    )
    table = list(csv.reader(io.StringIO(out.stdout), strict=True))
    assert table == [
        ["name", "category.name", "actionId"],
        ["Plain", "Edit", "a1"],
        ['Quote "x", comma', "", "a2"],
        ["Tab\there\nnewline", "View", "a3"],
    ]


async def test_fields_in_json_keep_the_other_fields_of_the_result(host, monkeypatch):
    out = await stdout_of(["actions", "list", "--fields=actionId,category.id"], host, monkeypatch)
    result = json.loads(out.stdout)
    assert result["scope"] == "host_action_catalog"
    assert result["actions"] == [
        {"actionId": "a1", "category.id": "c"},
        {"actionId": "a2", "category.id": None},
        {"actionId": "a3", "category.id": "d"},
    ]


@pytest.mark.parametrize(
    ("argv", "fragment"),
    [
        (["actions", "list", "--format=yaml"], "format for actions.list must be one of json, jsonl, csv, tsv"),
        (["actions", "list", "--format=grid"], "format for actions.list must be one of"),
        (["notes", "get", "--format=grid", "--fields=beat"], "fields does not apply to format=grid"),
        (["actions", "list", "--fields=a,,b"], "comma-separated"),
    ],
)
async def test_bad_row_options_are_usage_errors(host, monkeypatch, argv, fragment):
    out = await stdout_of(argv, host, monkeypatch)
    assert (out.code, out.stdout) == (2, "")
    assert fragment in json.loads(out.stderr)["message"]


@pytest.mark.parametrize(
    ("argv", "fragment"),
    [
        (["status", "--format=csv"], "has no record list"),
        (["markers", "insert", "--format=csv"], "returns an outcome"),
        (["transport", "set", "--playing=false", "--fields=outcome"], "returns an outcome"),
    ],
)
async def test_methods_without_a_declared_record_list_refuse_row_options_before_the_call(
    host, monkeypatch, argv, fragment
):
    monkeypatch.setenv("BITWIG_AGENT_PORT", str(host.port))
    payload, code = await execute(argv)
    assert code == 2
    assert fragment in payload["error"]["message"]
    assert host.connections == 0


async def test_the_declared_key_picks_the_records_among_several_arrays(host, monkeypatch):
    result = {"modules": [{"name": "a"}, {"name": "b"}], "connections": [{"from": "a", "to": "b"}], "warnings": []}
    out = await stdout_of([*["grid", "get"], *flags("grid.get", GRID), "--format=jsonl"], host, monkeypatch, result)
    assert (out.code, out.stderr) == (0, "")
    assert out.stdout == '{"name":"a"}\n{"name":"b"}\n'
    out = await stdout_of(["tracks", "list", "--format=jsonl"], host, monkeypatch, {"tracks": [], "spare": []})
    assert (out.code, out.stdout) == (0, "")


async def test_a_declared_key_missing_from_the_result_prints_the_result_as_it_is(host, monkeypatch):
    out = await stdout_of(["tracks", "list", "--format=jsonl"], host, monkeypatch, {"other": []})
    assert (out.code, json.loads(out.stdout)) == (0, {"other": []})


async def test_a_field_no_record_has_is_an_empty_column_and_one_warning(host, monkeypatch):
    out = await stdout_of(["actions", "list", "--format=csv", "--fields=actionId,nme"], host, monkeypatch)
    assert out.code == 0
    assert out.stdout.splitlines()[:2] == ["actionId,nme", "a1,"]
    warning = json.loads(out.stderr)
    assert warning["warning"] == "unknown_field"
    assert "nme (did you mean name?)" in warning["message"]
    assert out.stderr.count("\n") == 1


def test_record_keys_are_declared_once_on_reads():
    assert views.records("tracks.list") == "tracks"
    assert views.records("grid.get") == "modules"
    assert views.records("status") is None
    assert not any(
        changes_content(name, spec)
        for name, spec in TOOLS.items()
        if (spec.records or spec.views) and name not in ROW_WRITERS
    )


async def test_row_options_on_a_write_are_refused_before_the_call(host, monkeypatch):
    monkeypatch.setenv("BITWIG_AGENT_PORT", str(host.port))
    payload, code = await execute(["transport", "set", "--playing=false", "--fields=outcome"])
    assert code == 2
    assert "returns an outcome" in payload["error"]["message"]
    assert host.connections == 0


def test_a_methods_own_format_field_is_not_the_output_format():
    arguments = flags("grid.render", {**GRID, "outPath": "/tmp/a.svg"})
    params, _ = parse_arguments("grid.render", [*arguments, "--fileType=png"])
    assert params["fileType"] == "png"


async def test_help_serves_every_topic_offline_and_the_overview_names_them(monkeypatch):
    monkeypatch.setenv("BITWIG_AGENT_PORT", "not-a-port")
    overview = (await cli.execute(["--help"])).stdout
    for topic in views.help()["topics"]:
        out = await cli.execute(["help", topic])
        assert (out.code, out.stderr) == (0, "")
        assert out.stdout.strip() == views.help(topic)["text"].strip()
        assert topic in overview
    assert (await cli.execute(["help", "nonsense"])).code == 2


async def test_help_layers_are_plain_text_on_stdout_and_exit_zero(monkeypatch):
    monkeypatch.setenv("BITWIG_AGENT_PORT", "not-a-port")
    for argv in ([], ["--help"], ["help"], ["-h"]):
        out = await cli.execute(argv)
        assert (out.code, out.stderr) == (0, "")
        assert "Exit codes:" in out.stdout
        assert "\x1b" not in out.stdout
    overview = (await cli.execute(["--help"])).stdout
    assert len(overview.encode()) < 10200
    assert all(f"  {name} " in overview for name in {n.split(".")[0] for n in TOOLS})
    for name in views.names():  # one generated line per exposed method, from the registry; batch reads JSON Lines
        assert f"\n    {cli.BATCH_USAGE if name == 'batch' else views.usage(name)}\n" in overview, name
    assert "\n    clips launch --target=CLIP\n" in overview
    resource = (await cli.execute(["tracks", "--help"])).stdout
    assert "\n  list " in resource
    assert "\n  sends set " in resource
    method = (await cli.execute(["tracks", "set", "--help"])).stdout
    assert "(writes)" in method
    assert "(changes state, not content)" in (await cli.execute(["notes", "get", "--help"])).stdout
    assert "(required)" in method
    assert "Example:\n  bitwig-agent tracks set --target=" in method
    assert (await cli.execute(["help", "tracks"])).stdout == resource
    assert json.loads((await cli.execute(["help", "tracks.set", "--schema"])).stdout)["method"] == "tracks.set"
    lean = (await cli.execute(["help", "tracks.set"])).stdout
    assert lean == method
    assert "inputSchema" not in lean
    assert "Full JSON schema: bitwig-agent help tracks.set --schema" in lean


async def test_version_and_unknown_help_target(host, monkeypatch):
    monkeypatch.setenv("BITWIG_AGENT_PORT", str(host.port))
    for argv in (["--version"], ["version"]):
        out = await cli.execute(argv)
        assert (out.code, out.stdout, out.stderr) == (0, f"bitwig-agent {views.version()}\n", "")
    assert host.connections == 0
    for argv in (["--version", "--help"], ["version", "-h"]):
        out = await cli.execute(argv)
        assert (out.code, out.stderr) == (0, "")
        assert "--verbose" in out.stdout
    for argv in (["--version", "--bogus"], ["version", "extra"]):
        out = await cli.execute(argv)
        assert (out.code, out.stdout) == (2, "")
        error = json.loads(out.stderr)
        assert error["code"] == "invalid_params"
        assert "Unknown method" not in error["message"]
    out = await cli.execute(["help", "nope"])
    assert (out.code, out.stdout) == (2, "")


@pytest.mark.parametrize(
    "argv",
    [["--version", "--verbose"], ["--version", "-v"], ["version", "--verbose"], ["version", "-v"]],
)
async def test_version_verbose_probes_host_and_reports_details(host, monkeypatch, argv):
    monkeypatch.setenv("BITWIG_AGENT_PORT", str(host.port))
    host.reply = lambda request: {
        "id": request["id"],
        "result": {
            "hostVersion": "6.1.10",
            "extension": {"version": views.version(), "build": "2026-12-20"},
        },
    }
    out = await cli.execute(argv)
    assert (out.code, out.stderr) == (0, "")
    assert f"bitwig-agent {views.version()}" in out.stdout
    assert f"protocol: {views.protocol()}" in out.stdout
    assert f"extension: {views.version()} (build 2026-12-20)" in out.stdout
    assert "host: 6.1.10 (support: none)" in out.stdout
    assert "mismatch: no" in out.stdout
    assert host.requests[-1]["method"] == "status"
    assert host.requests[-1]["timeoutMs"] == cli.VERSION_PROBE_TIMEOUT_MS


async def test_version_verbose_reports_mismatch_and_unreachable_non_fatally(host, monkeypatch):
    monkeypatch.setenv("BITWIG_AGENT_PORT", str(host.port))
    host.reply = lambda request: {
        "id": request["id"],
        "result": {
            "hostVersion": "6.1.10",
            "extension": {"version": "0.0.1", "build": "old"},
        },
    }
    mismatch = await cli.execute(["--version", "--verbose"])
    assert (mismatch.code, mismatch.stderr) == (0, "")
    assert "extension: 0.0.1 (build old)" in mismatch.stdout
    assert "mismatch: yes (" in mismatch.stdout

    host.reply = lambda request: {"id": request["id"], "error": {"code": "legacy", "message": "old"}}
    proto = await cli.execute(["--version", "--verbose"])
    assert (proto.code, proto.stderr) == (0, "")
    assert "host: unreachable (protocol_mismatch)" in proto.stdout

    monkeypatch.setenv("BITWIG_AGENT_PORT", "1")
    offline = await cli.execute(["--version", "--verbose"])
    assert (offline.code, offline.stderr) == (0, "")
    assert offline.stdout.splitlines() == [
        f"bitwig-agent {views.version()}",
        f"protocol: {views.protocol()}",
        "host: unreachable",
    ]


async def test_meters_get_supports_defaults_targets_all_and_row_output(host, monkeypatch):
    result = {
        "scope": "vu_meters_over_window",
        "windowMs": 500,
        "tracks": [{"ref": TRACK_REF, "targetUnchanged": True, "peakMax": {"left": 80, "right": 70}, "silent": False}],
    }
    out = await stdout_of(
        ["meters", "get", "--format=tsv", "--fields=ref.name,peakMax.left,peakMax.right,silent"],
        host,
        monkeypatch,
        result,
    )
    assert (out.code, out.stderr) == (0, "")
    assert out.stdout.splitlines() == ["ref.name\tpeakMax.left\tpeakMax.right\tsilent", "Lead\t80\t70\tfalse"]
    assert host.requests[-1]["params"] == {}
    assert args_of("meters.get", ["--targets=all", "--windowMs=200"]) == {"targets": "all", "windowMs": 200}


async def test_method_help_prints_every_field_description_whole():
    for name in ("project.read", "notes.set", "audio.analyze"):
        out = (await cli.execute([*name.split("."), "--help"])).stdout
        for field in views.fields(name):
            assert " ".join(field["description"].split()) in out, (name, field["name"])


@pytest.mark.parametrize("method", sorted(TOOLS))
def test_every_help_example_round_trips_through_the_parser(method):
    arguments = TOOLS[method].examples[0]
    line = cli.example_command(method, arguments)
    tokens = shlex.split(line)[1 + len(method.split(".")) :]
    assert parse_arguments(method, tokens) == validate_call(method, arguments)


def test_main_writes_data_to_stdout_and_the_exit_code(capsys, monkeypatch):
    monkeypatch.setenv("BITWIG_AGENT_PORT", "bad")
    assert main(["--version"]) == 0
    captured = capsys.readouterr()
    assert captured.out.startswith("bitwig-agent ")
    assert captured.err == ""


def lines_of(*calls):
    return "\n".join(json.dumps(call) for call in calls) + "\n"


def test_batch_only_lf_separates_json_lines():
    params = {"name": "one\u2028two\u2029three"}
    row = json.dumps({"method": "tracks.set", "params": params}, ensure_ascii=False)
    assert cli.parse_batch(f"{row}\r\n\n{row}\n") == [(1, "tracks.set", params), (3, "tracks.set", params)]
    with pytest.raises(ValueError, match="line 2: not strict JSON"):
        cli.parse_batch(f"{row}\ninvalid")


async def test_oversized_port_is_an_input_error_before_a_write(monkeypatch):
    monkeypatch.setenv("BITWIG_AGENT_PORT", "9" * 4301)
    out = await cli.execute(["transport", "set", "--tempo=120"])
    assert out.code == 2
    assert "BITWIG_AGENT_PORT" in json.loads(out.stderr)["message"]
    assert out.stdout == ""


async def test_batch_runs_lines_in_order_and_prints_one_result_line_each(host, monkeypatch):
    monkeypatch.setenv("BITWIG_AGENT_PORT", str(host.port))
    reply_with(host, {"outcome": "applied"})
    stdin = lines_of(
        {"method": "tracks.set", "params": {"target": TRACK_REF, "mute": True}},
        {"method": "transport.set", "params": {"playing": False}},
    )
    out = await cli.execute(["batch"], stdin=lambda: stdin)
    assert (out.code, out.stderr) == (0, "")
    assert out.stdout == '{"outcome":"applied"}\n' * 2
    assert [r["method"] for r in host.requests] == ["tracks.set", "transport.set"]


@pytest.mark.parametrize(
    ("outcomes", "code", "printed"),
    [(["applied", "unknown", "applied"], 3, 2), (["sent", "already_matched", "applied"], 0, 3)],
)
async def test_batch_continues_past_success_and_stops_at_the_first_unsuccessful_outcome(
    host, monkeypatch, outcomes, code, printed
):
    monkeypatch.setenv("BITWIG_AGENT_PORT", str(host.port))
    replies = iter(outcomes)
    host.reply = lambda request: {"id": request["id"], "result": {"outcome": next(replies)}}
    stdin = lines_of(*({"method": "transport.set", "params": {"playing": False}},) * 3)
    out = await cli.execute(["batch", "-"], stdin=lambda: stdin)
    assert out.code == code
    lines = [json.loads(line) for line in out.stdout.splitlines()]
    assert [line["outcome"] for line in lines[:printed]] == outcomes[:printed]
    assert lines[printed:] == [{"outcome": "not_applied", "reason": "not_reached"}] * (3 - printed)
    assert len(host.requests) == printed


async def test_batch_stops_at_the_first_error_and_names_the_line(host, monkeypatch):
    monkeypatch.setenv("BITWIG_AGENT_PORT", str(host.port))
    responses = iter(
        [
            {"result": {"outcome": "applied"}},
            {"error": {"code": "unsafe_state", "reason": "unsafe_state", "message": "m"}},
        ]
    )
    host.reply = lambda request: {"id": request["id"], **next(responses)}
    stdin = lines_of(*({"method": "transport.set", "params": {"playing": False}},) * 3)
    out = await cli.execute(["batch"], stdin=lambda: stdin)
    assert out.code == 1
    assert out.stdout == '{"outcome":"applied"}\n{"outcome":"not_applied","reason":"not_reached"}\n'
    assert json.loads(out.stderr)["message"].startswith("line 2: ")
    assert len(host.requests) == 2


@pytest.mark.parametrize(
    ("stdin", "fragment"),
    [
        ("not json\n", "line 1: not strict JSON"),
        ('{"params":{}}\n', "line 1: expected"),
        ('{"method":"status","params":[]}\n', "line 1: expected"),
        ('{"method":"status","extra":1}\n', "line 1: expected"),
        ('{"method":"","params":{}}\n', "line 1: expected"),
        ('{"method":"transport.set","params":null}\n', "line 1: expected"),
        ('{"method":"transport.set"}\n', "line 1: transport.set: "),
        ("[1]\n", "line 1: expected"),
        ("\n \n", "no calls"),
        ('{"method":"nope"}\n', "line 1: Unknown method"),
        (
            '{"method":"transport.set","params":{"playing":false}}\n{"method":"transport.set","params":{"tempo":19}}\n',
            "line 2: ",
        ),
        ('{"method":"transport.set","params":{"playing":false}}\n\n{"method":"status"}\n', "line 3: status is a read"),
        ('{"method":"ack","params":{"id":"x"}}\n', "line 1: ack cannot be batched"),
    ],
)
async def test_batch_validates_every_line_before_sending_any(host, monkeypatch, stdin, fragment):
    monkeypatch.setenv("BITWIG_AGENT_PORT", str(host.port))
    out = await cli.execute(["batch"], stdin=lambda: stdin)
    assert (out.code, out.stdout) == (2, "")
    assert fragment in json.loads(out.stderr)["message"]
    assert host.connections == 0


async def test_batch_reads_a_file_and_has_help(host, monkeypatch, tmp_path):
    monkeypatch.setenv("BITWIG_AGENT_PORT", str(host.port))
    reply_with(host, {"outcome": "sent"})
    path = tmp_path / "calls.jsonl"
    path.write_text(lines_of({"method": "transport.set", "params": {"playing": False}}), encoding="utf-8")
    assert (await cli.execute(["batch", f"@{path}"])).code == 0
    assert (await cli.execute(["batch", "a", "b"])).code == 2
    for argv in (["batch", "--help"], ["help", "batch"]):
        assert "JSON Lines" in (await cli.execute(argv)).stdout


def test_interrupt_of_a_write_prints_an_unknown_result_line_and_keeps_finished_output():
    progress = cli.Progress(inflight="tracks.set", completed=2, stdout=['{"outcome":"applied"}\n'])
    out = cli.interrupted(progress)
    first, second = (json.loads(line) for line in out.stdout.splitlines())
    assert (out.code, out.stderr) == (130, "")
    assert first == {"outcome": "applied"}
    assert (second["outcome"], second["reason"], second["method"]) == ("unknown", "cancelled", "tracks.set")
    assert "in flight" in second["message"]
    assert "inspect" in second["message"]
    assert "2 call(s) finished" in second["message"]


def test_interrupt_with_nothing_in_flight_is_a_cancelled_refusal_that_changed_nothing():
    out = cli.interrupted(cli.Progress())
    error = json.loads(out.stderr)
    assert (out.code, out.stdout) == (130, "")
    assert (error["code"], error["reason"]) == ("refused", "cancelled")
    assert "nothing changed" in error["message"]


def test_main_turns_ctrl_c_into_one_stderr_line_and_130(capsys, monkeypatch):
    def interrupt(coro):
        coro.close()
        raise KeyboardInterrupt

    monkeypatch.setattr(cli.asyncio, "run", interrupt)
    assert main(["status"]) == 130
    captured = capsys.readouterr()
    assert captured.out == ""
    assert len(captured.err.splitlines()) == 1


async def test_batch_streams_each_result_before_the_next_call_returns(host, monkeypatch):
    monkeypatch.setenv("BITWIG_AGENT_PORT", str(host.port))
    seen: list[str] = []
    first_seen_at_second_call = []

    def reply(request):
        if seen:
            first_seen_at_second_call.append(list(seen))
        return {"id": request["id"], "result": {"outcome": "applied"}}

    host.reply = reply
    stdin = lines_of(*({"method": "transport.set", "params": {"playing": False}},) * 2)
    progress = cli.Progress(emit=seen.append)
    out = await cli.execute(["batch"], stdin=lambda: stdin, progress=progress)
    assert first_seen_at_second_call == [['{"outcome":"applied"}\n']]
    assert seen == ['{"outcome":"applied"}\n'] * 2
    assert (out.stdout, out.code) == ("", 0)


async def test_batch_stops_dispatching_when_stdout_closes(host, monkeypatch):
    monkeypatch.setenv("BITWIG_AGENT_PORT", str(host.port))
    reply_with(host, {"outcome": "applied"})
    delivered: list[str] = []

    def reader_closes_after_the_first_line(line):
        if delivered:
            raise BrokenPipeError
        delivered.append(line)

    stdin = lines_of(*({"method": "transport.set", "params": {"playing": False}},) * 3)
    out = await cli.execute(
        ["batch"], stdin=lambda: stdin, progress=cli.Progress(emit=reader_closes_after_the_first_line)
    )
    assert (out.code, out.stdout) == (141, "")
    assert len(delivered) == 1
    assert len(host.requests) == 2
    message = json.loads(out.stderr)["message"]
    assert "no further call was sent" in message
    assert "line 2" in message
    assert "outcome is unknown" in message


@pytest.mark.parametrize(
    ("argv", "fragment"),
    [
        (["--verison"], "did you mean --version?"),
        (["-x"], "Unknown option -x"),
        (["tracks list"], "bitwig-agent tracks list"),
        (["{}"], "Unknown command"),
    ],
)
async def test_a_first_token_that_is_not_a_word_is_named(argv, fragment):
    out = await cli.execute(argv)
    assert (out.code, out.stdout) == (2, "")
    assert fragment in json.loads(out.stderr)["message"]
    assert argv[0] in json.loads(out.stderr)["message"]


@pytest.mark.parametrize("argv", [["tracks", "sett", "--help"], ["help", "tracks", "sett"], ["tracks", "sett"]])
async def test_an_unknown_verb_is_unknown_method_even_when_asking_for_help(argv):
    out = await cli.execute(argv)
    assert (out.code, out.stdout) == (2, "")
    error = json.loads(out.stderr)
    assert error["code"] == "unknown_method"
    assert "did you mean tracks.set?" in error["message"]


async def test_batch_takes_only_stdin_or_a_file(host, monkeypatch):
    monkeypatch.setenv("BITWIG_AGENT_PORT", str(host.port))
    out = await cli.execute(["batch", "calls.jsonl"])
    assert out.code == 2
    assert "batch takes - (stdin, the default) or @file" in json.loads(out.stderr)["message"]


async def test_a_bare_boolean_flag_does_not_take_a_separate_value():
    out = await cli.execute(["tracks", "set", TARGET_FLAG, "--mute", "false"])
    assert out.code == 2
    assert "write --mute=false" in json.loads(out.stderr)["message"]


async def test_help_of_record_reads_mentions_the_row_flags():
    assert "Rows: --format=jsonl|csv|tsv" in (await cli.execute(["tracks", "list", "--help"])).stdout
    assert "Rows:" not in (await cli.execute(["status", "--help"])).stdout


@pytest.mark.parametrize(
    ("argv", "hint"),
    [
        (["tracks", "list", "--forma=csv"], "did you mean --format?"),
        (["tracks", "list", "--timeoutM=5"], "--timeoutMs"),
    ],
)
async def test_unknown_flags_suggest_the_cli_flags_too(argv, hint):
    message = json.loads((await cli.execute(argv)).stderr)["message"]
    assert hint in message
    assert "Also accepted: --timeoutMs, --format, --fields" in message


@pytest.mark.parametrize("flag", ["--format=csv", "--fields=name"])
async def test_a_repeated_row_flag_is_an_error(flag):
    out = await cli.execute(["actions", "list", flag, flag])
    assert out.code == 2
    assert "Duplicate argument" in json.loads(out.stderr)["message"]


@pytest.mark.parametrize(
    ("result", "warns"),
    [
        ({"modulators": [{"m": 1}] * 3, "window": {"offset": 0, "total": 3}, "complete": False}, False),
        ({"modulators": [{"m": 1}] * 2, "window": {"offset": 0, "total": 3}}, True),
        ({"modulators": [{"m": 1}] * 2, "window": {"offset": 2, "total": 4}}, False),
        ({"modulators": [], "window": {"complete": True}, "complete": False}, False),
        ({"modulators": [{"m": 1}], "window": {"complete": False}}, True),
        ({"modulators": [{"m": 1}], "complete": False}, True),
        ({"modulators": [{"m": 1}], "complete": True}, False),
        ({"modulators": [{"m": 1}], "window": {"total": "?"}}, False),
    ],
)
async def test_partial_is_decided_by_the_window_alone_when_there_is_one(host, monkeypatch, result, warns):
    argv = [*["modulators", "list"], *flags("modulators.list", {"target": DEVICE_REF}), "--format=jsonl"]
    out = await stdout_of(argv, host, monkeypatch, result)
    assert out.code == 0
    assert (json.loads(out.stderr)["warning"] == "partial") if warns else out.stderr == ""
    plain = [*["modulators", "list"], *flags("modulators.list", {"target": DEVICE_REF})]
    assert (await stdout_of(plain, host, monkeypatch, result)).stderr == ""


async def test_python_dash_m_bitwig_agent_is_the_cli():
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "bitwig_agent",
        "--version",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await process.communicate()
    assert process.returncode == 0, stderr.decode()
    assert stdout.decode().startswith("bitwig-agent ")


async def test_the_generated_mcp_config_starts_the_mcp_server_not_the_cli():
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "bitwig_agent.install",
        "--mcp-config",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await process.communicate()
    assert process.returncode == 0, stderr.decode()
    server = json.loads(stdout)["mcpServers"]["bitwig-agent"]
    assert server["args"] == ["-m", "bitwig_agent.frontends.mcp"]


async def test_a_method_without_fields_names_no_empty_accepted_list():
    message = json.loads((await cli.execute(["tracks", "list", "--formt=csv"])).stderr)["message"]
    assert "Accepted:" not in message
    assert ".." not in message
    assert message.endswith("Also accepted: --timeoutMs, --format, --fields (did you mean --format?)")


def args_of(method, rest):
    return cli.parse_options(method, rest, cli.Inputs(lambda: "")).arguments


@pytest.mark.parametrize(
    ("method", "flag", "ref", "field"),
    [
        ("tracks.get", "track", TRACK_REF, "target"),
        ("clips.launch", "clip", CLIP_REF, "target"),
        ("devices.get", "device", DEVICE_REF, "target"),
        ("devices.list", "track", TRACK_REF, "target"),
        ("clips.delete", "clip", CLIP_REF, "target"),
        ("chains.insert", "device", DEVICE_REF, "to"),
        ("modulators.insert", "device", DEVICE_REF, "to"),
    ],
)
def test_a_kind_flag_names_the_single_ref_subject(method, flag, ref, field):
    assert views.subject(method) == field
    assert args_of(method, [f"--{flag}={json.dumps(ref)}"]) == {field: ref}
    assert args_of(method, [f"--{flag}", json.dumps(ref)]) == {field: ref}


def test_a_real_field_of_that_name_always_wins(monkeypatch):
    class Model(StatusArgs):
        target: TrackRef
        track: str

    monkeypatch.setitem(TOOLS, "fake.get", ToolSpec(Model, "A fake method.", True))
    assert views.subject("fake.get") == "target"
    both = ["--track=literal", f"--target={json.dumps(TRACK_REF)}"]
    assert args_of("fake.get", both) == {"track": "literal", "target": TRACK_REF}


@pytest.mark.parametrize(
    ("method", "flag", "value"),
    [
        ("clips.launch", "clip", TRACK_REF),
        ("clips.launch", "clip", '"not a ref"'),
        ("clips.launch", "clip", "not json"),
        ("modulators.map", "modulator", MODULATOR_REF),
        ("tracks.list", "track", TRACK_REF),
    ],
)
def test_a_kind_flag_that_does_not_match_is_the_unknown_argument_error(method, flag, value):
    text = value if isinstance(value, str) else json.dumps(value)
    with pytest.raises(ValueError, match=rf"Unknown argument for {method}") as error:
        args_of(method, [f"--{flag}={text}"])
    if views.subject(method):
        accepted = str(error.value).split("Accepted: ")[1].split(".")[0].split(", ")
        assert views.subject(method) in accepted


def test_a_kind_flag_and_the_field_together_are_a_duplicate():
    with pytest.raises(ValueError, match="Duplicate argument: --target"):
        args_of("tracks.get", [f"--track={json.dumps(TRACK_REF)}", f"--target={json.dumps(TRACK_REF)}"])


async def test_unknown_method_suggests_the_same_verb_under_another_resource():
    for argv in (["launcher", "launch"], ["launcher.launch"]):
        out = await cli.execute(argv)
        message = json.loads(out.stderr)["message"]
        assert "clips.launch" in message
        assert "launcher.list" not in message


async def test_catalog_rows_print_as_records_and_filters_reach_the_host(host, monkeypatch):
    result = {
        "scope": "installed_bitwig_devices_and_plugins",
        "devices": [{"name": "Delay+", "kind": "file", "path": "/x/Delay+.bwdevice", "category": "Delay"}],
    }
    out = await stdout_of(
        ["devices", "catalog", "--query=delay", "--category=Delay", "--format=tsv", "--fields=name,path"],
        host,
        monkeypatch,
        result,
    )
    assert out.stdout.splitlines() == ["name\tpath", "Delay+\t/x/Delay+.bwdevice"]
    assert host.requests[-1]["params"] == {"query": "delay", "category": "Delay"}


def test_a_union_with_a_string_takes_a_bare_word_and_still_parses_json():
    assert args_of("devices.insert", ["--position=start"]) == {"position": "start"}
    assert args_of("devices.insert", ['--position={"before": 1}']) == {"position": {"before": 1}}
    with pytest.raises(ValueError, match="--insert: not strict JSON"):
        args_of("devices.insert", ["--insert=bare"])
    assert args_of("notes.set", ["--range=all"]) == {"range": "all"}, "a tagged union with a string member too"
    assert args_of("notes.set", ['--range={"start": 0, "end": 4}']) == {"range": {"start": 0, "end": 4}}


def test_a_number_is_the_string_of_a_union_that_takes_no_number():
    for method in ("song.view", "song.diff"):
        assert args_of(method, ["--bars=60"])["bars"] == "60"
        assert args_of(method, ["--bars=7-9"])["bars"] == "7-9"
        assert args_of(method, ['--bars={"from": 1, "to": 2}'])["bars"] == {"from": 1, "to": 2}
    assert args_of("project.key.set", ["--root=3"])["root"] == 3, "a union with an integer keeps the number"
    assert args_of("project.key.set", ["--root=C"])["root"] == "C"


async def test_a_mix_table_is_tracks_list_as_tsv_with_mix_fields(host, monkeypatch):
    row: dict[str, object] = {"ref": TRACK_REF, "name": "Bass", "volume": {"value": 0.6, "display": "-10.0 dB"}}
    row |= {"pan": {"value": 0.5, "display": "0.00 %"}, "mute": False, "solo": True, "arm": False, "sends": []}
    result = {"tracks": [row], "window": {"complete": True}}
    out = await stdout_of(
        ["tracks", "list", "--format=tsv", "--fields=name,volume.display,pan.display,mute,solo"],
        host,
        monkeypatch,
        result,
    )
    assert out.stdout.splitlines() == [
        "name\tvolume.display\tpan.display\tmute\tsolo",
        "Bass\t-10.0 dB\t0.00 %\tfalse\ttrue",
    ]
    assert host.requests[-1]["params"] == {}


async def test_arranger_list_without_target_reads_every_track(host, monkeypatch):
    clip = {"ref": {"kind": "clip", "track": TRACK_REF, "lane": "main", "start": 0, "name": "Intro"}, "start": 0}
    result = {"clips": [clip | {"bar": 1, "name": "Intro"}], "markers": [], "tempo": 120, "timeSignature": "4/4"}
    out = await stdout_of(
        ["arranger", "list", "--format=tsv", "--fields=name,bar,ref.track.name"], host, monkeypatch, result
    )
    assert out.stdout.splitlines() == ["name\tbar\tref.track.name", "Intro\t1\tLead"]
    assert host.requests[-1]["params"] == {}


async def test_batch_refuses_more_lines_than_one_batch_takes(host, monkeypatch):
    monkeypatch.setenv("BITWIG_AGENT_PORT", str(host.port))
    stdin = lines_of(*({"method": "transport.set", "params": {"playing": False}},) * 1025)
    out = await cli.execute(["batch"], stdin=lambda: stdin)
    assert (out.code, out.stdout) == (2, "")
    assert "calls" in json.loads(out.stderr)["message"]
    assert host.connections == 0


def test_ctrl_c_in_a_batch_names_the_call_in_flight_and_counts_only_calls_that_ran():
    progress = cli.Progress(emit=lambda line: None)
    rows = cli.BatchRows([1, 2, 3], ["tracks.set", "transport.set", "transport.set"], progress)
    rows.start(0)
    assert progress.inflight == "tracks.set"
    rows.put(Result({"outcome": "applied", "verification": "api_readback"}))
    rows.start(1)
    unknown = json.loads(cli.interrupted(progress).stdout)
    assert (unknown["method"], unknown["next"]) == ("transport.set", "transport.get")
    assert "1 call(s) finished" in unknown["message"]
    rows.put(Result({"outcome": "not_applied", "reason": "limit_reached"}))
    rows.put(Result({"outcome": "not_applied", "reason": "not_reached"}))
    assert (progress.inflight, progress.completed) == (None, 2)
    assert "no write was in flight" in json.loads(cli.interrupted(progress).stderr)["message"]


async def test_batch_reports_all_refused_lines_with_line_numbers_and_entries(host, monkeypatch):
    monkeypatch.setenv("BITWIG_AGENT_PORT", str(host.port))
    stdin = "\n".join(
        [
            json.dumps({"method": "nope"}),
            json.dumps({"method": "transport.set", "params": {"playing": False}}),
            "",
            json.dumps({"method": "status"}),
            json.dumps({"method": "transport.set", "params": {"tempo": 19}}),
        ]
    )
    out = await cli.execute(["batch"], stdin=lambda: stdin)
    assert (out.code, out.stdout) == (2, "")
    err = json.loads(out.stderr)
    assert err["code"] == "invalid_params"
    assert "3 of 4 calls refused, nothing ran." in err["message"]
    assert "line 1:" in err["message"]
    assert "line 4:" in err["message"]
    assert "line 5:" in err["message"]
    entries = err["entries"]
    assert len(entries) == 4
    assert [entries[i]["line"] for i in (0, 2, 3)] == [1, 4, 5]
    assert entries[1]["reason"] == "not_reached"
    assert host.connections == 0


async def test_batch_reports_all_overlapping_arranger_clips_with_exit_two(host, monkeypatch):
    monkeypatch.setenv("BITWIG_AGENT_PORT", str(host.port))

    def clip(start, name):
        return {
            "method": "clips.insert",
            "params": {"to": {"track": TRACK_REF, "start": start}, "name": name, "length": 8},
        }

    stdin = "\n".join(
        [
            json.dumps(clip(0, "A")),
            json.dumps(clip(4, "B")),
            "",
            json.dumps(clip(6, "C")),
        ]
    )
    for argv in (["batch"], ["batch", "--check"]):
        out = await cli.execute(argv, stdin=lambda: stdin)
        assert (out.code, out.stdout) == (2, "")
        err = json.loads(out.stderr)
        assert (err["code"], err["reason"]) == ("conflict", "overlap")
        assert "2 of 3 calls refused, nothing ran." in err["message"]
        assert "line 2:" in err["message"]
        assert "line 4:" in err["message"]
        assert [err["entries"][1]["line"], err["entries"][2]["line"]] == [2, 4]
    assert host.connections == 0


async def test_wait_follows_running_host_job_until_terminal_outcome(host, monkeypatch):
    monkeypatch.setenv("BITWIG_AGENT_PORT", str(host.port))
    monkeypatch.setattr(cli.core_jobs, "sleep", lambda _: asyncio.sleep(0))
    running = {"job": {"id": "render:s1:1", "method": "export.audio", "state": "running"}, "next": "jobs.get"}
    done = {"outcome": "applied", "verification": "file_readback", "job": {"id": "render:s1:1", "state": "completed"}}
    export_args = [
        '--sources=["master"]',
        "--directory=/tmp",
        "--baseName=mix",
        "--start=0",
        "--end=8",
        "--fileType=wav",
    ]
    for argv in (["--wait", "export", "audio", *export_args], ["export", "audio", "--wait", *export_args]):
        replies = iter([running, running, done])
        host.reply = lambda request, r=replies: {"id": request["id"], "result": next(r)}
        out = await cli.execute(argv)
        assert (out.code, out.stderr) == (0, "")
        assert json.loads(out.stdout) == done


async def test_wait_preserves_unknown_without_retry_and_handles_acknowledged_and_error(host, monkeypatch):
    monkeypatch.setenv("BITWIG_AGENT_PORT", str(host.port))
    monkeypatch.setattr(cli.core_jobs, "sleep", lambda _: asyncio.sleep(0))
    running = {"job": {"id": "render:s1:2", "method": "project.save", "state": "running"}, "next": "jobs.get"}
    unknown = {"outcome": "unknown", "reason": "not_observed", "next": "status"}
    replies = iter([running, unknown])
    host.reply = lambda request: {"id": request["id"], "result": next(replies)}
    out = await cli.execute(["project", "save", "--wait"])
    assert (out.code, out.stderr) == (3, "")
    assert json.loads(out.stdout) == unknown
    assert [r["method"] for r in host.requests] == ["project.save", "jobs.get"]

    acked = {"job": {"id": "render:s1:3", "method": "project.save", "state": "running", "acknowledged": True}}
    host.requests.clear()
    host.reply = lambda request: {"id": request["id"], "result": acked}
    out_ack = await cli.execute(["project", "save", "--wait"])
    assert (out_ack.code, out_ack.stderr) == (4, "")
    assert [r["method"] for r in host.requests] == ["project.save"]

    host.requests.clear()
    responses: list[dict[str, object]] = [
        {"result": running},
        {"error": {"code": "unavailable", "reason": "transport", "message": "lost"}},
    ]
    response_iter = iter(responses)
    host.reply = lambda request: {"id": request["id"], **next(response_iter)}
    out_err = await cli.execute(["project", "save", "--wait"])
    assert (out_err.code, out_err.stdout) == (1, "")
    assert json.loads(out_err.stderr)["reason"] == "transport"


async def test_wait_resumes_composed_run_and_refuses_batch(monkeypatch):
    seen: list[dict[str, object]] = []
    run_id = "20261222T010203000000Z-deadbeef"
    running = {
        "job": {"id": "render:s1:9", "method": "export.audio", "state": "running"},
        "runId": run_id,
        "next": f"project.analyzeTree run={run_id}",
    }
    finished = {"runId": run_id, "findings": [], "nodes": []}
    outcomes = iter([running, finished])

    async def fake_tree(client, args, timeout_ms):
        seen.append(dict(args))
        return next(outcomes)

    monkeypatch.setitem(composed.HANDLERS, "project.analyzeTree", fake_tree)
    out = await cli.execute(["project", "analyzeTree", "--wait", "--cacheDir=/tmp/tree", "--limit=5", "--start=0"])
    assert (out.code, out.stderr) == (0, "")
    assert json.loads(out.stdout) == finished
    assert seen == [
        {"cacheDir": "/tmp/tree", "limit": 5, "start": 0},
        {"run": run_id, "cacheDir": "/tmp/tree", "limit": 5},
    ]

    out_batch = await cli.execute(
        ["--wait", "batch"], stdin=lambda: '{"method":"transport.set","params":{"playing":false}}\n'
    )
    assert (out_batch.code, out_batch.stdout) == (2, "")
    assert "--wait" in json.loads(out_batch.stderr)["message"]


async def test_wait_interrupt_preserves_unknown_job_and_composed_run(host, monkeypatch):
    monkeypatch.setenv("BITWIG_AGENT_PORT", str(host.port))
    running_job = {"job": {"id": "render:s1:7", "method": "project.save", "state": "running"}, "next": "jobs.get"}
    host.reply = lambda request: {"id": request["id"], "result": running_job}

    async def abort_follow(client, result):
        raise KeyboardInterrupt

    monkeypatch.setattr(cli, "follow", abort_follow)
    progress = cli.Progress()
    with pytest.raises(KeyboardInterrupt):
        await cli.execute(["project", "save", "--wait"], progress=progress)
    out = cli.interrupted(progress)
    assert (out.code, out.stderr) == (cli.EXIT_INTERRUPTED, "")
    payload = json.loads(out.stdout)
    assert payload["outcome"] == "unknown"
    assert payload["reason"] == "cancelled"
    assert payload["method"] == "project.save"
    assert payload["job"] == running_job["job"]
    assert payload["next"] == "jobs.get"
    assert "render:s1:7" in payload["message"]

    run_id = "20261222T010203000000Z-feedbeef"
    running_tree = {
        "job": {"id": "render:s1:8", "method": "export.audio", "state": "running"},
        "runId": run_id,
        "next": f"project.analyzeTree run={run_id}",
    }
    calls = 0

    async def abort_tree(client, args, timeout_ms):
        nonlocal calls
        calls += 1
        if calls == 1:
            return running_tree
        raise KeyboardInterrupt

    monkeypatch.setitem(composed.HANDLERS, "project.analyzeTree", abort_tree)
    tree_progress = cli.Progress()
    with pytest.raises(KeyboardInterrupt):
        await cli.execute(["project", "analyzeTree", "--wait"], progress=tree_progress)
    tree_out = cli.interrupted(tree_progress)
    assert (tree_out.code, tree_out.stderr) == (cli.EXIT_INTERRUPTED, "")
    tree_payload = json.loads(tree_out.stdout)
    assert tree_payload["outcome"] == "unknown"
    assert tree_payload["reason"] == "cancelled"
    assert tree_payload["method"] == "project.analyzeTree"
    assert tree_payload["job"] == running_tree["job"]
    assert tree_payload["runId"] == run_id
    assert tree_payload["next"] == f"project.analyzeTree run={run_id}"
    assert "render:s1:8" in tree_payload["message"]
    assert cli._running_handle({"runId": run_id}) == f"run {run_id}"
    assert cli._running_handle({}) is None


def test_main_reconfigures_cp1252_streams_for_non_ascii_responses(monkeypatch):
    async def fake_invoke(_method, _args, *, read_only=False):
        return Result({"outcome": "applied", "verification": "api_readback", "name": "日本語 🎹"})

    monkeypatch.setattr(cli, "invoke", fake_invoke)
    out_buf, err_buf = io.BytesIO(), io.BytesIO()
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(out_buf, encoding="cp1252"))
    monkeypatch.setattr(sys, "stderr", io.TextIOWrapper(err_buf, encoding="cp1252"))
    assert main(["tracks", "set", TARGET_FLAG, "--mute"]) == 0
    assert json.loads(out_buf.getvalue().decode("utf-8"))["name"] == "日本語 🎹"
    assert err_buf.getvalue() == b""

    class BadReconfigure(io.StringIO):
        def reconfigure(self, **_kwargs):
            raise OSError("cannot reconfigure")

    monkeypatch.setattr(sys, "stdout", BadReconfigure())
    monkeypatch.setattr(sys, "stderr", io.StringIO())
    cli._configure_stdio()


async def test_post_dispatch_encoding_and_value_errors_never_exit_usage(host, monkeypatch):
    monkeypatch.setenv("BITWIG_AGENT_PORT", str(host.port))
    reply_with(host, {"outcome": "applied", "verification": "api_readback", "name": "日本語 🎹"})

    def cp1252_emit(line):
        line.encode("cp1252")

    stdin = lines_of({"method": "tracks.set", "params": {"target": TRACK_REF, "mute": True}})
    batch_out = await cli.execute(["batch"], stdin=lambda: stdin, progress=cli.Progress(emit=cp1252_emit))
    assert batch_out.code == cli.EXIT_UNKNOWN
    assert batch_out.stderr == ""
    payload = json.loads(batch_out.stdout)
    assert payload["outcome"] == "unknown"
    assert payload["reason"] == "internal"
    assert payload["method"] == "tracks.set"

    monkeypatch.setattr(
        cli.shaping, "apply", lambda *_args: (_ for _ in ()).throw(ValueError("bad post-dispatch format"))
    )
    write_out = await cli.execute(["tracks", "set", TARGET_FLAG, "--mute"])
    assert write_out.code == cli.EXIT_UNKNOWN
    write_payload = json.loads(write_out.stdout)
    assert write_payload["outcome"] == "unknown"
    assert write_payload["reason"] == "internal"
    assert write_payload["method"] == "tracks.set"

    read_out = await cli.execute(["tracks", "list"])
    assert read_out.code == cli.EXIT_USAGE
    assert json.loads(read_out.stderr)["code"] == "invalid_params"

    monkeypatch.undo()
    monkeypatch.setenv("BITWIG_AGENT_PORT", str(host.port))
    reply_with(host, {"tracks": []})
    monkeypatch.setattr(cli, "respond", lambda *_args: (_ for _ in ()).throw(ValueError("encode failure")))
    read_internal = await cli.execute(["tracks", "list"])
    assert read_internal.code == cli.EXIT_ERROR
    err = json.loads(read_internal.stderr)
    assert (err["code"], err["reason"]) == ("internal", "internal")


async def test_notes_get_grid_value_error_exits_usage_not_unknown_write(host, monkeypatch):
    monkeypatch.setenv("BITWIG_AGENT_PORT", str(host.port))
    clip_result = {
        "ref": CLIP_REF,
        "loop": {"start": 0, "length": 300},
        "count": 0,
        "complete": True,
        "exact": True,
        "notes": [],
    }
    reply_with(host, clip_result)
    out = await cli.execute(["notes", "get", f"--target={json.dumps(CLIP_REF)}", "--format=grid"])
    assert (out.code, out.stdout) == (cli.EXIT_USAGE, "")
    err = json.loads(out.stderr)
    assert (err["code"], err["reason"]) == ("invalid_params", "invalid_params")
    assert "outcome" not in err
    assert "256 beats" in err["message"]

    reply_with(host, {**clip_result, "loop": {"start": 0, "length": 0}})
    empty_out = await cli.execute(["notes", "get", f"--target={json.dumps(CLIP_REF)}", "--format=grid"])
    assert (empty_out.code, empty_out.stdout) == (cli.EXIT_USAGE, "")
    assert json.loads(empty_out.stderr)["code"] == "invalid_params"

    reply_with(host, {"outcome": "unknown", "reason": "not_observed", "message": "fallback failed"})
    unknown_out = await cli.execute(["notes", "get", f"--target={json.dumps(CLIP_REF)}", "--format=grid"])
    assert (unknown_out.code, unknown_out.stderr) == (cli.EXIT_UNKNOWN, "")
    assert json.loads(unknown_out.stdout)["outcome"] == "unknown"

    reply_with(host, clip_result)
    monkeypatch.setattr(cli, "respond", lambda *_args: (_ for _ in ()).throw(RuntimeError("render boom")))
    internal_out = await cli.execute(["notes", "get", f"--target={json.dumps(CLIP_REF)}"])
    assert (internal_out.code, internal_out.stdout) == (cli.EXIT_ERROR, "")
    internal_err = json.loads(internal_out.stderr)
    assert (internal_err["code"], internal_err["reason"]) == ("internal", "internal")
    assert "no write ran" in internal_err["message"]


@pytest.mark.parametrize(
    ("method", "argv"),
    [
        ("project.open", ["project", "open", "--path=/tmp/demo.bwproject"]),
        ("dialog.answer", ["dialog", "answer", "--button=ok", '--expect={"title":"Confirm"}']),
        ("launcher.stop", ["launcher", "stop", "--target=all"]),
        ("ack", ["ack", "--id=routing.quarantine"]),
    ],
)
async def test_state_changing_calls_stay_fail_closed_on_interrupt_and_post_dispatch_error(
    host, monkeypatch, method, argv
):
    monkeypatch.setenv("BITWIG_AGENT_PORT", str(host.port))

    async def abort_invoke(*_args, **_kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(cli, "invoke", abort_invoke)
    progress = cli.Progress()
    with pytest.raises(KeyboardInterrupt):
        await cli.execute(argv, progress=progress)
    interrupted = cli.interrupted(progress)
    assert (interrupted.code, interrupted.stderr) == (cli.EXIT_INTERRUPTED, "")
    interrupted_payload = json.loads(interrupted.stdout)
    assert (interrupted_payload["outcome"], interrupted_payload["reason"], interrupted_payload["method"]) == (
        "unknown",
        "cancelled",
        method,
    )

    monkeypatch.undo()
    monkeypatch.setenv("BITWIG_AGENT_PORT", str(host.port))
    reply_with(host, {"outcome": "applied", "verification": "api_readback"})
    monkeypatch.setattr(cli, "respond", lambda *_args: (_ for _ in ()).throw(RuntimeError("post-dispatch boom")))
    failed = await cli.execute(argv)
    assert (failed.code, failed.stderr) == (cli.EXIT_UNKNOWN, "")
    failed_payload = json.loads(failed.stdout)
    assert (failed_payload["outcome"], failed_payload["reason"], failed_payload["method"]) == (
        "unknown",
        "internal",
        method,
    )


def test_space_separated_negative_numbers_parse_on_non_string_flags_and_reject_strings():
    assert args_of("clips.gain", ["--deltaDb", "-3"]) == {"deltaDb": -3}
    assert args_of("clips.pitch", ["--semitones", "-12"]) == {"semitones": -12}
    assert args_of("modulators.map", ["--amount", "-0.5"]) == {"amount": -0.5}
    assert args_of("modulators.map", ["--amount", "-1.5e-1"]) == {"amount": -0.15}
    assert args_of("parameters.set", ["--value", "-0.60206"]) == {"value": -0.60206}
    assert args_of("audio.excerpt", ["--offsetBeats", "-4"]) == {"offsetBeats": -4}
    assert args_of("clips.pitch", ["--semitones", "-0"]) == {"semitones": 0}
    assert args_of("tracks.set", [TARGET_FLAG, "--name=-7"])["name"] == "-7"

    for method, rest in (
        ("tracks.set", [TARGET_FLAG, "--name", "-7"]),
        ("tracks.set", [TARGET_FLAG, "--name", "-7 Bass"]),
        ("clips.pitch", ["--semitones"]),
        ("clips.pitch", ["--semitones", "--dryRun"]),
        ("clips.pitch", ["--semitones", "-x"]),
        ("clips.pitch", ["--semitones", "-01"]),
        ("clips.pitch", ["--semitones", "-.5"]),
        ("clips.pitch", ["--semitones", "-1."]),
    ):
        with pytest.raises(ValueError, match="needs a value"):
            args_of(method, rest)


async def test_help_batch_schema_returns_json_for_all_exposed_methods():
    for argv in (["help", "batch", "--schema"], ["batch", "--help", "--schema"]):
        out = await cli.execute(argv)
        assert (out.code, out.stderr) == (0, "")
        payload = json.loads(out.stdout)
        assert payload == views.method("batch")
    for argv in (["help", "batch"], ["batch", "--help"]):
        plain = await cli.execute(argv)
        assert (plain.code, plain.stderr) == (0, "")
        assert "JSON Lines" in plain.stdout
    for name in views.names():
        out = await cli.execute(["help", name, "--schema"])
        assert (out.code, out.stderr) == (0, ""), name
        assert json.loads(out.stdout)["method"] == name

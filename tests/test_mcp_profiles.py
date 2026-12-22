import json
import os
import sys
from typing import Any

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.types import CallToolRequestParams, TextContent

from bitwig_agent.client import BridgeClient
from bitwig_agent.core import views
from bitwig_agent.core.mcp_schema import MAX_DESCRIPTION_CHARS, compact_description, slim_schema
from bitwig_agent.frontends import mcp
from bitwig_agent.protocol import TOOLS

pytestmark = pytest.mark.anyio

NO_CONTEXT: Any = None
BASELINE_TOOLS_LIST_BYTES = 657_379
HIDDEN = {name for name, spec in TOOLS.items() if not spec.expose}
EXPOSED = {name for name, spec in TOOLS.items() if spec.expose}


def _serialized_list_bytes(listing: Any) -> int:
    dumped = listing.model_dump(mode="json", by_alias=True, exclude_none=True)
    return len(json.dumps(dumped, separators=(",", ":")).encode())


def _has_forbidden_schema_meta(node: Any) -> bool:
    if isinstance(node, dict):
        if "title" in node or "description" in node:
            return True
        for key, value in node.items():
            if key in {"properties", "$defs", "patternProperties", "dependentSchemas"} and isinstance(value, dict):
                if any(_has_forbidden_schema_meta(child) for child in value.values()):
                    return True
            elif _has_forbidden_schema_meta(value):
                return True
        return False
    if isinstance(node, list):
        return any(_has_forbidden_schema_meta(item) for item in node)
    return False


def test_compact_description_edges():
    short = "Short tool summary."
    assert compact_description("status", short) == short

    sentence_text = "A" * 50 + ". " + "B" * 200 + "."
    trimmed_sentence = compact_description("tracks.list", sentence_text, limit=120)
    assert trimmed_sentence == "A" * 50 + '. Call help(topic="tracks.list") for full contract.'
    assert len(trimmed_sentence) <= 120

    exact_dot = "A" * 68 + "." + "B" * 200
    trimmed_dot = compact_description("tracks.get", exact_dot, limit=115)
    assert trimmed_dot.endswith('Call help(topic="tracks.get") for full contract.')
    assert len(trimmed_dot) <= 115

    word_break = ("word " * 60).strip()
    trimmed_words = compact_description("tracks.set", word_break, limit=120)
    assert "..." in trimmed_words
    assert trimmed_words.endswith('Call help(topic="tracks.set") for full contract.')
    assert len(trimmed_words) <= 120

    unbroken = "x" * 250
    trimmed_unbroken = compact_description("notes.set", unbroken, limit=120)
    assert "..." in trimmed_unbroken
    assert len(trimmed_unbroken) <= 120


def test_slim_schema_strips_annotations_but_preserves_literal_property_names():
    schema = {
        "title": "Root",
        "description": "Root prose",
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "description": {"type": "string", "title": "Description", "description": "User text", "minLength": 1},
            "title": {"type": "string", "title": "Title", "maxLength": 64},
            "items": {"type": "array", "items": [{"type": "integer", "title": "Idx", "minimum": 0}]},
        },
        "$defs": {
            "TrackRef": {
                "title": "TrackRef",
                "description": "Repeated ref prose",
                "type": "object",
                "required": ["kind", "id"],
                "properties": {"kind": {"const": "track", "type": "string", "title": "Kind"}},
            }
        },
    }
    slimmed = slim_schema(schema)
    assert not _has_forbidden_schema_meta(slimmed)
    assert set(slimmed["properties"]) == {"description", "title", "items"}
    assert slimmed["properties"]["description"] == {"type": "string", "minLength": 1}
    assert slimmed["properties"]["title"] == {"type": "string", "maxLength": 64}
    assert slimmed["properties"]["items"]["items"] == [{"type": "integer", "minimum": 0}]
    assert slimmed["$defs"]["TrackRef"]["required"] == ["kind", "id"]
    assert slimmed["$defs"]["TrackRef"]["properties"]["kind"] == {"const": "track", "type": "string"}


async def test_default_all_profile_is_at_least_50_percent_smaller_than_baseline():
    listed = await mcp.list_tools(NO_CONTEXT, None)
    size = _serialized_list_bytes(listed)
    assert len(listed.tools) == len(EXPOSED) + 1
    assert size <= BASELINE_TOOLS_LIST_BYTES // 2
    assert size < 300_000
    for tool in listed.tools:
        if tool.name != views.HELP_NAME:
            assert len(tool.description or "") <= MAX_DESCRIPTION_CHARS
            assert not _has_forbidden_schema_meta(tool.input_schema)


@pytest.mark.parametrize("profile", views.PROFILES)
async def test_every_profile_has_valid_schemas_and_no_hidden_methods(profile):
    listed = await mcp.list_tools(NO_CONTEXT, None, profile=profile)
    names = {views.canonical(tool.name) for tool in listed.tools}
    assert not (names & HIDDEN)
    assert views.HELP_NAME in names
    if profile == "all":
        assert views.CALL_NAME not in names
    else:
        assert len(listed.tools) < 128
        assert views.CALL_NAME in names
    for tool in listed.tools:
        assert tool.input_schema["type"] == "object"
        assert isinstance(tool.input_schema["properties"], dict)
        assert "timeoutMs" not in tool.input_schema["properties"]
        assert "timeoutMs" not in tool.input_schema.get("required", [])


async def test_profile_tool_counts_and_compact_budget():
    compact = await mcp.list_tools(NO_CONTEXT, None, profile="compact")
    assert len(compact.tools) < 30
    assert _serialized_list_bytes(compact) < 40_000
    compact_names = {views.canonical(tool.name) for tool in compact.tools}
    assert {"status", "context.get", "help", "call", "batch", "tracks.list", "notes.set", "song.view"} <= compact_names

    core = await mcp.list_tools(NO_CONTEXT, None, profile="core")
    core_names = {views.canonical(tool.name) for tool in core.tools}
    assert 70 <= len(core.tools) < 128
    assert {
        "tracks.list",
        "clips.insert",
        "notes.set",
        "devices.insert",
        "automation.points.set",
        "playback.check",
    } <= core_names
    assert not ({"grid.apply", "devices.sampler.get", "presets.audition", "diagnostics.get"} & core_names)

    mix = await mcp.list_tools(NO_CONTEXT, None, profile="mix")
    mix_names = {views.canonical(tool.name) for tool in mix.tools}
    assert 45 <= len(mix.tools) < 128
    assert {
        "tracks.routing.set",
        "devices.sidechain.set",
        "meters.get",
        "playback.check",
        "project.analyzeTree",
        "presets.audition",
    } <= mix_names

    grid = await mcp.list_tools(NO_CONTEXT, None, profile="grid")
    grid_names = {views.canonical(tool.name) for tool in grid.tools}
    assert 35 <= len(grid.tools) < 128
    assert {"grid.describe", "grid.export", "grid.apply", "grid.probe", "grid.render", "modulators.map"} <= grid_names


@pytest.mark.parametrize("profile", views.PROFILES)
async def test_profiles_compose_with_read_only_and_hide_all_write_tools(profile):
    listed = await mcp.list_tools(NO_CONTEXT, None, read_only=True, profile=profile)
    for tool in listed.tools:
        canonical = views.canonical(tool.name)
        if canonical == views.HELP_NAME:
            assert tool.annotations is not None
            assert tool.annotations.read_only_hint is True
            assert tool.annotations.destructive_hint is False
        elif canonical == views.CALL_NAME:
            assert tool.annotations is not None
            assert tool.annotations.read_only_hint is False
            assert tool.annotations.open_world_hint is False
        else:
            assert views.read_only_allowed(canonical, allow_local_files=True), canonical

    strict_ro = await mcp.list_tools(NO_CONTEXT, None, read_only=True, allow_local_files=False, profile=profile)
    for tool in strict_ro.tools:
        canonical = views.canonical(tool.name)
        if canonical in {views.HELP_NAME, views.CALL_NAME}:
            assert tool.annotations is not None
            assert tool.annotations.read_only_hint is True
            assert tool.annotations.destructive_hint is False
        else:
            assert views.read_only_allowed(canonical, allow_local_files=False), canonical


async def test_generic_call_writable_annotations_and_help_full_schema():
    compact = await mcp.list_tools(NO_CONTEXT, None, profile="compact")
    call_tool = next(tool for tool in compact.tools if tool.name == views.CALL_NAME)
    assert call_tool.annotations is not None
    assert call_tool.annotations.read_only_hint is False
    assert call_tool.annotations.open_world_hint is True

    info = views.help("actions.list")
    props = info["inputSchema"]["properties"]
    assert "substring" in props["query"]["description"].lower()
    assert "exact" in props["category"]["description"].lower()
    assert "format" in props
    assert "fields" in props
    assert "timeoutMs" in props

    mcp_help = await mcp.call_tool(NO_CONTEXT, CallToolRequestParams(name="help", arguments={"topic": "tracks.set"}))
    assert mcp_help.is_error is False
    assert mcp_help.structured_content is not None
    mcp_schema = mcp_help.structured_content["inputSchema"]
    assert "timeoutMs" not in mcp_schema["properties"]
    assert "timeoutMs" not in mcp_schema.get("required", [])
    assert "target" in mcp_schema["required"]

    via_call = await mcp.call_tool(
        NO_CONTEXT,
        CallToolRequestParams(name="call", arguments={"method": "help", "params": {"topic": "batch"}}),
    )
    assert via_call.is_error is False
    assert via_call.structured_content is not None
    assert "timeoutMs" not in via_call.structured_content["inputSchema"]["properties"]
    assert "timeoutMs" in views.help("tracks.set")["inputSchema"]["properties"]


async def test_generic_call_dispatches_public_methods_and_supports_shaping(host, monkeypatch):
    monkeypatch.setenv("BITWIG_AGENT_PORT", str(host.port))
    host.reply = lambda req: {"id": req["id"], "result": {"tracks": [{"name": "Bass"}]}}

    dotted = await mcp.call_tool(
        NO_CONTEXT,
        CallToolRequestParams(name="call", arguments={"method": "tracks.list", "params": {}}),
    )
    assert dotted.is_error is False
    assert dotted.structured_content == {"tracks": [{"name": "Bass"}]}

    underscored = await mcp.call_tool(
        NO_CONTEXT,
        CallToolRequestParams(name="call", arguments={"method": "tracks_list"}),
    )
    assert underscored.is_error is False
    assert underscored.structured_content == {"tracks": [{"name": "Bass"}]}

    shaped = await mcp.call_tool(
        NO_CONTEXT,
        CallToolRequestParams(
            name="call",
            arguments={"method": "tracks.list", "params": {"format": "tsv", "fields": ["name"]}},
        ),
    )
    assert shaped.is_error is False
    assert isinstance(shaped.content[0], TextContent)
    assert shaped.content[0].text == "name\nBass\n"

    helped = await mcp.call_tool(
        NO_CONTEXT,
        CallToolRequestParams(name="call", arguments={"method": "help", "params": {"topic": "tracks_list"}}),
    )
    assert helped.is_error is False
    assert helped.structured_content is not None
    assert helped.structured_content["tool"] == "tracks.list"
    assert host.connections == 3


async def test_generic_call_uses_injected_client(host):
    host.reply = lambda req: {"id": req["id"], "result": {"tracks": []}}
    client = BridgeClient(host.port)
    response = await mcp.call_tool(
        NO_CONTEXT,
        CallToolRequestParams(name="call", arguments={"method": "tracks.list"}),
        client=client,
    )
    assert response.is_error is False
    assert response.structured_content == {"tracks": []}
    assert host.connections == 1


@pytest.mark.parametrize(
    ("arguments", "expected_code"),
    [
        ({}, "invalid_params"),
        ({"method": ""}, "invalid_params"),
        ({"method": 123}, "invalid_params"),
        ({"method": "tracks.list", "params": []}, "invalid_params"),
        ({"method": "tracks.list", "extra": True}, "invalid_params"),
        ({"method": "call", "params": {"method": "status"}}, "invalid_params"),
        ({"method": "tracks.list", "params": {"timeoutMs": 1000}}, "invalid_params"),
        ({"method": "grid.modules.insert", "params": {}}, "unknown_method"),
        ({"method": "project.delete", "params": {}}, "unknown_method"),
    ],
)
async def test_generic_call_rejects_hidden_unknown_and_invalid_inputs_before_tcp(
    host, monkeypatch, arguments, expected_code
):
    monkeypatch.setenv("BITWIG_AGENT_PORT", str(host.port))
    response = await mcp.call_tool(NO_CONTEXT, CallToolRequestParams(name="call", arguments=arguments))
    assert response.is_error is True
    assert response.structured_content is not None
    assert response.structured_content["code"] == expected_code
    assert host.connections == 0


async def test_generic_call_enforces_read_only_mode(host, monkeypatch):
    monkeypatch.setenv("BITWIG_AGENT_PORT", str(host.port))
    host.reply = lambda req: {"id": req["id"], "result": {"tracks": []}}

    refused = await mcp.call_tool(
        NO_CONTEXT,
        CallToolRequestParams(name="call", arguments={"method": "transport.set", "params": {"tempo": 120.0}}),
        read_only=True,
    )
    assert refused.is_error is True
    assert refused.structured_content is not None
    assert (refused.structured_content["code"], refused.structured_content["reason"]) == ("refused", "read_only")
    assert host.connections == 0

    allowed = await mcp.call_tool(
        NO_CONTEXT,
        CallToolRequestParams(name="call", arguments={"method": "tracks.list", "params": {}}),
        read_only=True,
    )
    assert allowed.is_error is False
    assert allowed.structured_content == {"tracks": []}
    assert host.connections == 1


def test_invalid_profile_fails_closed():
    with pytest.raises(ValueError, match="Unknown MCP profile"):
        views.tools(profile="invalid")
    with pytest.raises(ValueError, match="Unknown MCP profile"):
        mcp.create_server(profile="invalid")


def test_main_rejects_invalid_env_profile(monkeypatch):
    monkeypatch.setenv(mcp.PROFILE_ENV, "invalid")
    with pytest.raises(SystemExit) as exc:
        mcp.main([])
    assert exc.value.code == 2


async def test_stdio_profile_flag_and_env_var_compose_with_read_only(host):
    host.reply = lambda req: {"id": req["id"], "result": {"tracks": [{"name": "Lead"}]}}
    env = dict(os.environ, BITWIG_AGENT_PORT=str(host.port))

    params = StdioServerParameters(
        command=sys.executable,
        args=["-c", "from bitwig_agent.frontends.mcp import main; main(['--profile=compact', '--read-only'])"],
        env=env,
    )
    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
        await session.initialize()
        listed = await session.list_tools()
        names = {tool.name for tool in listed.tools}
        assert len(listed.tools) < 20
        assert {"status", "tracks_list", "call", "help"} <= names
        assert "tracks_set" not in names
        assert "batch" not in names

        ok = await session.call_tool("call", {"method": "tracks.list", "params": {}})
        assert ok.is_error is False
        assert ok.structured_content == {"tracks": [{"name": "Lead"}]}

        blocked = await session.call_tool("call", {"method": "transport.set", "params": {"tempo": 128.0}})
        assert blocked.is_error is True
        assert blocked.structured_content is not None
        assert blocked.structured_content["reason"] == "read_only"

        hidden = await session.call_tool("call", {"method": "grid.modules.insert", "params": {}})
        assert hidden.is_error is True
        assert hidden.structured_content is not None
        assert hidden.structured_content["code"] == "unknown_method"

    env_profile = StdioServerParameters(
        command=sys.executable,
        args=["-c", "from bitwig_agent.frontends.mcp import main; main([])"],
        env={**env, mcp.PROFILE_ENV: "grid"},
    )
    async with stdio_client(env_profile) as (read, write), ClientSession(read, write) as session:
        await session.initialize()
        grid_tools = await session.list_tools()
        grid_names = {tool.name for tool in grid_tools.tools}
        assert len(grid_tools.tools) < 128
        assert {"grid_apply", "grid_export", "call", "help"} <= grid_names
        assert "scenes_launch" not in grid_names

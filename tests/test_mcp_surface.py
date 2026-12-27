import json
import re
from pathlib import Path
from typing import Any

import pytest
from fakes import SPEC, FakeGrid
from fakes import execute_cli as execute
from mcp.shared.exceptions import MCPError
from mcp.types import CallToolRequestParams

from bitwig_agent.core import views
from bitwig_agent.core.invoke import Error, invoke
from bitwig_agent.frontends.mcp import call_tool, create_server, list_tools
from bitwig_agent.protocol import TOOLS
from bitwig_agent.protocol.annotations import VERBS, resolve, verb
from bitwig_agent.protocol.base import TRACK
from bitwig_agent.protocol.topics import LOOP, TOPICS

pytestmark = pytest.mark.anyio

NO_CONTEXT: Any = None  # the handlers ignore the request context
ROOT = Path(__file__).resolve().parents[1]
HIDDEN = {
    "grid.catalog",
    "grid.get",
    "grid.parameters.set",
    "grid.voicing.get",
    "grid.voicing.set",
    "grid.modules.insert",
    "grid.modules.replace",
    "grid.modules.set",
    "grid.modules.move",
    "grid.modules.delete",
    "grid.connections.set",
}
EXPOSED = [name for name, spec in TOOLS.items() if spec.expose]


def test_only_grid_write_parts_that_grid_apply_covers_are_hidden():
    assert {name for name, spec in TOOLS.items() if not spec.expose} == HIDDEN


def test_every_method_has_annotations_and_derived_reads_agree_with_the_table():
    for name, spec in TOOLS.items():
        assert spec.annotations is not None or verb(name) in VERBS, f"{name} is a custom verb without annotations"
        annotations = resolve(name, spec.annotations)
        if spec.annotations is None:
            assert annotations.read_only is spec.read_only, name
        else:
            assert not (annotations.read_only and not spec.read_only), name


def test_explicit_annotations_are_only_for_custom_verbs_or_overrides_that_differ():
    for name, spec in TOOLS.items():
        assert spec.annotations is None or verb(name) not in VERBS or spec.annotations != VERBS[verb(name)], name


def test_tools_that_write_files_or_retrigger_are_not_read_only_or_idempotent():
    annotations = resolve("grid.render", TOOLS["grid.render"].annotations)
    assert annotations.read_only is False
    assert annotations.destructive is True
    annotations = resolve("grid.export", TOOLS["grid.export"].annotations)
    assert annotations.read_only is True
    assert annotations.destructive is False
    for name in ("clips.launch", "scenes.launch"):
        annotations = resolve(name, TOOLS[name].annotations)
        assert annotations.idempotent is False
        assert annotations.destructive is False
    for name in ("export.audio", "audio.capture", "grid.probe", "project.saveAs", "project.save"):
        assert resolve(name, TOOLS[name].annotations).destructive is True


@pytest.mark.parametrize("name", EXPOSED)
def test_advertised_description_is_compact_and_points_to_help_when_shortened(name):
    spec = TOOLS[name]
    advertised = next(view.description for view in views.tools() if view.name == name)
    cleaned = " ".join(spec.description.split())
    assert len(advertised) <= 220
    assert "Full guide" not in advertised
    if len(cleaned) <= 220:
        assert advertised == cleaned
    else:
        assert advertised.endswith(f'Call help(topic="{name}") for full contract.')


def test_core_write_tools_keep_their_call_critical_facts_in_help():
    expected = {
        "notes.set": ("velocity", "range", "already_matched"),
        "clips.set": ("stopped",),
        "notes.get": ("range", "exact"),
        "devices.insert": ("requestedIdentifierVerified",),
        "tracks.set": ("display",),
        "grid.apply": ("dryRun", "customName"),
    }
    for name, words in expected.items():
        full = views.help(name)["description"]
        for word in words:
            assert word in full, (name, word)
        advertised = next(view.description for view in views.tools() if view.name == name)
        assert f'help(topic="{name}")' in advertised


def agent_texts(with_help=False):
    texts = {f"description of {name}": TOOLS[name].description for name in EXPOSED}
    texts |= {f"topic {name}": text for name, text in TOPICS.items()}
    if with_help:
        texts["tool help"] = views.HELP_DESCRIPTION
    texts["USAGE.md"] = (ROOT / "USAGE.md").read_text(encoding="utf-8")
    for path in sorted((ROOT / "skills").rglob("*.md")):
        texts[str(path.relative_to(ROOT))] = path.read_text(encoding="utf-8")
    return texts


def test_nothing_an_agent_reads_names_an_unexposed_method():
    pattern = re.compile("|".join(re.escape(name) + r"(?!\w)" for name in sorted(HIDDEN)))
    for where, text in agent_texts(with_help=True).items():
        assert not pattern.search(text), f"{where} names an unexposed method"


def test_nothing_an_agent_reads_names_a_method_that_does_not_exist():
    domains = {name.split(".")[0] for name in TOOLS if "." in name}
    token = re.compile(r"`((?:" + "|".join(sorted(domains)) + r")\.[a-z][A-Za-z]*(?:\.[a-z][A-Za-z]*)*)`")
    for where, text in agent_texts().items():
        unknown = sorted({name for name in token.findall(text) if name not in TOOLS})
        assert not unknown, f"{where} names methods that do not exist: {unknown}"


def test_help_lists_topics_and_exposed_tools_and_rejects_the_unknown():
    listing = views.help()
    assert {"loop", "outcomes", "recovery"} <= set(listing["topics"])
    assert set(listing["tools"]) == set(EXPOSED)
    with pytest.raises(ValueError, match="Unknown topic or tool"):
        views.help("grid.modules.insert")


def test_help_for_a_tool_returns_its_full_text():
    for name in ("grid.apply", "tracks.set"):
        assert views.help(name)["description"] == TOOLS[name].description


def test_instructions_carry_the_loop_topic():
    assert views.instructions().startswith(LOOP)


def test_method_description_refuses_unexposed_methods():
    with pytest.raises(ValueError, match="Unknown method"):
        views.method("grid.voicing.set")
    assert views.method("grid.apply")["description"] == TOOLS["grid.apply"].description


async def test_invoke_refuses_unexposed_methods_before_validation_or_tcp(host, monkeypatch):
    monkeypatch.setenv("BITWIG_AGENT_PORT", str(host.port))
    envelope = await invoke("grid.modules.insert", {})
    assert isinstance(envelope, Error)
    assert envelope.error["code"] == "unknown_method"
    assert "help" in envelope.error["message"]
    assert host.connections == 0


@pytest.mark.parametrize("timeout", [99, 5000, 10001, True])
async def test_mcp_refuses_timeout_ms_but_the_core_still_validates_it(host, monkeypatch, timeout):
    monkeypatch.setenv("BITWIG_AGENT_PORT", str(host.port))
    response = await call_tool(NO_CONTEXT, CallToolRequestParams(name="tracks.list", arguments={"timeoutMs": timeout}))
    assert response.is_error is True
    assert response.structured_content["code"] == "invalid_params"
    assert "timeoutMs" in response.structured_content["message"]
    assert host.connections == 0


async def test_surface_lists_exposed_tools_with_help_and_no_timeout(mcp_session):
    listed = (await mcp_session.list_tools()).tools
    assert [tool.name for tool in listed] == [views.tool_name(name) for name in [*EXPOSED, "help"]]
    for tool in listed:
        assert "timeoutMs" not in tool.input_schema["properties"]
        assert "timeoutMs" not in tool.input_schema.get("required", [])
    by_name = {views.canonical(tool.name): tool for tool in listed}
    assert by_name["tracks.list"].annotations.read_only_hint is True
    assert by_name["tracks.delete"].annotations.destructive_hint is True
    assert by_name["tracks.delete"].annotations.idempotent_hint is True
    assert by_name["tracks.insert"].annotations.destructive_hint is False
    assert by_name["tracks.set"].annotations.idempotent_hint is True
    for method in ("notes.set", "automation.points.set"):
        hints = by_name[method].annotations
        assert hints.read_only_hint is False
        assert hints.destructive_hint is True
        assert hints.idempotent_hint is False
    analysis = by_name["audio.analyze"]
    assert "spectrogramPath" in analysis.input_schema["properties"]
    assert analysis.annotations.read_only_hint is False
    assert analysis.annotations.destructive_hint is True
    assert analysis.annotations.open_world_hint is False
    assert TOOLS["audio.analyze"].read_only is True  # No project write or write outcome.
    assert by_name["actions.invoke"].annotations.open_world_hint is True
    assert by_name["tracks.list"].annotations.open_world_hint is False


async def test_surface_hides_unexposed_methods_as_protocol_errors(host, monkeypatch):
    monkeypatch.setenv("BITWIG_AGENT_PORT", str(host.port))
    for name in HIDDEN:
        with pytest.raises(MCPError, match="Unknown method"):
            await call_tool(NO_CONTEXT, CallToolRequestParams(name=name, arguments={}))
    assert host.connections == 0


async def test_result_object_is_the_structured_content_without_wrapper(mcp_session, host):
    result = {"outcome": "applied", "tracks": []}
    host.reply = lambda request: {"id": request["id"], "result": result}
    response = await mcp_session.call_tool("tracks.list", {})
    assert response.is_error is False
    assert response.structured_content == result
    assert json.loads(response.content[0].text) == result


async def test_error_object_is_the_structured_content_and_flags_is_error(mcp_session, host):
    error = {"code": "stale", "reason": "target_changed", "message": "changed", "next": "tracks.list"}
    host.reply = lambda request: {"id": request["id"], "error": error}
    response = await mcp_session.call_tool("tracks.list", {})
    assert response.is_error is True
    assert response.structured_content == error


async def test_help_tool_serves_topics_and_method_docs(mcp_session):
    topics = await mcp_session.call_tool("help", {})
    assert topics.is_error is False
    assert "loop" in topics.structured_content["topics"]
    guide = await mcp_session.call_tool("help", {"topic": "outcomes"})
    assert "unknown" in guide.structured_content["text"]
    method = await mcp_session.call_tool("help", {"topic": "grid.apply"})
    assert method.structured_content["description"] == TOOLS["grid.apply"].description
    missing = await mcp_session.call_tool("help", {"topic": "grid.modules.insert"})
    assert missing.is_error is True
    assert missing.structured_content["code"] == "invalid_params"


@pytest.mark.parametrize("arguments", [{"topic": 5}, {"topic": None, "extra": 1}, {"other": "x"}])
async def test_help_validates_its_arguments(arguments):
    response = await call_tool(NO_CONTEXT, CallToolRequestParams(name="help", arguments=arguments))
    assert response.is_error is True
    assert response.structured_content["code"] == "invalid_params"


@pytest.mark.parametrize(
    "arguments",
    [
        ["grid.modules.insert"],
        ["grid", "modules", "insert", "--nonsense=1"],
        ["grid", "modules", "insert", f"--trackId={TRACK}", "--deviceIndex=0", "--timeoutMs=oops"],
        ["help", "grid.modules.insert"],
        ["grid", "modules", "insert", "--help"],
    ],
)
async def test_cli_refuses_unexposed_methods_before_parsing_fields(host, monkeypatch, arguments):
    monkeypatch.setenv("BITWIG_AGENT_PORT", str(host.port))
    payload, code = await execute(arguments)
    assert code == 2
    assert payload["error"]["code"] == "unknown_method"
    assert "grid.modules.insert" in payload["error"]["message"] or "grid.modules" in payload["error"]["message"]
    assert host.connections == 0


async def test_handlers_run_in_process_for_help_unexposed_and_methods(host, monkeypatch):
    monkeypatch.setenv("BITWIG_AGENT_PORT", str(host.port))
    host.reply = lambda request: {"id": request["id"], "result": {"outcome": "not_applied", "reason": "busy"}}
    listed = await list_tools(NO_CONTEXT, None)
    assert listed.tools[-1].name == "help"
    assert (await call_tool(NO_CONTEXT, CallToolRequestParams(name="help"))).is_error is False
    bad_topic = await call_tool(NO_CONTEXT, CallToolRequestParams(name="help", arguments={"topic": "nope"}))
    assert bad_topic.is_error is True
    with pytest.raises(MCPError):
        await call_tool(NO_CONTEXT, CallToolRequestParams(name="grid.voicing.set"))
    flagged = await call_tool(
        NO_CONTEXT,
        CallToolRequestParams(
            name="tracks.select", arguments={"target": {"kind": "track", "id": TRACK, "name": "Lead"}}
        ),
    )
    assert flagged.is_error is True
    assert flagged.structured_content["outcome"] == "not_applied"
    refused = await call_tool(NO_CONTEXT, CallToolRequestParams(name="tracks.select", arguments={}))
    assert refused.is_error is True
    assert refused.structured_content["code"] == "invalid_params"
    assert create_server().name == "Bitwig Agent"


async def test_grid_apply_still_reaches_the_hidden_blocks_through_the_client():
    host = FakeGrid()
    envelope = await invoke("grid.apply", SPEC, client=host)
    assert not isinstance(envelope, Error)
    assert envelope.result["outcome"] == "applied"
    reached = {method for method, _ in host.calls}
    assert {"grid.modules.insert", "grid.modules.set", "grid.connections.set"} <= reached


@pytest.mark.parametrize("name", ["no.such.tool", "grid.modules.insert"])
async def test_timeout_ms_does_not_change_how_an_unknown_or_hidden_name_is_refused(name):
    with pytest.raises(MCPError, match="Unknown method"):
        await call_tool(NO_CONTEXT, CallToolRequestParams(name=name, arguments={"timeoutMs": 5000}))


def test_refs_and_values_topics_state_what_the_skill_relies_on():
    refs, values = TOPICS["refs"], TOPICS["values"]
    for fact in ("identity", "target_not_found", "chains.list", "same name", "same type and name", "preset"):
        assert fact in refs
    for fact in ("0.00 %", "pan 0.5 is centre", "expect is optional", "{display", "{label"):
        assert fact in values


TOOL_NAME = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")


async def test_tool_names_are_valid_for_strict_clients_and_map_back_to_the_methods():
    listed = [tool.name for tool in (await list_tools(NO_CONTEXT, None)).tools]
    assert len(set(listed)) == len(listed)
    assert all(TOOL_NAME.fullmatch(name) for name in listed)
    assert {views.canonical(name) for name in listed} == {*EXPOSED, views.HELP_NAME}
    assert "tracks_list" in listed
    assert "tracks.list" not in listed


async def test_a_call_through_the_underscore_name_reaches_the_same_handler(core, host):
    underscore = await call_tool(NO_CONTEXT, CallToolRequestParams(name="tracks_list", arguments={}))
    dotted = await call_tool(NO_CONTEXT, CallToolRequestParams(name="tracks.list", arguments={}))
    assert underscore.structured_content == dotted.structured_content
    assert [r["method"] for r in host.requests[-2:]] == ["tracks.list"] * 2


async def test_batch_and_help_accept_either_spelling(core, host):
    for spelling in ("tracks_list", "tracks.list"):
        batch = await call_tool(
            NO_CONTEXT, CallToolRequestParams(name="batch", arguments={"calls": [{"method": spelling}]})
        )
        assert "is a read" in batch.structured_content["message"], spelling
        assert "tracks.list" in batch.structured_content["message"], spelling
        helped = await call_tool(NO_CONTEXT, CallToolRequestParams(name="help", arguments={"topic": spelling}))
        assert helped.structured_content["tool"] == "tracks.list"

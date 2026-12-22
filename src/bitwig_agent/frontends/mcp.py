"""MCP stdio adapter over the core.

Public SDK APIs: https://github.com/modelcontextprotocol/python-sdk/tree/v2.3.0
Importing this module does not create a server or configure any global client.
"""

from __future__ import annotations

import argparse
import asyncio
from typing import Any

from mcp.server import Server, ServerRequestContext
from mcp.server.stdio import stdio_server
from mcp.shared.exceptions import MCPError
from mcp.types import (
    INVALID_PARAMS,
    CallToolRequestParams,
    CallToolResult,
    ListToolsResult,
    PaginatedRequestParams,
    TextContent,
    Tool,
    ToolAnnotations,
)

from bitwig_agent.core import batch, shaping, views
from bitwig_agent.core.invoke import Envelope, Error, ask_help, invalid_params, invoke, refuse_timeout
from bitwig_agent.core.serialize import dumps
from bitwig_agent.core.shaping import Shape


def text_result(payload: dict[str, Any], is_error: bool) -> CallToolResult:
    return CallToolResult(
        content=[TextContent(type="text", text=dumps(payload))],
        structured_content=payload,
        is_error=is_error,
    )


def envelope_result(envelope: Envelope, name: str = "", shape: Shape | None = None) -> CallToolResult:
    """The result object as structured content and JSON text; a text format or view is text content only."""
    if isinstance(envelope, Error):
        return text_result(envelope.error, True)
    if shape is None or shape.plain:
        return text_result(envelope.result, envelope.failed)
    try:
        shaped = shaping.apply(name, envelope.result, shape)
    except ValueError as exc:
        return envelope_result(invalid_params(name, exc))
    warnings = [TextContent(type="text", text=dumps(warning)) for warning in shaped.warnings]
    if shaped.text is None:
        result = text_result(shaped.result, envelope.failed)
        return result.model_copy(update={"content": [*result.content, *warnings]})
    return CallToolResult(content=[TextContent(type="text", text=shaped.text), *warnings], is_error=envelope.failed)


async def list_tools(
    ctx: ServerRequestContext,
    params: PaginatedRequestParams | None,
    *,
    read_only: bool = False,
    allow_local_files: bool = True,
) -> ListToolsResult:
    return ListToolsResult(
        tools=[
            Tool(
                name=views.tool_name(view.name),
                description=view.description,
                input_schema=view.input_schema,
                annotations=ToolAnnotations(
                    read_only_hint=view.annotations.read_only,
                    destructive_hint=view.annotations.destructive,
                    idempotent_hint=view.annotations.idempotent,
                    open_world_hint=view.annotations.open_world,
                ),
            )
            for view in views.tools(read_only=read_only, allow_local_files=allow_local_files)
        ]
    )


def spell_methods(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """Method names given as tool names (`tracks_set`) in a batch or a help topic become the method's own."""
    if name == "batch" and isinstance(arguments.get("calls"), list):
        calls = [
            {**call, "method": views.canonical(call["method"])}
            if isinstance(call, dict) and isinstance(call.get("method"), str)
            else call
            for call in arguments["calls"]
        ]
        return {**arguments, "calls": calls}
    if name == views.HELP_NAME and isinstance(arguments.get("topic"), str):
        return {**arguments, "topic": views.canonical(arguments["topic"])}
    return arguments


async def call_tool(
    ctx: ServerRequestContext,
    params: CallToolRequestParams,
    *,
    read_only: bool = False,
    allow_local_files: bool = True,
) -> CallToolResult:
    name = views.canonical(params.name)
    arguments = spell_methods(name, params.arguments or {})
    if name == views.HELP_NAME:
        return envelope_result(ask_help(arguments))
    if "timeoutMs" in arguments and views.exists(name):
        return envelope_result(refuse_timeout(name))
    if name == "batch" and (refused := batch.refuse_call_timeouts(arguments)) is not None:
        return envelope_result(refused)
    try:
        arguments, shape = shaping.split(name, arguments)
    except ValueError as exc:
        return envelope_result(invalid_params(name, exc))
    envelope = await invoke(name, arguments, read_only=read_only, allow_local_files=allow_local_files)
    if isinstance(envelope, Error) and envelope.error["code"] == "unknown_method":
        raise MCPError(INVALID_PARAMS, envelope.error["message"])
    return envelope_result(envelope, name, shape)


def create_server(*, read_only: bool = False, allow_local_files: bool = True) -> Server:
    async def _list(ctx: ServerRequestContext, params: PaginatedRequestParams | None) -> ListToolsResult:
        return await list_tools(ctx, params, read_only=read_only, allow_local_files=allow_local_files)

    async def _call(ctx: ServerRequestContext, params: CallToolRequestParams) -> CallToolResult:
        return await call_tool(ctx, params, read_only=read_only, allow_local_files=allow_local_files)

    return Server(
        "Bitwig Agent",
        version=views.version(),
        instructions=views.instructions(),
        on_list_tools=_list,
        on_call_tool=_call,
    )


async def run(*, read_only: bool = False) -> None:
    server = create_server(read_only=read_only)
    async with stdio_server() as (read_stream, write_stream):
        await server.run(read_stream, write_stream, server.create_initialization_options())


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="bitwig-agent-mcp")
    parser.add_argument(
        "--read-only",
        action="store_true",
        help="Refuse mutating calls and hide write tools from list_tools.",
    )
    args = parser.parse_args(argv)
    asyncio.run(run(read_only=args.read_only))


if __name__ == "__main__":
    main()

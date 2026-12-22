"""MCP stdio adapter over the core.

Public SDK APIs: https://github.com/modelcontextprotocol/python-sdk/tree/v2.3.0
Importing this module does not create a server or configure any global client.
"""

from __future__ import annotations

import argparse
import asyncio
import os
from dataclasses import dataclass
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
from bitwig_agent.core.invoke import (
    BridgeClient,
    Envelope,
    Error,
    ask_help,
    invalid_params,
    invalid_params_error,
    invoke,
    refuse_timeout,
)
from bitwig_agent.core.serialize import dumps
from bitwig_agent.core.shaping import Shape

PROFILE_ENV = "BITWIG_AGENT_MCP_PROFILE"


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
    profile: str = views.DEFAULT_PROFILE,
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
            for view in views.tools(
                read_only=read_only,
                allow_local_files=allow_local_files,
                profile=profile,
            )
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


@dataclass(frozen=True)
class _DispatchOptions:
    client: BridgeClient | None = None
    read_only: bool = False
    allow_local_files: bool = True


async def _dispatch_method(
    name: str,
    arguments: dict[str, Any],
    options: _DispatchOptions,
    *,
    raise_unknown: bool,
) -> CallToolResult:
    arguments = spell_methods(name, arguments)
    if name == views.HELP_NAME:
        return envelope_result(ask_help(arguments, include_timeout=False))
    if "timeoutMs" in arguments and views.exists(name):
        return envelope_result(refuse_timeout(name))
    if name == "batch" and (refused := batch.refuse_call_timeouts(arguments)) is not None:
        return envelope_result(refused)
    try:
        arguments, shape = shaping.split(name, arguments)
    except ValueError as exc:
        return envelope_result(invalid_params(name, exc))
    envelope = await invoke(
        name,
        arguments,
        client=options.client,
        read_only=options.read_only,
        allow_local_files=options.allow_local_files,
    )
    if raise_unknown and isinstance(envelope, Error) and envelope.error["code"] == "unknown_method":
        raise MCPError(INVALID_PARAMS, envelope.error["message"])
    return envelope_result(envelope, name, shape)


async def _dispatch_generic_call(
    arguments: dict[str, Any],
    options: _DispatchOptions,
) -> CallToolResult:
    unknown = sorted(set(arguments) - {"method", "params"})
    if unknown:
        return envelope_result(invalid_params_error(f"call takes only method and params, got {', '.join(unknown)}"))
    method = arguments.get("method")
    if not isinstance(method, str) or not method:
        return envelope_result(invalid_params_error("call requires a non-empty string method"))
    call_params = arguments.get("params", {})
    if not isinstance(call_params, dict):
        return envelope_result(invalid_params_error("call params must be a JSON object"))
    target = views.canonical(method)
    if target == views.CALL_NAME:
        return envelope_result(invalid_params_error("call cannot invoke call recursively"))
    return await _dispatch_method(target, call_params, options, raise_unknown=False)


async def call_tool(
    ctx: ServerRequestContext,
    params: CallToolRequestParams,
    *,
    client: BridgeClient | None = None,
    read_only: bool = False,
    allow_local_files: bool = True,
) -> CallToolResult:
    name = views.canonical(params.name)
    arguments = params.arguments or {}
    options = _DispatchOptions(client=client, read_only=read_only, allow_local_files=allow_local_files)
    if name == views.CALL_NAME:
        return await _dispatch_generic_call(arguments, options)
    return await _dispatch_method(name, arguments, options, raise_unknown=True)


def create_server(
    client: BridgeClient | None = None,
    *,
    read_only: bool = False,
    allow_local_files: bool = True,
    profile: str = views.DEFAULT_PROFILE,
) -> Server:
    resolved_profile = views.resolve_profile(profile)

    async def _list(ctx: ServerRequestContext, params: PaginatedRequestParams | None) -> ListToolsResult:
        return await list_tools(
            ctx,
            params,
            read_only=read_only,
            allow_local_files=allow_local_files,
            profile=resolved_profile,
        )

    async def _call(ctx: ServerRequestContext, params: CallToolRequestParams) -> CallToolResult:
        return await call_tool(
            ctx,
            params,
            client=client,
            read_only=read_only,
            allow_local_files=allow_local_files,
        )

    return Server(
        "Bitwig Agent",
        version=views.version(),
        instructions=views.instructions(),
        on_list_tools=_list,
        on_call_tool=_call,
    )


async def run(*, read_only: bool = False, profile: str = views.DEFAULT_PROFILE) -> None:
    server = create_server(read_only=read_only, profile=profile)
    async with stdio_server() as (read_stream, write_stream):
        await server.run(read_stream, write_stream, server.create_initialization_options())


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="bitwig-agent-mcp")
    parser.add_argument(
        "--read-only",
        action="store_true",
        help="Refuse mutating calls and hide write tools from list_tools.",
    )
    parser.add_argument(
        "--profile",
        choices=views.PROFILES,
        default=None,
        help=f"Tool surface profile (default: ${PROFILE_ENV} or {views.DEFAULT_PROFILE}).",
    )
    args = parser.parse_args(argv)
    raw_profile = args.profile if args.profile is not None else os.environ.get(PROFILE_ENV, views.DEFAULT_PROFILE)
    try:
        profile = views.resolve_profile(raw_profile)
    except ValueError as exc:
        parser.error(str(exc))
    asyncio.run(run(read_only=args.read_only, profile=profile))


if __name__ == "__main__":
    main()

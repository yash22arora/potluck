"""The fake's MCP servers, and the session SwiggyClient uses in DRY_RUN.

Each surface is a real low-level MCP `Server`. A client reaches it through the
SDK's in-memory transport: JSON-RPC messages, `initialize`, `tools/list`,
`tools/call` — the same protocol as mcp.swiggy.com, minus the network.

Two kinds of failure, injected in two places, because that is where they
happen in real life:

  * Swiggy saying "no" (out of stock, slot taken, duplicate order, over the
    limit) is decided by the tool handlers, inside the server.
  * The connection going wrong (a timeout before or after the order went
    through, a 5xx, a dead token) is decided by `FakeSession`, on the client
    side of the wire, because the server never gets a say in those.
"""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from functools import cache
from pathlib import Path
from typing import Any

import jsonschema
from mcp import ClientSession, types
from mcp.client._memory import InMemoryTransport
from mcp.server import Server

from potluck.logging import get_logger
from potluck.swiggy import tokens
from potluck.swiggy.fake import tools as fake_tools
from potluck.swiggy.fake.world import FakeTimeout, world
from potluck.swiggy.servers import Surface

log = get_logger(__name__)

SNAPSHOT_DIR = Path(__file__).parent / "snapshot"

TOOLS: dict[Surface, list[fake_tools.Tool]] = {
    Surface.FOOD: fake_tools.FOOD,
    Surface.INSTAMART: fake_tools.INSTAMART,
    Surface.DINEOUT: fake_tools.DINEOUT_TOOLS,
}


@cache
def snapshot(surface: Surface) -> dict[str, dict]:
    """Real tool definitions recorded from Swiggy, by name. Empty if none yet."""
    path = SNAPSHOT_DIR / f"{surface.value}.json"
    if not path.exists():
        return {}
    data = json.loads(path.read_text())
    return {tool["name"]: tool for tool in data.get("tools", [])}


def served_definition(surface: Surface, tool: fake_tools.Tool) -> tuple[str, dict]:
    """The description and schema the fake advertises: Swiggy's own, when the
    snapshot has them, so prompts are developed against the real wording."""
    real = snapshot(surface).get(tool.name)
    if real:
        return real.get("description") or tool.description, real.get("input_schema") or tool.schema
    return tool.description, tool.schema


def _envelope(success: bool, payload: dict, message: str) -> types.CallToolResult:
    body = (
        {"success": True, "data": payload, "message": message}
        if success
        else {"success": False, "error": {"message": message}}
    )
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=json.dumps(body, ensure_ascii=False))],
        structured_content=body,
        is_error=not success,
    )


def build_server(surface: Surface) -> Server:
    by_name = {tool.name: tool for tool in TOOLS[surface]}

    async def list_tools(ctx, params) -> types.ListToolsResult:
        listed = []
        for tool in TOOLS[surface]:
            description, schema = served_definition(surface, tool)
            listed.append(types.Tool(name=tool.name, description=description, input_schema=schema))
        return types.ListToolsResult(tools=listed)

    async def call_tool(ctx, params: types.CallToolRequestParams) -> types.CallToolResult:
        args: dict[str, Any] = dict(params.arguments or {})
        world().calls.append((surface.value, params.name, args))
        tool = by_name.get(params.name)
        if tool is None:
            return _envelope(False, {}, f"Unknown tool {params.name} on the fake {surface} server.")
        _, schema = served_definition(surface, tool)
        try:
            jsonschema.validate(args, schema)
        except jsonschema.ValidationError as exc:
            return _envelope(False, {}, f"Invalid arguments for {tool.name}: {exc.message}")
        try:
            data, message = tool.handler(world(), args)
        except fake_tools.ToolError as exc:
            return _envelope(False, {}, str(exc))
        return _envelope(True, data, message)

    return Server(f"fake-swiggy-{surface.value}", on_list_tools=list_tools, on_call_tool=call_tool)


class FakeSession:
    """A ClientSession whose connection misbehaves when the world says so."""

    def __init__(self, surface: Surface, inner: ClientSession):
        self.surface = surface
        self._inner = inner

    async def list_tools(self, *args, **kwargs):
        return await self._inner.list_tools(*args, **kwargs)

    async def call_tool(self, name: str, arguments: dict[str, Any] | None = None, **kwargs):
        kind = world().take_failure(name)
        if kind:
            log.info("fake_swiggy_failure", surface=self.surface.value, tool=name, kind=kind)
        if kind == "timeout":
            raise FakeTimeout(f"{name} timed out before reaching Swiggy (fake).")
        if kind == "token_expired":
            raise tokens.NeedsAuthorization(
                "Swiggy returned 401; the token is no longer usable (fake)."
            )
        if kind == "server_error":
            return _envelope(False, {}, "Something went wrong on our side (HTTP 503). Try again.")
        result = await self._inner.call_tool(name, arguments or {}, **kwargs)
        if kind == "timeout_after_success":
            raise FakeTimeout(
                f"{name} timed out waiting for the reply (fake). It may have gone through."
            )
        return result


@asynccontextmanager
async def session(surface: Surface):
    """An initialized session with the fake server for `surface`."""
    server = build_server(surface)
    async with InMemoryTransport(server) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as client:
            await client.initialize()
            yield FakeSession(surface, client)

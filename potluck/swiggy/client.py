"""Talking to the Swiggy MCP servers.

Written against the MCP Python SDK 2.x. Three things changed from 1.x and each
one bites:

  * the transport is `streamable_http_client`, not `streamablehttp_client`
  * it yields two streams, not three
  * headers are no longer a parameter — you hand it a configured HTTP client,
    and the SDK's HTTP library is `httpx2`, a different package from `httpx`

Three modes (`Settings.swiggy_mode`):

  fake      DRY_RUN=true (default). None of the above runs: `SwiggyClient`
            talks to the fake servers in potluck/swiggy/fake over an in-memory
            transport, and no token is needed.
  practice  DRY_RUN=true with SWIGGY_DATA=live. Real Swiggy, with the calls that
            spend money stopped right here and answered locally (see
            `SPENDS_MONEY`). Everything above the client sees real data.
  live      DRY_RUN=false. Everything is real, ordering included.

The value this module adds beyond the transport is what happens when the token
stops working. Swiggy answers 401 (expired or invalid) or 419 (session revoked)
and, since there are no refresh tokens, the only correct response is to mark the
account as needing re-authorization and tell a human. Retrying is pointless.

There is a wrinkle: for tool calls the SDK converts a non-2xx response into a
JSON-RPC error and the HTTP status is lost on the way. So when a session fails
we ask the server directly what it thinks of the token, rather than guessing
from an error message.
"""

import itertools
import json
from contextlib import asynccontextmanager
from typing import Any

import httpx2
from mcp import ClientSession, types
from mcp.client.streamable_http import streamable_http_client
from sqlalchemy.ext.asyncio import AsyncSession

from potluck.config import get_settings
from potluck.logging import get_logger
from potluck.swiggy import tokens
from potluck.swiggy.servers import Surface, url_for

log = get_logger(__name__)

# Per the Swiggy docs: 401 invalid/expired, 419 session revoked.
DEAD_TOKEN_STATUSES = {401, 419}

# Generous read timeout because streamable HTTP holds SSE streams open.
TIMEOUT = httpx2.Timeout(30.0, read=300.0)


def _only_error(group: BaseExceptionGroup) -> BaseException | None:
    """The one real error inside the SDK's task-group wrapping, if there is one."""
    leaves: list[BaseException] = []

    def walk(g: BaseExceptionGroup) -> None:
        for exc in g.exceptions:
            walk(exc) if isinstance(exc, BaseExceptionGroup) else leaves.append(exc)

    walk(group)
    return leaves[0] if len(leaves) == 1 else None


def _status_in_exception_chain(exc: BaseException) -> int | None:
    """Some failures (the SSE GET stream) do raise a real HTTP error."""
    current: BaseException | None = exc
    for _ in range(10):
        if current is None:
            return None
        if isinstance(current, httpx2.HTTPStatusError):
            code = current.response.status_code
            if code in DEAD_TOKEN_STATUSES:
                return code
        current = current.__cause__ or current.__context__
    return None


async def _ask_server_about_token(url: str, access_token: str) -> int | None:
    """Open the endpoint with this token and read the status line, nothing more.

    A GET on a streamable HTTP endpoint is the read side of the stream, so it is
    safe: a bad token is refused before anything happens, and a good one leaves
    a stream we close immediately without reading.
    """
    headers = {
        "Authorization": f"Bearer {access_token}",
        "Accept": "text/event-stream",
    }
    try:
        async with httpx2.AsyncClient(timeout=httpx2.Timeout(10.0), follow_redirects=True) as http:
            async with http.stream("GET", url, headers=headers) as response:
                return response.status_code
    except Exception as exc:  # noqa: BLE001 - diagnostic only, never the main path
        log.debug("token_status_probe_failed", error=str(exc))
        return None


@asynccontextmanager
async def raw_session(surface: Surface, access_token: str):
    """A bare MCP session. Use SwiggyClient unless you know why you shouldn't."""
    url = url_for(surface)
    headers = {"Authorization": f"Bearer {access_token}"}
    async with httpx2.AsyncClient(
        headers=headers,
        timeout=TIMEOUT,
        follow_redirects=True,
    ) as http:
        async with streamable_http_client(url, http_client=http) as (read_stream, write_stream):
            async with ClientSession(read_stream, write_stream) as session:
                await session.initialize()
                yield session


# Never sent to Swiggy in practice mode, on any surface. Placing, checking
# out and booking spend money; confirming and checking a payment settle an order.
SPENDS_MONEY = frozenset(
    {"place_food_order", "checkout", "book_table", "confirm_order", "check_payment_status"}
)
_PLACES = {"place_food_order", "checkout", "book_table"}


def _practice_result(name: str, practice_id: int) -> types.CallToolResult:
    """What a money call returns in practice mode, in Swiggy's own envelope."""
    if name in _PLACES:
        body = {
            "success": True,
            "data": {"orderId": f"PRACTICE-{practice_id}", "status": "PRACTICE", "practice": True},
            "message": "Practice mode: nothing was sent to Swiggy, ordered or charged.",
        }
    else:
        body = {
            "success": False,
            "error": {"message": "Practice mode: there are no real orders to settle."},
        }
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=json.dumps(body))],
        structured_content=body,
        is_error=not body["success"],
    )


_practice_ids = itertools.count(1)


class SwiggyClient:
    """Token-aware wrapper around the three MCP surfaces.

    async with get_sessionmaker()() as db:
        client = SwiggyClient(db)
        tools = await client.list_tools(Surface.INSTAMART)
    """

    def __init__(self, db: AsyncSession, account_key: str = tokens.DEFAULT_ACCOUNT):
        self.db = db
        self.account_key = account_key

    @property
    def live(self) -> bool:
        """True when calls reach real Swiggy (practice or live mode)."""
        return get_settings().swiggy_mode != "fake"

    @property
    def practice(self) -> bool:
        return get_settings().swiggy_mode == "practice"

    @asynccontextmanager
    async def _session(self, surface: Surface):
        """A session for one call. The SDK runs every session inside a task group,
        so whatever goes wrong mid-call (a timeout, a dead token) comes out wrapped
        in an ExceptionGroup. Callers need to catch the error itself, so a lone
        error is unwrapped here, the same way for the fake and for real Swiggy."""
        try:
            async with self._open(surface) as session:
                yield session
        except BaseExceptionGroup as group:
            only = _only_error(group)
            if only is None:
                raise
            raise only from None

    @asynccontextmanager
    async def _open(self, surface: Surface):
        if not self.live:
            from potluck.swiggy import fake

            async with fake.session(surface) as session:
                yield session
            return

        token = await tokens.get_access_token(self.db, self.account_key)
        try:
            async with raw_session(surface, token) as session:
                yield session
        except tokens.NeedsAuthorization:
            raise
        except Exception as exc:
            status = _status_in_exception_chain(exc)
            if status is None:
                # The SDK swallowed the HTTP status, so go and ask.
                probed = await _ask_server_about_token(url_for(surface), token)
                if probed in DEAD_TOKEN_STATUSES:
                    status = probed
            if status is not None:
                await tokens.mark_needs_reauth(self.db, self.account_key)
                raise tokens.NeedsAuthorization(
                    f"Swiggy returned {status}; the token is no longer usable.",
                    self.account_key,
                ) from exc
            raise

    async def list_tools(
        self, surface: Surface, include_schema: bool = False
    ) -> list[dict[str, Any]]:
        """The tools a surface exposes.

        `include_schema` returns each tool's JSON input schema, which is how you
        find out that Instamart's search wants an `addressId` without guessing
        at parameter names.
        """
        async with self._session(surface) as session:
            result = await session.list_tools()

        tools = []
        for tool in result.tools:
            entry: dict[str, Any] = {
                "name": tool.name,
                "title": tool.title or "",
                "description": (tool.description or "").strip(),
            }
            if include_schema:
                entry["input_schema"] = tool.input_schema
            tools.append(entry)
        return tools

    async def call_tool(
        self,
        surface: Surface,
        name: str,
        arguments: dict[str, Any] | None = None,
    ):
        mode = get_settings().swiggy_mode
        if mode == "practice" and name in SPENDS_MONEY:
            log.info("swiggy_tool_call_stopped", surface=surface.value, tool=name, mode=mode)
            return _practice_result(name, next(_practice_ids))
        log.info("swiggy_tool_call", surface=surface.value, tool=name, mode=mode)
        async with self._session(surface) as session:
            result = await session.call_tool(name, arguments or {})
        if result.is_error:
            log.warning("swiggy_tool_error", surface=surface.value, tool=name)
        return result

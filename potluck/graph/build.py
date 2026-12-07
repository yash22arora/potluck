"""Assembling the graph and keeping its checkpoints in Postgres.

The checkpointer is LangGraph's `AsyncPostgresSaver`. It speaks psycopg 3, not
asyncpg, so it gets its own small connection pool on the same database; the
URL is the app's `DATABASE_URL` with the driver swapped. `setup()` creates its
tables (and runs its own migrations) the first time the graph is opened. It's
idempotent, and it lives outside Alembic because LangGraph owns that schema.

Opening is lazy: importing this module, starting the web app, or hitting
/healthz never needs the database. The first room event opens the pool.
"""

from __future__ import annotations

import asyncio

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.graph import START, StateGraph
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool
from sqlalchemy.engine import make_url

from potluck.config import get_settings
from potluck.graph import nodes
from potluck.graph.state import Deps, Plan

POOL_SIZE = 4


def build(checkpointer) -> object:
    graph = StateGraph(Plan, context_schema=Deps)
    graph.add_node(
        "understand",
        nodes.understand,
        destinations=("need_address", "ask_address", "await_answer", "__end__"),
    )
    graph.add_node(
        "need_address", nodes.need_address, destinations=("ask_address", "build_cart", "__end__")
    )
    graph.add_node(
        "ask_address",
        nodes.ask_address,
        destinations=("ask_address", "understand", "build_cart", "__end__"),
    )
    graph.add_node("build_cart", nodes.build_cart, destinations=("await_answer", "__end__"))
    graph.add_node(
        "await_answer",
        nodes.await_answer,
        destinations=("understand", "await_answer", "place_order", "__end__"),
    )
    graph.add_node(
        "place_order",
        nodes.place_order,
        destinations=("await_payment", "record", "await_answer", "__end__"),
    )
    graph.add_node(
        "await_payment", nodes.await_payment, destinations=("check_payment", "await_payment")
    )
    graph.add_node(
        "check_payment",
        nodes.check_payment,
        destinations=("record", "await_payment", "__end__"),
    )
    graph.add_node("record", nodes.record, destinations=("__end__",))
    graph.add_edge(START, "understand")
    return graph.compile(checkpointer=checkpointer)


def psycopg_url(database_url: str) -> str:
    """`postgresql+asyncpg://...` → `postgresql://...` for psycopg."""
    url = make_url(database_url).set(drivername="postgresql")
    return url.render_as_string(hide_password=False)


class _Opened:
    def __init__(self, pool: AsyncConnectionPool, graph):
        self.pool = pool
        self.graph = graph


_opened: _Opened | None = None
_lock = asyncio.Lock()


async def get_graph():
    """The compiled graph with its checkpointer, opened on first use."""
    global _opened, _lock
    if _opened is not None:
        return _opened.graph
    try:
        async with _lock:
            return await _open()
    except RuntimeError:
        # The lock belongs to an event loop that has since closed (tests make a
        # loop per test). A fresh lock for this loop.
        _lock = asyncio.Lock()
        async with _lock:
            return await _open()


async def _open():
    global _opened
    if _opened is not None:
        return _opened.graph
    pool = AsyncConnectionPool(
        psycopg_url(get_settings().database_url),
        min_size=1,
        max_size=POOL_SIZE,
        kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row},
        open=False,
    )
    await pool.open()
    checkpointer = AsyncPostgresSaver(pool)
    await checkpointer.setup()
    _opened = _Opened(pool, build(checkpointer))
    return _opened.graph


async def close_graph() -> None:
    """Close the pool. The next event opens a fresh one: that's a "restart"
    as far as the graph is concerned, and the checkpoints carry it through."""
    global _opened
    if _opened is not None:
        opened, _opened = _opened, None
        await opened.pool.close()

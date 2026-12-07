"""Shared test setup.

Tests never touch your real database. They use `<your database>_test` on the
same server (or TEST_DATABASE_URL if set), create it if it's missing, migrate it
to head, and empty the room tables before every test. Your flat in `potluck`
is safe however often you run `make test`.

Tests that need Postgres use the `db` fixture and are skipped, not failed, when
no server is reachable — so `make test` still works on a laptop without
`make up`, while CI runs all of them.
"""

import asyncio
import os
import socket
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.engine import make_url

# Before anything imports settings: tokens are signed with this, and Swiggy is
# always the fake. A test must never be able to reach mcp.swiggy.com, whatever
# your .env says.
os.environ.setdefault("SECRET_KEY", "test-secret-not-for-production")
os.environ["DRY_RUN"] = "true"

from potluck.config import Settings, get_settings  # noqa: E402


def _test_database_url() -> str:
    explicit = os.environ.get("TEST_DATABASE_URL")
    if explicit:
        return explicit
    url = make_url(Settings().database_url)
    name = url.database or "potluck"
    if not name.endswith("_test"):
        name = f"{name}_test"
    return url.set(database=name).render_as_string(hide_password=False)


TEST_DATABASE_URL = _test_database_url()
os.environ["DATABASE_URL"] = TEST_DATABASE_URL
get_settings.cache_clear()

from potluck.db.session import dispose_engine, get_engine, get_sessionmaker  # noqa: E402

ROOM_TABLES = "messages, people, guest_links, groups"
# LangGraph's, created by AsyncPostgresSaver.setup(). Group ids restart at 1
# in every test, so yesterday's test's thread "1:<date>" must not survive.
CHECKPOINT_TABLES = ("checkpoints", "checkpoint_blobs", "checkpoint_writes")
LOCAL_HOSTS = {"127.0.0.1", "::1", "localhost", "0.0.0.0", make_url(TEST_DATABASE_URL).host}


class NetworkBlocked(RuntimeError):
    pass


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """Phase 3's "done when": the suite runs with no network. Any connection
    to anything but this machine fails the test that made it."""
    real_connect = socket.socket.connect
    real_connect_ex = socket.socket.connect_ex

    def _check(sock, address):
        if sock.family == getattr(socket, "AF_UNIX", None):
            return
        host = address[0] if isinstance(address, tuple) else address
        if host not in LOCAL_HOSTS:
            raise NetworkBlocked(f"tests may not reach the network (tried {host})")

    def connect(sock, address):
        _check(sock, address)
        return real_connect(sock, address)

    def connect_ex(sock, address):
        _check(sock, address)
        return real_connect_ex(sock, address)

    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket.socket, "connect_ex", connect_ex)


ROOT = Path(__file__).resolve().parent.parent


async def _ensure_database() -> None:
    import asyncpg

    url = make_url(TEST_DATABASE_URL)
    conn = await asyncpg.connect(
        host=url.host,
        port=url.port or 5432,
        user=url.username,
        password=url.password,
        database="postgres",
        timeout=3,
    )
    try:
        exists = await conn.fetchval("SELECT 1 FROM pg_database WHERE datname = $1", url.database)
        if not exists:
            await conn.execute(f'CREATE DATABASE "{url.database}"')
    finally:
        await conn.close()


@pytest.fixture(scope="session")
def migrated_database():
    """Create and migrate the test database once per run, or skip."""
    try:
        asyncio.run(_ensure_database())
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"needs a reachable Postgres ({type(exc).__name__})")

    from alembic.config import Config

    from alembic import command

    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "alembic"))
    command.upgrade(config, "head")
    return TEST_DATABASE_URL


@pytest.fixture
async def db(migrated_database):
    """A clean room schema and a session on the test database."""
    async with get_engine().begin() as conn:
        await conn.execute(text(f"TRUNCATE {ROOM_TABLES} RESTART IDENTITY CASCADE"))
        for table in CHECKPOINT_TABLES:
            if await conn.scalar(text(f"SELECT to_regclass('{table}')")):
                await conn.execute(text(f"TRUNCATE {table}"))
    async with get_sessionmaker()() as session:
        yield session
    # Each test gets its own event loop; an engine must not outlive its loop.
    await dispose_engine()


@pytest.fixture
async def client():
    from potluck.main import app

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http:
        yield http


@pytest.fixture
def planner():
    """The scripted planner the agent uses in this test. Configure it with
    `planner.when("biryani", search="biryani", wanted=["chicken biryani"])`."""
    from potluck.agent import day_plan
    from tests.planners import ScriptedPlanner

    scripted = ScriptedPlanner()
    day_plan.set_planner(scripted)
    return scripted


@pytest.fixture(autouse=True)
async def agent_sandbox():
    """No test ever calls a real model, every test starts with a fresh fake
    Swiggy, and the agent's background runs finish inside the test that
    started them (they're bound to its event loop)."""
    from potluck import agent
    from potluck.agent import day_plan
    from potluck.graph import close_graph
    from potluck.swiggy import fake
    from tests.planners import ScriptedPlanner

    fake.world().reset()
    day_plan.set_planner(ScriptedPlanner())
    yield
    await agent.drain()
    await close_graph()
    day_plan.set_planner(None)

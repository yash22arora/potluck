"""The web process.

    GET /healthz   is this process alive?      (never touches the database)
    GET /readyz    can it actually do its job? (database + model config)
    GET /          who am I?

Phase 2 added the Swiggy OAuth routes (/auth/swiggy/...); phase 1 the room:
its API under /api and the page that uses it under /r and /g. Phase 3 adds
/fake-swiggy/..., the fake's switches, but only in fake mode outside prod.
"""

from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from sqlalchemy import text

from potluck import __version__, agent, web
from potluck.api import errors, fake_swiggy, room, swiggy_auth
from potluck.config import get_settings
from potluck.db.session import dispose_engine, get_engine
from potluck.graph import close_graph
from potluck.llm import configured_models, missing_api_keys
from potluck.logging import configure_logging, get_logger
from potluck.swiggy.servers import all_urls

log = get_logger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    configure_logging()
    settings = get_settings()
    log.info(
        "starting",
        env=settings.env,
        dry_run=settings.dry_run,
        swiggy=settings.swiggy_mode,
        models=configured_models(),
        swiggy_urls=all_urls(),
    )
    if settings.dry_run is False:
        log.warning("dry_run_disabled", detail="this process can spend real money")
    yield
    # Let in-flight agent runs finish (each checkpoints as it goes), then close.
    await agent.drain()
    await close_graph()
    await dispose_engine()
    log.info("stopped")


app = FastAPI(title="Potluck", version=__version__, lifespan=lifespan)
errors.install(app)
app.include_router(swiggy_auth.router)
app.include_router(room.router)
web.mount(app)

# Switches for the fake Swiggy exist only where the fake is what's being used.
if get_settings().swiggy_mode == "fake" and get_settings().env != "prod":
    app.include_router(fake_swiggy.router)


@app.get("/")
async def root() -> dict:
    settings = get_settings()
    return {
        "app": settings.app_name,
        "version": __version__,
        "env": settings.env,
        "dry_run": settings.dry_run,
        "swiggy": settings.swiggy_mode,
    }


@app.get("/healthz")
async def healthz() -> dict:
    """Liveness. Deliberately dependency-free: if the process is running it
    answers, so a database blip never causes the platform to kill the app."""
    return {"status": "ok"}


@app.get("/readyz")
async def readyz() -> JSONResponse:
    """Readiness. Everything the app needs in order to be useful."""
    checks: dict[str, object] = {}
    ok = True

    try:
        async with get_engine().connect() as conn:
            await conn.execute(text("SELECT 1"))
        checks["database"] = "ok"
    except Exception as exc:  # noqa: BLE001 - report, never crash the probe
        ok = False
        checks["database"] = f"error: {type(exc).__name__}"

    missing = missing_api_keys()
    checks["models"] = configured_models()

    if not get_settings().secret_key:
        ok = False
        missing.append("SECRET_KEY")

    checks["swiggy"] = all_urls()
    if missing:
        ok = False
        checks["missing_env"] = missing

    return JSONResponse(
        status_code=200 if ok else 503,
        content={"status": "ready" if ok else "not ready", "checks": checks},
    )

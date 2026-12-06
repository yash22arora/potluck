"""The room page: plain HTML, CSS and JavaScript, no build step.

It is a static client of /api and nothing more. Routes:

    GET /r/{invite}                       the flat's room (name picker first time)
    GET /g/{code}                         tonight's guest link
    GET /r/{invite}/manifest.webmanifest  makes "Add to Home Screen" open this room
    GET /sw.js                            the service worker, served from the root
                                          so its scope covers every room
"""

from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

STATIC = Path(__file__).parent / "static"

router = APIRouter(include_in_schema=False)


def mount(app) -> None:
    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    app.include_router(router)


@router.get("/r/{invite}")
async def room_page(invite: str) -> FileResponse:
    return FileResponse(STATIC / "room.html", headers={"Cache-Control": "no-cache"})


@router.get("/g/{code}")
async def guest_page(code: str) -> FileResponse:
    return FileResponse(STATIC / "room.html", headers={"Cache-Control": "no-cache"})


@router.get("/r/{invite}/manifest.webmanifest")
async def manifest(invite: str) -> JSONResponse:
    return JSONResponse(
        {
            "name": "Potluck",
            "short_name": "Potluck",
            "start_url": f"/r/{invite}",
            "scope": "/",
            "display": "standalone",
            "background_color": "#dfe4e8",
            "theme_color": "#dfe4e8",
            "icons": [
                {"src": "/static/icon.svg", "sizes": "any", "type": "image/svg+xml"},
                {"src": "/static/icon-192.png", "sizes": "192x192", "type": "image/png"},
                {"src": "/static/icon-512.png", "sizes": "512x512", "type": "image/png"},
            ],
        },
        media_type="application/manifest+json",
    )


@router.get("/sw.js")
async def service_worker() -> FileResponse:
    return FileResponse(
        STATIC / "sw.js",
        media_type="application/javascript",
        headers={"Cache-Control": "no-cache", "Service-Worker-Allowed": "/"},
    )

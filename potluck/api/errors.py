"""One error shape for the room API: `{"error": {"code", "message"}}`.

`code` is for clients to branch on (`pin_required`, `link_expired`, ...);
`message` is written to be shown to a person as is.
"""

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from potluck.room.service import RoomError


def install(app: FastAPI) -> None:
    @app.exception_handler(RoomError)
    async def _room_error(_: Request, exc: RoomError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status, content={"error": {"code": exc.code, "message": str(exc)}}
        )

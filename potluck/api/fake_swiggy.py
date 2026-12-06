"""Switches for the fake Swiggy, over HTTP, so a running app can be broken on purpose.

Only mounted when DRY_RUN is on and ENV isn't prod (see main.py): with real
Swiggy behind the client these routes would mean nothing, and they never exist
next to real money. `make fake c="..."` is the friendly way to call them.

    GET  /fake-swiggy/state
    POST /fake-swiggy/reset
    POST /fake-swiggy/fail          {"tool": "checkout", "kind": "timeout", "times": 1}
    POST /fake-swiggy/clear-failures
    POST /fake-swiggy/out-of-stock  {"ids": ["m_raita", "sku_milk_1l"]}
    POST /fake-swiggy/upi           {"mode": "pending"}
    POST /fake-swiggy/slot-taken    {"slot_ids": [1120621930]}
    POST /fake-swiggy/refuse        {"reason": "Not permitted for this account."}  (null clears)
"""

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from potluck.swiggy import fake
from potluck.swiggy.fake.world import UPI_MODES

router = APIRouter(prefix="/fake-swiggy", tags=["fake swiggy"])


class Fail(BaseModel):
    tool: str
    kind: str
    times: int | None = Field(default=1, ge=1)


class Ids(BaseModel):
    ids: list[str]


class Upi(BaseModel):
    mode: str


class Slots(BaseModel):
    slot_ids: list[int]


class Refusal(BaseModel):
    reason: str | None = Field(default=None, min_length=1)


@router.get("/state")
async def state() -> dict:
    return fake.world().describe()


@router.post("/reset")
async def reset() -> dict:
    fake.world().reset()
    return fake.world().describe()


@router.post("/fail")
async def fail(body: Fail) -> dict:
    try:
        fake.world().fail(body.tool, body.kind, body.times)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return fake.world().describe()


@router.post("/clear-failures")
async def clear_failures() -> dict:
    fake.world().failures.clear()
    return fake.world().describe()


@router.post("/out-of-stock")
async def out_of_stock(body: Ids) -> dict:
    fake.world().out_of_stock(*body.ids)
    return fake.world().describe()


@router.post("/upi")
async def upi(body: Upi) -> dict:
    if body.mode not in UPI_MODES:
        raise HTTPException(400, f"mode must be one of {UPI_MODES}")
    fake.world().upi = body.mode
    return fake.world().describe()


@router.post("/slot-taken")
async def slot_taken(body: Slots) -> dict:
    fake.world().slot_taken(*body.slot_ids)
    return fake.world().describe()


@router.post("/refuse")
async def refuse(body: Refusal) -> dict:
    fake.world().refuse_orders(body.reason)
    return fake.world().describe()

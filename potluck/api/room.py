"""The room's HTTP API — and, for now, the agent's whole API.

Every client (the web room today; maybe a Telegram adapter or a flatmates
super-app later) uses only these routes. The page in potluck/web is a static
client of them and has no private back door.

Joining, no token needed:

    GET  /api/rooms/{invite}          group name, tonight, the name picker
    POST /api/rooms/{invite}/join     tap a name → member token
    GET  /api/guest/{code}            is this guest link still open?
    POST /api/guest/{code}/join       type a name → member token

Everything else takes `Authorization: Bearer <member token>`:

    GET  /api/me                      who am I, which room, what may I do
    GET  /api/room/messages?after=    tonight so far
    POST /api/room/messages           say something, tap a vote, or answer a card
                                      (idempotent; Potluck replies over the stream)
    POST /api/room/stream-ticket      2-minute ticket for the live stream
    GET  /api/room/stream?ticket=&after=   server-sent events
    POST /api/room/guest-links        flatmates: tonight's guest link
    POST /api/me/pin                  protect your name with a PIN
    POST /api/people/{id}/reset       flatmates: free up someone's name
"""

import asyncio
import json
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from potluck import agent
from potluck.config import get_settings
from potluck.db.models import Group, Person
from potluck.db.session import get_session, get_sessionmaker
from potluck.logging import get_logger
from potluck.room import broker, clock, service, tokens
from potluck.room.permissions import ACTIONS, Capability, can
from potluck.room.service import RoomError

log = get_logger(__name__)

router = APIRouter(prefix="/api", tags=["room"])

Db = Annotated[AsyncSession, Depends(get_session)]

HEARTBEAT_SECONDS = 15


# --- auth ------------------------------------------------------------------


async def current_member(
    db: Db, authorization: Annotated[str | None, Header()] = None
) -> tuple[Person, Group]:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise RoomError("no_token", "Join the room first.", status=401)
    return await service.authenticate(db, authorization.split(" ", 1)[1].strip())


Member = Annotated[tuple[Person, Group], Depends(current_member)]


def _base_url(request: Request) -> str:
    return (get_settings().public_base_url or str(request.base_url)).rstrip("/")


def _person_view(person: Person) -> dict:
    return {
        "id": person.id,
        "name": person.display_name,
        "role": person.role,
        "claimed": person.device_key_hash is not None,
        "has_pin": person.pin_hash is not None,
    }


def _joined_view(joined: service.Joined) -> dict:
    return {
        "token": joined.token,
        "person": _person_view(joined.person),
        "group": {"id": joined.group.id, "name": joined.group.name},
    }


# --- joining ---------------------------------------------------------------


class JoinByName(BaseModel):
    person_id: int
    device_id: str = Field(min_length=16, max_length=128)
    pin: str | None = Field(default=None, max_length=8)


class JoinAsGuest(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    device_id: str = Field(min_length=16, max_length=128)
    remember: bool = False


@router.get("/rooms/{invite}")
async def room_info(invite: str, db: Db) -> dict:
    group = await service.group_by_invite(db, invite)
    people = await service.pickable_people(db, group.id)
    return {
        "group": {"id": group.id, "name": group.name},
        "room_date": clock.room_date().isoformat(),
        "people": [_person_view(p) for p in people],
    }


@router.post("/rooms/{invite}/join")
async def join_by_name(invite: str, body: JoinByName, db: Db) -> dict:
    joined = await service.join_by_name(db, invite, body.person_id, body.device_id, body.pin)
    log.info("joined", group_id=joined.group.id, person_id=joined.person.id, via="name")
    return _joined_view(joined)


@router.get("/guest/{code}")
async def guest_info(code: str, db: Db) -> dict:
    link, group = await service.guest_link(db, code)
    return {
        "group": {"id": group.id, "name": group.name},
        "open": service.link_is_open(link),
        "expires_at": link.expires_at.isoformat(),
    }


@router.post("/guest/{code}/join")
async def join_as_guest(code: str, body: JoinAsGuest, db: Db) -> dict:
    joined = await service.join_as_guest(db, code, body.name, body.device_id, body.remember)
    log.info("joined", group_id=joined.group.id, person_id=joined.person.id, via=joined.person.role)
    return _joined_view(joined)


# --- me --------------------------------------------------------------------


@router.get("/me")
async def me(member: Member) -> dict:
    person, group = member
    return {
        "person": _person_view(person),
        "group": {"id": group.id, "name": group.name, "invite_code": _invite_for(person, group)},
        "room_date": clock.room_date().isoformat(),
        "actions": list(ACTIONS),
        "swiggy": get_settings().swiggy_mode,
        "can": {c.value: can(person.role, c) for c in Capability},
    }


def _invite_for(person: Person, group: Group) -> str | None:
    """Only flatmates see the flat's own link; guests share the guest link."""
    return group.invite_code if can(person.role, Capability.INVITE_GUESTS) else None


class PinBody(BaseModel):
    pin: str = Field(min_length=1, max_length=16)


@router.post("/me/pin")
async def set_pin(body: PinBody, member: Member, db: Db) -> dict:
    person, _ = member
    await service.set_pin(db, person, body.pin)
    return {"ok": True}


@router.post("/people/{person_id}/reset")
async def reset_person(person_id: int, member: Member, db: Db) -> dict:
    actor, _ = member
    target = await service.reset_device(db, actor, person_id)
    log.info("claim_reset", by=actor.id, person_id=target.id)
    return {"person": _person_view(target)}


@router.post("/room/guest-links")
async def new_guest_link(request: Request, member: Member, db: Db) -> dict:
    person, _ = member
    link = await service.create_guest_link(db, person)
    return {"url": f"{_base_url(request)}/g/{link.code}", "expires_at": link.expires_at.isoformat()}


# --- messages --------------------------------------------------------------


class Location(BaseModel):
    lat: float = Field(ge=-90, le=90)
    lng: float = Field(ge=-180, le=180)

    def rounded(self) -> tuple[float, float]:
        """About 100 m: enough for Swiggy to rank addresses, not a front door."""
        return (round(self.lat, 3), round(self.lng, 3))


class PostMessage(BaseModel):
    client_msg_id: str = Field(min_length=8, max_length=64)
    kind: str
    body: str | None = None
    action: str | None = None
    payload: dict | None = None
    # The sender's rough location, if their phone shared it. Never stored:
    # it's handed to the agent for this one event and goes no further than a
    # Swiggy get_addresses ranking hint.
    location: Location | None = None


@router.get("/room/messages")
async def list_messages(member: Member, db: Db, after: int = Query(0, ge=0)) -> dict:
    person, group = member
    rows = await service.messages_after(db, group.id, clock.room_date(), after)
    return {"messages": [service.serialize(m, p) for m, p in rows]}


@router.post("/room/messages")
async def post_message(body: PostMessage, member: Member, db: Db) -> JSONResponse:
    person, group = member
    message, created = await service.post_message(
        db, person, body.client_msg_id, body.kind, body.body, body.action, body.payload
    )
    payload = service.serialize(message, person)
    if not created:
        # A retry. The first attempt already published and already asked the
        # agent; doing either again is exactly the duplicate we are avoiding.
        return JSONResponse(status_code=200, content={"message": payload, "duplicate": True})

    room = (group.id, message.room_date)
    broker.publish(room, payload)

    # The agent answers in its own time, over the stream; the POST is done.
    agent.submit(
        agent.RoomEvent(
            group_id=group.id,
            room_date=message.room_date,
            person_id=person.id,
            person_name=person.display_name,
            role=person.role,
            kind=message.kind,
            body=message.body,
            action=message.action,
            message_id=message.id,
            payload=message.payload,
            location=body.location.rounded() if body.location else None,
        )
    )
    return JSONResponse(status_code=201, content={"message": payload, "duplicate": False})


# --- live stream -----------------------------------------------------------


@router.post("/room/stream-ticket")
async def stream_ticket(member: Member) -> dict:
    person, _ = member
    return {"ticket": tokens.issue_stream_ticket(person.id), "ttl": tokens.TICKET_TTL_SECONDS}


def _sse(event: str, data: dict, event_id: int | None = None) -> str:
    head = f"id: {event_id}\n" if event_id is not None else ""
    return f"{head}event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


@router.get("/room/stream")
async def stream(
    request: Request,
    ticket: str = Query(...),
    after: int = Query(0, ge=0),
) -> StreamingResponse:
    """Server-sent events for tonight's room.

    Replays everything after `after` from the database, then forwards live
    messages. A client that drops simply reconnects with the last id it saw:
    the database is the source of truth, the broker is only the fast path.
    Closes when the night rolls over, so the client reloads into the new room.
    """
    try:
        person_id = tokens.read_stream_ticket(ticket)
    except tokens.InvalidToken as exc:
        raise RoomError("bad_ticket", "Stream ticket expired; ask for a new one.", 401) from exc
    # Its own short session, not the request-scoped one: a stream lives for
    # hours and must not hold a pooled connection while it waits.
    async with get_sessionmaker()() as session:
        person = await session.get(Person, person_id)
    if person is None:
        raise RoomError("bad_ticket", "Stream ticket expired; ask for a new one.", 401)
    group_id = person.group_id
    tonight = clock.room_date()
    room = (group_id, tonight)

    async def events():
        async with broker.subscribe(room) as queue:
            last = after
            # Subscribe first, then replay, then skip anything already sent:
            # no gap between the replay and the live feed.
            async with get_sessionmaker()() as session:
                backlog = await service.messages_after(session, group_id, tonight, after)
            for message, sender in backlog:
                last = message.id
                yield _sse("message", service.serialize(message, sender), message.id)
            yield _sse("ready", {"room_date": tonight.isoformat(), "last_id": last})

            while True:
                if await request.is_disconnected():
                    return
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=HEARTBEAT_SECONDS)
                except TimeoutError:
                    if clock.room_date() != tonight:
                        yield _sse("rollover", {"room_date": clock.room_date().isoformat()})
                        return
                    if not broker.is_subscribed(room, queue):
                        return  # fell too far behind; the client catches up on reconnect
                    yield ": ping\n\n"
                    continue
                if event["id"] <= last:
                    continue
                last = event["id"]
                yield _sse("message", event, event["id"])

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )

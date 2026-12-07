"""Everything about the room that touches the database.

The HTTP layer (potluck/api/room.py) validates input and maps errors to status
codes; the rules live here, so a script or a future adapter gets the same rules
without going through HTTP.
"""

from dataclasses import dataclass
from datetime import date, datetime

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from potluck.db.models import Group, GuestLink, Message, Person
from potluck.room import clock, tokens
from potluck.room.permissions import (
    ACTIONS,
    ANSWERS,
    PAYMENT_METHODS,
    PRESENCE,
    VOTES,
    Capability,
    Role,
    can,
)

MAX_NAME = 40
MAX_BODY = 1000
MIN_PIN, MAX_PIN = 4, 8


class RoomError(Exception):
    """A rule was broken. `code` is stable and machine-readable; the message
    is what a person should read."""

    status = 400

    def __init__(self, code: str, message: str, status: int | None = None):
        super().__init__(message)
        self.code = code
        if status is not None:
            self.status = status


@dataclass(frozen=True)
class Joined:
    person: Person
    group: Group
    token: str


# --- groups and people -----------------------------------------------------


def clean_name(name: str) -> str:
    name = " ".join(name.split())
    if not 1 <= len(name) <= MAX_NAME:
        raise RoomError("bad_name", f"Names are 1 to {MAX_NAME} characters.")
    return name


async def create_group(session: AsyncSession, name: str, flatmates: list[str]) -> Group:
    group = Group(name=clean_name(name), invite_code=tokens.new_code())
    session.add(group)
    await session.flush()
    for flatmate in flatmates:
        await add_person(session, group, flatmate, Role.FLATMATE)
    await session.commit()
    return group


async def add_person(session: AsyncSession, group: Group, name: str, role: Role) -> Person:
    name = clean_name(name)
    existing = await _person_by_name(session, group.id, name)
    if existing is not None:
        raise RoomError("name_taken", f"{name} is already in {group.name}.", status=409)
    person = Person(group_id=group.id, display_name=name, role=role.value)
    session.add(person)
    await session.flush()
    return person


async def _person_by_name(session: AsyncSession, group_id: int, name: str) -> Person | None:
    return await session.scalar(
        select(Person).where(Person.group_id == group_id, Person.display_name == name)
    )


async def group_by_invite(session: AsyncSession, invite_code: str) -> Group:
    group = await session.scalar(select(Group).where(Group.invite_code == invite_code))
    if group is None:
        raise RoomError("no_such_room", "This room link doesn't exist.", status=404)
    return group


async def pickable_people(session: AsyncSession, group_id: int) -> list[Person]:
    """Who appears in the name picker: flatmates and regular guests. One-time
    guests only ever come in through tonight's guest link."""
    rows = await session.scalars(
        select(Person)
        .where(
            Person.group_id == group_id,
            Person.role.in_([Role.FLATMATE.value, Role.REGULAR_GUEST.value]),
        )
        .order_by(Person.role, Person.display_name)
    )
    return list(rows)


# --- joining ---------------------------------------------------------------


def _claim(person: Person, device_id: str, pin: str | None) -> str:
    """Bind `person` to this device, or explain why not. Returns the device hash."""
    device_hash = tokens.hash_device(device_id)
    if person.device_key_hash in (None, device_hash):
        pass
    elif person.pin_hash is None:
        raise RoomError(
            "claimed_elsewhere",
            f"{person.display_name} is already in use on another phone. If that's you, "
            "set a PIN there to move phones later, or ask a flatmate to free up your name.",
            status=409,
        )
    elif not pin:
        raise RoomError(
            "pin_required", f"Enter {person.display_name}'s PIN to use this phone.", status=409
        )
    elif not tokens.check_pin(pin, person.pin_hash):
        raise RoomError("wrong_pin", "That PIN doesn't match.", status=403)

    if person.device_key_hash != device_hash:
        person.device_key_hash = device_hash
        person.claimed_at = clock.now()
    return device_hash


async def join_by_name(
    session: AsyncSession, invite_code: str, person_id: int, device_id: str, pin: str | None = None
) -> Joined:
    group = await group_by_invite(session, invite_code)
    person = await session.get(Person, person_id)
    if person is None or person.group_id != group.id or person.role == Role.ONE_TIME_GUEST:
        raise RoomError("no_such_person", "That name isn't in this room.", status=404)
    device_hash = _claim(person, device_id, pin)
    await session.commit()
    return Joined(person, group, tokens.issue_member_token(person.id, group.id, device_hash))


async def create_guest_link(session: AsyncSession, creator: Person) -> GuestLink:
    if not can(creator.role, Capability.INVITE_GUESTS):
        raise RoomError("forbidden", "Only flatmates can invite guests.", status=403)
    link = GuestLink(
        group_id=creator.group_id,
        code=tokens.new_code(),
        created_by=creator.id,
        expires_at=clock.night_end(clock.room_date()),
    )
    session.add(link)
    await session.commit()
    return link


async def guest_link(session: AsyncSession, code: str) -> tuple[GuestLink, Group]:
    link = await session.scalar(select(GuestLink).where(GuestLink.code == code))
    if link is None:
        raise RoomError("no_such_link", "This guest link doesn't exist.", status=404)
    group = await session.get(Group, link.group_id)
    return link, group


def link_is_open(link: GuestLink, at: datetime | None = None) -> bool:
    return not link.revoked and (at or clock.now()) < link.expires_at


async def join_as_guest(
    session: AsyncSession, code: str, name: str, device_id: str, remember: bool
) -> Joined:
    link, group = await guest_link(session, code)
    if not link_is_open(link):
        raise RoomError(
            "link_expired",
            "This guest link has expired. Ask whoever invited you for tonight's.",
            status=410,
        )
    name = clean_name(name)
    existing = await _person_by_name(session, group.id, name)

    if existing is not None:
        # A returning regular guest on the same phone, or on a new phone after a
        # flatmate reset their claim, gets their old profile back.
        if existing.role != Role.REGULAR_GUEST:
            raise RoomError(
                "name_taken", f"Someone here is already called {name}. Try another name.", 409
            )
        device_hash = _claim(existing, device_id, None)
        person = existing
    else:
        role = Role.REGULAR_GUEST if remember else Role.ONE_TIME_GUEST
        person = Person(
            group_id=group.id,
            display_name=name,
            role=role.value,
            guest_link_id=link.id,
            expires_at=None if remember else link.expires_at,
        )
        session.add(person)
        await session.flush()
        device_hash = _claim(person, device_id, None)

    await session.commit()
    return Joined(person, group, tokens.issue_member_token(person.id, group.id, device_hash))


async def authenticate(session: AsyncSession, token: str) -> tuple[Person, Group]:
    """Who is making this request. Checks the database every time, so a reset
    claim or an expired one-time guest is locked out at once."""
    try:
        claims = tokens.read_member_token(token)
    except tokens.InvalidToken as exc:
        raise RoomError("bad_token", "Please join the room again.", status=401) from exc

    person = await session.get(Person, claims.person_id)
    if (
        person is None
        or person.group_id != claims.group_id
        or person.device_key_hash != claims.device_key_hash
    ):
        raise RoomError("bad_token", "Please join the room again.", status=401)
    if person.expires_at is not None and clock.now() >= person.expires_at:
        raise RoomError("guest_expired", "Your guest pass for that night has ended.", status=401)
    group = await session.get(Group, person.group_id)
    return person, group


async def set_pin(session: AsyncSession, person: Person, pin: str) -> None:
    if not (pin.isdigit() and MIN_PIN <= len(pin) <= MAX_PIN):
        raise RoomError("bad_pin", f"A PIN is {MIN_PIN} to {MAX_PIN} digits.")
    person.pin_hash = tokens.hash_pin(pin)
    await session.commit()


async def reset_device(session: AsyncSession, actor: Person, target_id: int) -> Person:
    if not can(actor.role, Capability.RESET_DEVICE):
        raise RoomError("forbidden", "Only flatmates can reset a name.", status=403)
    target = await session.get(Person, target_id)
    if target is None or target.group_id != actor.group_id:
        raise RoomError("no_such_person", "That name isn't in this room.", status=404)
    target.device_key_hash = None
    target.claimed_at = None
    await session.commit()
    return target


# --- messages --------------------------------------------------------------


async def post_message(
    session: AsyncSession,
    person: Person,
    client_msg_id: str,
    kind: str,
    body: str | None = None,
    action: str | None = None,
    payload: dict | None = None,
) -> tuple[Message, bool]:
    """Store what someone said or tapped. Returns (message, created).

    Idempotent on (person, client_msg_id): the browser makes the id, so a POST
    retried after a dropped connection finds the row it already wrote.
    """
    if not can(person.role, Capability.POST):
        raise RoomError("forbidden", "You can't post in this room.", status=403)
    if not 8 <= len(client_msg_id) <= 64:
        raise RoomError("bad_client_id", "client_msg_id must be 8 to 64 characters.")

    # A retry of something already stored gets the original back, before any
    # rule runs: a vote accepted a minute ago stays accepted even if the
    # person has since tapped Skip.
    existing = await _by_client_id(session, person.id, client_msg_id)
    if existing is not None:
        return existing, False

    if kind == "text":
        body = (body or "").strip()
        if not 1 <= len(body) <= MAX_BODY:
            raise RoomError("bad_body", f"Messages are 1 to {MAX_BODY} characters.")
        action = None
    elif kind == "action":
        if action not in ACTIONS:
            raise RoomError("bad_action", f"Actions are: {', '.join(ACTIONS)}.")
        if action in VOTES and await presence_tonight(session, person.id) == "skip":
            raise RoomError("skipping", "You're skipping tonight. Tap I'm in to vote.", status=409)
        body = None
        payload = None
    elif kind == "answer":
        payload = _check_answer(person, action, payload)
        body = _answer_line(action, payload)
    else:
        raise RoomError("bad_kind", "kind is 'text', 'action' or 'answer'.")
    if kind == "text":
        payload = None

    stmt = (
        insert(Message)
        .values(
            group_id=person.group_id,
            room_date=clock.room_date(),
            person_id=person.id,
            kind=kind,
            body=body,
            action=action,
            payload=payload,
            client_msg_id=client_msg_id,
        )
        .on_conflict_do_nothing(constraint="uq_message_person_client_id")
        .returning(Message.id)
    )
    new_id = await session.scalar(stmt)
    await session.commit()

    if new_id is not None:
        return await session.get(Message, new_id), True
    # Lost a race with a concurrent retry of the same message.
    return await _by_client_id(session, person.id, client_msg_id), False


def _check_answer(person: Person, action: str | None, payload: dict | None) -> dict:
    """An answer to one of Potluck's cards. Who may answer is checked here; whether
    the card is still open is the agent's call, since only it knows."""
    if action not in ANSWERS:
        raise RoomError("bad_action", f"Answers are: {', '.join(ANSWERS)}.")
    if not can(person.role, ANSWERS[action]):
        what = "pick the address" if action == "address" else "confirm orders"
        raise RoomError("forbidden", f"Only flatmates can {what}.", status=403)
    payload = payload or {}
    card, version = payload.get("card"), payload.get("version")
    if not isinstance(card, str) or not 1 <= len(card) <= 64:
        raise RoomError("bad_answer", "Which card is this an answer to?")
    if not isinstance(version, int) or isinstance(version, bool) or version < 1:
        raise RoomError("bad_answer", "Which version of the card is this?")
    clean: dict = {"card": card, "version": version}
    if action == "confirm":
        if payload.get("payment") not in PAYMENT_METHODS:
            raise RoomError("bad_answer", "Pick how to pay: UPI or cash.")
        clean["payment"] = payload["payment"]
    if action == "address":
        address_id, tag = payload.get("address_id"), payload.get("tag")
        if not isinstance(address_id, str) or not 1 <= len(address_id) <= 64:
            raise RoomError("bad_answer", "Which address?")
        clean["address_id"] = address_id
        clean["tag"] = str(tag or "")[:40]
    return clean


def _answer_line(action: str, payload: dict) -> str:
    """What everyone sees in the room, so nobody has to decode a payload."""
    if action == "confirm":
        return f"Confirmed, paying by {'UPI' if payload['payment'] == 'UPI' else 'cash'}"
    if action == "address":
        return f"Deliver to {payload['tag'] or 'that address'}"
    return {
        "not_this": "Not this one",
        "paid": "I've paid",
        "locate": "Show the addresses nearest me",
    }[action]


async def _by_client_id(
    session: AsyncSession, person_id: int, client_msg_id: str
) -> Message | None:
    return await session.scalar(
        select(Message).where(
            Message.person_id == person_id, Message.client_msg_id == client_msg_id
        )
    )


async def presence_tonight(session: AsyncSession, person_id: int) -> str | None:
    """This person's latest "in" or "skip" tonight, or None if they haven't said.

    Someone who is skipping has no say in how the others eat, so their votes are
    refused; tapping "in" again lets them vote afresh. A vote cast before
    skipping no longer counts (the tally drops it).
    """
    return await session.scalar(
        select(Message.action)
        .where(
            Message.person_id == person_id,
            Message.room_date == clock.room_date(),
            Message.kind == "action",
            Message.action.in_(PRESENCE),
        )
        .order_by(Message.id.desc())
        .limit(1)
    )


async def post_potluck(
    session: AsyncSession,
    group_id: int,
    room_date: date,
    body: str,
    payload: dict | None = None,
) -> Message:
    message = Message(
        group_id=group_id, room_date=room_date, kind="potluck", body=body, payload=payload
    )
    session.add(message)
    await session.commit()
    return message


async def tonight(
    session: AsyncSession, group_id: int, room_date: date, limit: int = 40
) -> list[tuple[Message, Person | None]]:
    """The last `limit` messages tonight, oldest first: what the planner reads."""
    rows = await session.execute(
        select(Message, Person)
        .outerjoin(Person, Person.id == Message.person_id)
        .where(Message.group_id == group_id, Message.room_date == room_date)
        .order_by(Message.id.desc())
        .limit(limit)
    )
    return list(reversed([(m, p) for m, p in rows.all()]))


async def messages_after(
    session: AsyncSession, group_id: int, room_date: date, after_id: int = 0, limit: int = 500
) -> list[tuple[Message, Person | None]]:
    rows = await session.execute(
        select(Message, Person)
        .outerjoin(Person, Person.id == Message.person_id)
        .where(Message.group_id == group_id, Message.room_date == room_date, Message.id > after_id)
        .order_by(Message.id)
        .limit(limit)
    )
    return [(message, person) for message, person in rows.all()]


def serialize(message: Message, person: Person | None) -> dict:
    return {
        "id": message.id,
        "kind": message.kind,
        "body": message.body,
        "action": message.action,
        "payload": message.payload,
        "client_msg_id": message.client_msg_id,
        "created_at": message.created_at.isoformat() if message.created_at else None,
        "person": None
        if person is None
        else {"id": person.id, "name": person.display_name, "role": person.role},
    }

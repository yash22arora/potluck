"""What the day-plan graph remembers, and what it needs to run.

`Plan` is checkpointed to Postgres after every step, so it holds plain JSON
(dicts, lists, strings, numbers) and nothing else: no ORM objects, no clients.

`Deps` is LangGraph's runtime context: handed to every run, never
checkpointed. It's where the database, the planner and the room live, which is
also what lets a test swap the model for a script.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, TypedDict

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from potluck.graph.planner import Planner


class Plan(TypedDict, total=False):
    group_id: int
    room_date: str  # ISO date; the thread is one group's one evening
    event: dict  # the room event this run is about (see agent.RoomEvent.as_dict)

    # idle | choosing_address | proposed | awaiting_payment | placed | failed | unknown
    status: str
    seq: int  # counter for card ids, so every card tonight has its own
    request: dict  # the planner's Understanding, as a dict
    reask_address: bool  # someone asked to deliver elsewhere
    suggest_address: str | None  # the saved tag they named, highlighted on the card
    address_tags: list[str]  # saved address tags, once fetched (the planner sees these)

    address: dict  # {"id", "tag"} for this run; the cache lives on the group
    asking: dict  # the open address card
    proposal: dict  # the open proposal card
    paying: dict  # the open UPI payment card
    payment: str  # "UPI" | "Cash", as the confirming flatmate chose
    confirmed_by: str
    order: dict  # what Swiggy said when the order went in
    orders: list[dict]  # tonight's placed orders, one line each, for the planner


class Room(Protocol):
    async def say(self, text: str, payload: dict | None = None) -> None: ...


@dataclass(frozen=True)
class Deps:
    sessionmaker: async_sessionmaker[AsyncSession]
    planner: Planner
    room: Room
    # Where the person behind this event is, roughly (about 100 m), if their
    # phone shared it. Only ever passed to Swiggy's get_addresses as a ranking
    # hint. It lives here, in the runtime context, precisely so it's never
    # checkpointed: not in the plan, not in the room's messages.
    location: tuple[float, float] | None = None

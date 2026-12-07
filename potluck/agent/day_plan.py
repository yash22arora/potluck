"""Driving the day-plan graph from room events.

For each event: find tonight's thread, and either start a run or resume the
pause the graph is waiting in. One room at a time — a lock per thread — so two
flatmates tapping Confirm together get one order and one "that card isn't open
any more", not two orders.

The interesting case is a run that died partway (the process restarted while
the graph was *working*, not while it was paused). LangGraph would happily
re-run the node it was in. For most nodes that's right. For `place_order` and
`check_payment` it is not: the Swiggy call may already have gone through, and
running it again is the duplicate order Swiggy can't cancel. Those are never
re-run; the room is told to check the Swiggy app, and the evening's plan starts
over. Phase 7 replaces "check the app" with a look at Swiggy's order history.
"""

from __future__ import annotations

import asyncio
from collections import defaultdict
from datetime import date

from langgraph.types import Command

from potluck import graph
from potluck.agent import RoomEvent
from potluck.db.session import get_sessionmaker
from potluck.graph.planner import LLMPlanner, Planner
from potluck.graph.state import Deps
from potluck.llm import missing_key_for
from potluck.logging import get_logger
from potluck.room import broker, service

log = get_logger(__name__)

NEVER_RERUN = ("place_order", "check_payment")

_locks: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
_planner: Planner | None = None


def set_planner(planner: Planner | None) -> None:
    """Tests and evals swap the model for a script; None goes back to the model."""
    global _planner
    _planner = planner


class PlannerNotConfigured(RuntimeError):
    pass


def get_planner() -> Planner:
    global _planner
    if _planner is None:
        missing = missing_key_for("planner")
        if missing:
            raise PlannerNotConfigured(
                f"I can't plan yet: the server needs {missing} in its .env (for PLANNER_MODEL)."
            )
        _planner = LLMPlanner()
    return _planner


class RoomPoster:
    """How the graph talks: a Potluck message, stored and streamed."""

    def __init__(self, group_id: int, room_date: date):
        self.group_id = group_id
        self.room_date = room_date

    async def say(self, text: str, payload: dict | None = None) -> None:
        async with get_sessionmaker()() as session:
            message = await service.post_potluck(
                session, self.group_id, self.room_date, text, payload
            )
            broker.publish((self.group_id, self.room_date), service.serialize(message, None))


async def handle(event: RoomEvent) -> None:
    thread = graph.thread_id(event.group_id, event.room_date)
    config = {"configurable": {"thread_id": thread}}
    room = RoomPoster(event.group_id, event.room_date)
    deps = Deps(
        sessionmaker=get_sessionmaker(),
        planner=get_planner(),
        room=room,
        location=event.location,
    )

    lock = _locks[thread]
    try:
        async with lock:
            await _handle(event, config, deps)
    except RuntimeError as exc:
        if "different event loop" not in str(exc) and "bound to a different" not in str(exc):
            raise
        # A lock left over from a closed event loop (tests): replace it.
        _locks[thread] = asyncio.Lock()
        async with _locks[thread]:
            await _handle(event, config, deps)


async def _handle(event: RoomEvent, config: dict, deps: Deps) -> None:
    compiled = await graph.get_graph()
    snapshot = await compiled.aget_state(config)
    paused = any(task.interrupts for task in snapshot.tasks)

    if paused:
        run_input = Command(resume=event.as_dict())
    elif snapshot.next:
        await _recover(compiled, snapshot, config, deps)
        run_input = _fresh(event)
    else:
        run_input = _fresh(event)

    await compiled.ainvoke(run_input, config, context=deps, durability="sync")


def _fresh(event: RoomEvent) -> dict:
    return {
        "event": event.as_dict(),
        "group_id": event.group_id,
        "room_date": event.room_date.isoformat(),
    }


async def _recover(compiled, snapshot, config: dict, deps: Deps) -> None:
    """A run that stopped mid-step: finish it, unless finishing means paying."""
    stuck = set(snapshot.next)
    log.warning("graph_run_interrupted_midway", nodes=sorted(stuck))
    if stuck & set(NEVER_RERUN):
        await deps.room.say(
            "I was restarted in the middle of ordering, so I can't tell whether it went "
            "through. Check the Swiggy app before ordering again; I won't retry it.",
            {"closes": _open_cards(snapshot.values)},
        )
        await compiled.aupdate_state(
            config,
            {"status": "unknown", "proposal": None, "paying": None, "asking": None},
            as_node="record",
        )
        return
    await compiled.ainvoke(None, config, context=deps, durability="sync")


def _open_cards(values: dict) -> list[str]:
    return [c["id"] for c in (values.get(k) for k in ("proposal", "paying", "asking")) if c]

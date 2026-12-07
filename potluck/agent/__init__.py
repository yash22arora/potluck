"""The agent, seen from the room.

The room hands the agent one `RoomEvent` per message: `submit()` and move on.
The agent answers by posting into the room itself (through `RoomPoster`), on
its own time, so a POST returns at once and replies arrive over the live
stream. The web room, a future Telegram adapter or a flatmates super-app all
reach the agent the same way, and it never knows which one it's talking to.

Phase 4: text and answers to cards go to the day-plan graph. Votes don't wake
it; the graph reads them from the room when it needs a headcount. Phase 5 puts
the intent classifier in front, so not every message costs a planner call.
"""

from __future__ import annotations

import asyncio
from dataclasses import asdict, dataclass
from datetime import date

from potluck.logging import get_logger

log = get_logger(__name__)


@dataclass(frozen=True)
class RoomEvent:
    group_id: int
    room_date: date
    person_id: int
    person_name: str
    role: str
    kind: str  # "text" | "action" | "answer"
    body: str | None
    action: str | None
    message_id: int | None = None
    payload: dict | None = None
    # (lat, lng) rounded to ~100 m, if the sender's phone shared it. Kept out
    # of as_dict(), so it's never checkpointed with the plan.
    location: tuple[float, float] | None = None

    def as_dict(self) -> dict:
        """What the graph sees and checkpoints: plain JSON, minus the location."""
        data = asdict(self)
        data.pop("location")
        data["room_date"] = self.room_date.isoformat()
        return data


WAKES_THE_GRAPH = ("text", "answer")

_tasks: set[asyncio.Task] = set()


def submit(event: RoomEvent) -> asyncio.Task | None:
    """Hand an event to the agent and return straight away."""
    if event.kind not in WAKES_THE_GRAPH:
        return None
    task = asyncio.create_task(_run_safely(event))
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
    return task


async def drain() -> None:
    """Wait for everything submitted so far (tests, and a clean shutdown)."""
    while _tasks:
        await asyncio.gather(*list(_tasks), return_exceptions=True)


async def respond(event: RoomEvent) -> None:
    """Run the event through the graph now, in the caller's task."""
    if event.kind in WAKES_THE_GRAPH:
        from potluck.agent.day_plan import handle

        await handle(event)


async def _run_safely(event: RoomEvent) -> None:
    from potluck.agent.day_plan import PlannerNotConfigured, RoomPoster

    try:
        await respond(event)
    except Exception as exc:  # noqa: BLE001 — a background task must say *something*
        if isinstance(exc, PlannerNotConfigured):
            reply = str(exc)
            log.warning("planner_not_configured")
        else:
            reply = "Something went wrong on my side. Try that again?"
            log.exception("agent_failed", group=event.group_id, kind=event.kind)
        try:
            await RoomPoster(event.group_id, event.room_date).say(reply)
        except Exception:  # noqa: BLE001
            log.exception("agent_apology_failed")


__all__ = ["RoomEvent", "drain", "respond", "submit"]

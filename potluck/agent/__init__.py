"""The agent, seen from the room.

The room hands the agent one `RoomEvent` per message and posts back whatever
replies it returns. That function signature is the whole contract: the web
room, a future Telegram adapter or a flatmates super-app all reach the agent
through the same HTTP API, and the agent never knows which one it is talking to.

Phase 1 ships an echo. Phase 4 replaces it with the day-plan graph; phase 5 puts
the intent classifier in front.
"""

from dataclasses import dataclass
from datetime import date


@dataclass(frozen=True)
class RoomEvent:
    group_id: int
    room_date: date
    person_id: int
    person_name: str
    role: str
    kind: str  # "text" | "action"
    body: str | None
    action: str | None


async def respond(event: RoomEvent) -> list[str]:
    from potluck.agent.echo import respond as echo

    return await echo(event)


__all__ = ["RoomEvent", "respond"]

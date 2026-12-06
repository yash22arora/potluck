"""Phase 1's agent: proof that a message goes in and a reply comes out.

Votes get no reply — the room shows tonight's tally itself. Text gets an echo,
so you can see the round trip end to end before there is anything to plan with.
"""

from potluck.agent import RoomEvent

_MAX_QUOTE = 120


async def respond(event: RoomEvent) -> list[str]:
    if event.kind != "text" or not event.body:
        return []
    quote = event.body if len(event.body) <= _MAX_QUOTE else event.body[: _MAX_QUOTE - 1] + "…"
    return [f"Heard you, {event.person_name}: “{quote}”. I can't plan dinner yet — that's phase 4."]

"""Fan-out of new messages to every open stream in a room.

In-process on purpose: one web process per household is the deployment model
(see "one container per household" in CLAUDE.md), so a dict of queues is
enough. If the web tier ever runs more than one process, swap this for Postgres
LISTEN/NOTIFY behind the same two functions.

Nothing is lost if a subscriber is slow or disconnected: the stream endpoint
replays from the database by message id on every (re)connect, and the broker
only carries what arrives while a stream is open.
"""

import asyncio
from collections import defaultdict
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import date

RoomKey = tuple[int, date]

# A stream that falls this far behind is dropped; its client reconnects and
# catches up from the database.
_QUEUE_LIMIT = 200

_rooms: dict[RoomKey, set[asyncio.Queue]] = defaultdict(set)


@asynccontextmanager
async def subscribe(room: RoomKey) -> AsyncIterator[asyncio.Queue]:
    queue: asyncio.Queue = asyncio.Queue(maxsize=_QUEUE_LIMIT)
    _rooms[room].add(queue)
    try:
        yield queue
    finally:
        subscribers = _rooms.get(room)
        if subscribers is not None:
            subscribers.discard(queue)
            if not subscribers:
                del _rooms[room]


def publish(room: RoomKey, event: dict) -> None:
    for queue in list(_rooms.get(room, ())):
        try:
            queue.put_nowait(event)
        except asyncio.QueueFull:
            # Unsubscribe it. Its stream notices on the next heartbeat, closes,
            # and the client reconnects and catches up from the database.
            _rooms[room].discard(queue)


def is_subscribed(room: RoomKey, queue: asyncio.Queue) -> bool:
    return queue in _rooms.get(room, ())


def subscriber_count(room: RoomKey) -> int:
    return len(_rooms.get(room, ()))

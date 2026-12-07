"""Two phones in one room: a real server, two live streams, one message.

httpx's in-process transport buffers whole responses, so a never-ending
event stream needs a real server. This starts uvicorn on a free port inside
the test's own event loop.
"""

import asyncio
import json
import socket

import httpx
import pytest
import uvicorn

from potluck.room import service


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture
async def server(db):
    from potluck.main import app

    port = _free_port()
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", lifespan="off")
    srv = uvicorn.Server(config)
    task = asyncio.create_task(srv.serve())
    while not srv.started:
        await asyncio.sleep(0.02)
    yield f"http://127.0.0.1:{port}"
    srv.should_exit = True
    await task


async def _join(http, invite, name, device):
    info = (await http.get(f"/api/rooms/{invite}")).json()
    person = next(p for p in info["people"] if p["name"] == name)
    joined = await http.post(
        f"/api/rooms/{invite}/join", json={"person_id": person["id"], "device_id": device}
    )
    return joined.json()["token"]


async def _read_events(http, token, after, sink: list, ready: asyncio.Event):
    ticket = (
        await http.post("/api/room/stream-ticket", headers={"Authorization": f"Bearer {token}"})
    ).json()["ticket"]
    async with http.stream(
        "GET", "/api/room/stream", params={"ticket": ticket, "after": after}
    ) as r:
        event = None
        async for line in r.aiter_lines():
            if line.startswith("event: "):
                event = line[7:]
            elif line.startswith("data: "):
                data = json.loads(line[6:])
                if event == "ready":
                    ready.set()
                elif event == "message":
                    sink.append(data)


async def test_two_phones_see_each_other_live(server, db, planner):
    """And Potluck's answer, which arrives on its own after the POST returns."""
    planner.when("order in", search="biryani", wanted=["chicken biryani"])
    flat = await service.create_group(db, "Flat 4B", ["Yash", "Rohan"])
    async with httpx.AsyncClient(base_url=server, timeout=10) as http:
        yash = await _join(http, flat.invite_code, "Yash", "phone-yash-0123456789")
        rohan = await _join(http, flat.invite_code, "Rohan", "phone-rohan-0123456789")

        seen_by_yash, seen_by_rohan = [], []
        ready_y, ready_r = asyncio.Event(), asyncio.Event()
        readers = [
            asyncio.create_task(_read_events(http, yash, 0, seen_by_yash, ready_y)),
            asyncio.create_task(_read_events(http, rohan, 0, seen_by_rohan, ready_r)),
        ]
        await asyncio.wait_for(asyncio.gather(ready_y.wait(), ready_r.wait()), 5)

        body = {"client_msg_id": "live-0001-abcd", "kind": "text", "body": "order in?"}
        headers = {"Authorization": f"Bearer {rohan}"}
        await http.post("/api/room/messages", json=body, headers=headers)
        await http.post("/api/room/messages", json=body, headers=headers)  # a retry

        async def both_have_it():
            while not (len(seen_by_yash) >= 2 and len(seen_by_rohan) >= 2):
                await asyncio.sleep(0.02)

        await asyncio.wait_for(both_have_it(), 5)
        await asyncio.sleep(0.2)  # give a duplicate the chance to show up
        for reader in readers:
            reader.cancel()

    for seen in (seen_by_yash, seen_by_rohan):
        assert [m["kind"] for m in seen] == ["text", "potluck"], "once each, no duplicate"
        assert seen[0]["person"]["name"] == "Rohan"
        assert seen[1]["payload"]["card"]["type"] == "address", "it asks where food goes"


async def test_a_reconnect_catches_up_from_the_database(server, db):
    flat = await service.create_group(db, "Flat 4B", ["Yash", "Rohan"])
    async with httpx.AsyncClient(base_url=server, timeout=10) as http:
        yash = await _join(http, flat.invite_code, "Yash", "phone-yash-0123456789")
        headers = {"Authorization": f"Bearer {yash}"}
        for n, action in enumerate(["in", "order", "skip"]):
            await http.post(
                "/api/room/messages",
                json={"client_msg_id": f"catchup-{n:04d}", "kind": "action", "action": action},
                headers=headers,
            )
        history = (await http.get("/api/room/messages", headers=headers)).json()
        first_id = history["messages"][0]["id"]

        seen, ready = [], asyncio.Event()
        reader = asyncio.create_task(_read_events(http, yash, first_id, seen, ready))
        await asyncio.wait_for(ready.wait(), 5)
        reader.cancel()

    assert [m["action"] for m in seen] == ["order", "skip"], "only what came after the last id"

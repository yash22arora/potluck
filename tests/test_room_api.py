"""The room through its HTTP API, against a real Postgres.

Phase 1's "done when", minus the two-phones part (that is
tests/test_room_stream.py): a retry never duplicates a message, names are
locked to a device, and yesterday's guest link no longer works.
"""

from datetime import timedelta

import pytest
from sqlalchemy import func, select

from potluck.db.models import Message
from potluck.room import clock, service

DEVICE_A = "device-a-0123456789abcdef"
DEVICE_B = "device-b-0123456789abcdef"


@pytest.fixture
async def flat(db):
    return await service.create_group(db, "Flat 4B", ["Yash", "Rohan"])


async def _join(client, flat, name, device=DEVICE_A, pin=None):
    info = (await client.get(f"/api/rooms/{flat.invite_code}")).json()
    person = next(p for p in info["people"] if p["name"] == name)
    body = {"person_id": person["id"], "device_id": device}
    if pin:
        body["pin"] = pin
    return await client.post(f"/api/rooms/{flat.invite_code}/join", json=body)


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


async def test_room_info_lists_the_flatmates(client, flat):
    response = await client.get(f"/api/rooms/{flat.invite_code}")
    assert response.status_code == 200
    names = [p["name"] for p in response.json()["people"]]
    assert names == ["Rohan", "Yash"]
    assert all(not p["claimed"] for p in response.json()["people"])


async def test_unknown_room_is_a_clean_404(client, db):
    response = await client.get("/api/rooms/nope")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "no_such_room"


async def test_a_name_is_locked_to_the_first_device(client, flat):
    first = await _join(client, flat, "Yash", DEVICE_A)
    assert first.status_code == 200
    again = await _join(client, flat, "Yash", DEVICE_A)
    assert again.status_code == 200, "the same phone can always rejoin"

    other = await _join(client, flat, "Yash", DEVICE_B)
    assert other.status_code == 409
    assert other.json()["error"]["code"] == "claimed_elsewhere"


async def test_a_pin_lets_you_move_phones(client, flat):
    token = (await _join(client, flat, "Yash", DEVICE_A)).json()["token"]
    assert (
        await client.post("/api/me/pin", json={"pin": "12"}, headers=_auth(token))
    ).status_code == 400
    assert (
        await client.post("/api/me/pin", json={"pin": "4821"}, headers=_auth(token))
    ).status_code == 200

    no_pin = await _join(client, flat, "Yash", DEVICE_B)
    assert no_pin.json()["error"]["code"] == "pin_required"
    wrong = await _join(client, flat, "Yash", DEVICE_B, pin="0000")
    assert wrong.status_code == 403
    moved = await _join(client, flat, "Yash", DEVICE_B, pin="4821")
    assert moved.status_code == 200

    # The old phone's token stops working the moment the name moves.
    assert (await client.get("/api/me", headers=_auth(token))).status_code == 401


async def test_a_flatmate_can_free_up_a_name(client, flat):
    yash = (await _join(client, flat, "Yash", DEVICE_A)).json()
    rohan = (await _join(client, flat, "Rohan", DEVICE_B)).json()
    reset = await client.post(
        f"/api/people/{rohan['person']['id']}/reset", headers=_auth(yash["token"])
    )
    assert reset.status_code == 200
    assert (await _join(client, flat, "Rohan", "device-c-0123456789abcdef")).status_code == 200


async def test_a_retried_post_is_stored_once(client, flat, db):
    token = (await _join(client, flat, "Yash")).json()["token"]
    body = {"client_msg_id": "msg-0001-retry", "kind": "text", "body": "biryani tonight?"}

    first = await client.post("/api/room/messages", json=body, headers=_auth(token))
    second = await client.post("/api/room/messages", json=body, headers=_auth(token))

    assert first.status_code == 201 and second.status_code == 200
    assert second.json()["duplicate"] is True
    assert first.json()["message"]["id"] == second.json()["message"]["id"]

    rows = (await client.get("/api/room/messages", headers=_auth(token))).json()["messages"]
    assert [m["kind"] for m in rows] == ["text", "potluck"], "one message, one echo, no repeats"
    assert "biryani tonight?" in rows[1]["body"]


async def test_votes_are_checked(client, flat):
    token = (await _join(client, flat, "Yash")).json()["token"]
    ok = await client.post(
        "/api/room/messages",
        json={"client_msg_id": "vote-0001-aaaa", "kind": "action", "action": "order"},
        headers=_auth(token),
    )
    assert ok.status_code == 201
    bad = await client.post(
        "/api/room/messages",
        json={"client_msg_id": "vote-0002-aaaa", "kind": "action", "action": "confirm"},
        headers=_auth(token),
    )
    assert bad.status_code == 400 and bad.json()["error"]["code"] == "bad_action"


async def test_no_token_no_room(client, flat):
    assert (await client.get("/api/room/messages")).status_code == 401
    garbage = await client.get("/api/room/messages", headers=_auth("garbage"))
    assert garbage.status_code == 401


async def test_guests_join_tonight_and_cannot_invite(client, flat):
    host = (await _join(client, flat, "Yash")).json()["token"]
    link = await client.post("/api/room/guest-links", headers=_auth(host))
    assert link.status_code == 200
    code = link.json()["url"].rsplit("/", 1)[1]

    info = (await client.get(f"/api/guest/{code}")).json()
    assert info["open"] is True and info["group"]["name"] == "Flat 4B"

    guest = await client.post(
        f"/api/guest/{code}/join", json={"name": "Kabir", "device_id": DEVICE_B}
    )
    assert guest.status_code == 200
    assert guest.json()["person"]["role"] == "one_time_guest"
    guest_token = guest.json()["token"]

    me = (await client.get("/api/me", headers=_auth(guest_token))).json()
    assert me["can"]["post"] is True
    assert me["can"]["confirm_order"] is False
    assert me["group"]["invite_code"] is None, "guests never see the flat's own link"

    forbidden = await client.post("/api/room/guest-links", headers=_auth(guest_token))
    assert forbidden.status_code == 403

    taken = await client.post(
        f"/api/guest/{code}/join", json={"name": "Yash", "device_id": "device-z-0123456789abcd"}
    )
    assert taken.status_code == 409


async def test_yesterdays_guest_link_no_longer_works(client, flat, monkeypatch):
    host = (await _join(client, flat, "Yash")).json()["token"]
    code = (await client.post("/api/room/guest-links", headers=_auth(host))).json()["url"]
    code = code.rsplit("/", 1)[1]
    one_timer = (
        await client.post(f"/api/guest/{code}/join", json={"name": "Kabir", "device_id": DEVICE_B})
    ).json()["token"]
    regular = (
        await client.post(
            f"/api/guest/{code}/join",
            json={"name": "Meera", "device_id": "device-m-0123456789abcdef", "remember": True},
        )
    ).json()["token"]

    tomorrow = clock.now() + timedelta(days=1, hours=1)
    monkeypatch.setattr(clock, "now", lambda: tomorrow)

    late = await client.post(
        f"/api/guest/{code}/join", json={"name": "Dev", "device_id": "device-d-0123456789abcdef"}
    )
    assert late.status_code == 410 and late.json()["error"]["code"] == "link_expired"
    assert (await client.get(f"/api/guest/{code}")).json()["open"] is False

    assert (await client.get("/api/me", headers=_auth(one_timer))).status_code == 401
    assert (await client.get("/api/me", headers=_auth(regular))).status_code == 200, (
        "a regular guest who asked to be remembered keeps their place"
    )


async def test_regular_guests_show_in_the_name_picker(client, flat):
    host = (await _join(client, flat, "Yash")).json()["token"]
    code = (await client.post("/api/room/guest-links", headers=_auth(host))).json()["url"]
    code = code.rsplit("/", 1)[1]
    await client.post(f"/api/guest/{code}/join", json={"name": "Kabir", "device_id": DEVICE_B})
    await client.post(
        f"/api/guest/{code}/join",
        json={"name": "Meera", "device_id": "device-m-0123456789abcdef", "remember": True},
    )
    names = [
        p["name"] for p in (await client.get(f"/api/rooms/{flat.invite_code}")).json()["people"]
    ]
    assert "Meera" in names and "Kabir" not in names


async def test_messages_stay_in_their_night(client, flat, db, monkeypatch):
    token = (await _join(client, flat, "Yash")).json()["token"]
    await client.post(
        "/api/room/messages",
        json={"client_msg_id": "msg-night-one", "kind": "action", "action": "in"},
        headers=_auth(token),
    )
    tomorrow = clock.now() + timedelta(days=1)
    monkeypatch.setattr(clock, "now", lambda: tomorrow)
    rows = (await client.get("/api/room/messages", headers=_auth(token))).json()["messages"]
    assert rows == [], "a new evening starts with an empty room"
    total = await db.scalar(select(func.count()).select_from(Message))
    assert total == 1


async def _vote(client, token, client_id, action):
    return await client.post(
        "/api/room/messages",
        json={"client_msg_id": client_id, "kind": "action", "action": action},
        headers=_auth(token),
    )


async def test_skipping_means_no_vote(client, flat):
    token = (await _join(client, flat, "Yash")).json()["token"]
    assert (await _vote(client, token, "skip-test-0001", "order")).status_code == 201
    assert (await _vote(client, token, "skip-test-0002", "skip")).status_code == 201

    refused = await _vote(client, token, "skip-test-0003", "cook")
    assert refused.status_code == 409 and refused.json()["error"]["code"] == "skipping"

    # A retry of the vote cast before skipping still gets its original back.
    retry = await _vote(client, token, "skip-test-0001", "order")
    assert retry.status_code == 200 and retry.json()["duplicate"] is True

    assert (await _vote(client, token, "skip-test-0004", "in")).status_code == 201
    assert (await _vote(client, token, "skip-test-0005", "cook")).status_code == 201

    rows = (await client.get("/api/room/messages", headers=_auth(token))).json()["messages"]
    assert [m["action"] for m in rows] == ["order", "skip", "in", "cook"], (
        "the refused vote left no trace"
    )

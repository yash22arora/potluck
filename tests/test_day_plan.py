"""The day-plan graph, driven the way the room drives it: over the HTTP API.

The planner is a script (tests/planners.py) and Swiggy is the fake, so these
run offline and the same way every time. Phase 4's "done when" is
`test_a_restart_mid_pause_still_orders`.
"""

import asyncio
import itertools

import pytest
from sqlalchemy import select

from potluck import agent
from potluck.db.models import Group
from potluck.graph import close_graph
from potluck.room import clock, service
from potluck.room.permissions import Role
from potluck.swiggy import fake

_ids = itertools.count(1)


class Room:
    """One flat's room, from the flatmates' side."""

    def __init__(self, client, group, tokens):
        self.client, self.group, self.tokens = client, group, tokens

    async def say(self, who: str, text: str, location=None):
        body = {"client_msg_id": f"say-{next(_ids):06d}", "kind": "text", "body": text}
        if location:
            body["location"] = location
        response = await self.client.post("/api/room/messages", json=body, headers=self._auth(who))
        assert response.status_code == 201, response.text
        await agent.drain()

    async def tap(self, who: str, action: str, card: dict, expect=201, location=None, **extra):
        payload = {"card": card["id"], "version": card["version"], **extra}
        body = {
            "client_msg_id": f"tap-{next(_ids):06d}",
            "kind": "answer",
            "action": action,
            "payload": payload,
        }
        if location:
            body["location"] = location
        response = await self.client.post("/api/room/messages", json=body, headers=self._auth(who))
        assert response.status_code == expect, response.text
        await agent.drain()
        return response

    async def messages(self) -> list[dict]:
        response = await self.client.get("/api/room/messages", headers=self._auth("Yash"))
        return response.json()["messages"]

    async def potluck_says(self) -> list[str]:
        return [m["body"] for m in await self.messages() if m["kind"] == "potluck"]

    async def last_card(self, kind: str) -> dict:
        cards = [
            m["payload"]["card"]
            for m in await self.messages()
            if m["kind"] == "potluck" and (m["payload"] or {}).get("card", {}).get("type") == kind
        ]
        assert cards, f"no {kind} card yet; Potluck said: {await self.potluck_says()}"
        return cards[-1]

    def _auth(self, who: str) -> dict:
        return {"Authorization": f"Bearer {self.tokens[who]}"}


@pytest.fixture
async def room(client, db, planner):
    group = await service.create_group(db, "Flat 4B", ["Yash", "Rohan"])
    tokens = {}
    info = (await client.get(f"/api/rooms/{group.invite_code}")).json()
    for person in info["people"]:
        joined = await client.post(
            f"/api/rooms/{group.invite_code}/join",
            json={"person_id": person["id"], "device_id": f"device-{person['name']}-0123456789"},
        )
        tokens[person["name"]] = joined.json()["token"]
    link = await client.post(
        "/api/room/guest-links", headers={"Authorization": f"Bearer {tokens['Yash']}"}
    )
    code = link.json()["url"].rsplit("/", 1)[-1]
    guest = await client.post(
        f"/api/guest/{code}/join", json={"name": "Meera", "device_id": "device-meera-0123456789"}
    )
    tokens["Meera"] = guest.json()["token"]

    planner.when("order biryani", search="biryani", wanted=["chicken dum biryani"])
    planner.when("add a raita", action="revise", wanted=["raita"])
    planner.when("dosa instead", search="dosa", wanted=["masala dosa"])
    planner.when("let's not", action="cancel")
    planner.when("cook tonight", action="not_supported", reply="I can only order in for now.")
    planner.when("office", action="change_address", address_tag="Work")
    for name in ("Yash", "Rohan", "Meera"):
        await _tap_in(client, tokens[name])
    return Room(client, group, tokens)


async def _tap_in(client, token):
    await client.post(
        "/api/room/messages",
        json={"client_msg_id": f"in-{next(_ids):06d}", "kind": "action", "action": "in"},
        headers={"Authorization": f"Bearer {token}"},
    )


async def _to_proposal(room: Room) -> dict:
    await room.say("Yash", "let's order biryani")
    address = await room.last_card("address")
    home = next(o for o in address["options"] if o["tag"] == "Home")
    await room.tap("Rohan", "address", address, address_id=home["id"], tag="Home")
    return await room.last_card("proposal")


# --- the happy path, and the point of the phase --------------------------------


async def test_let_s_order_biryani_to_a_proposal_card(room, planner):
    proposal = await _to_proposal(room)

    assert proposal["restaurant"]["name"] == "Biryani Bros"
    assert proposal["items"] == [
        {
            "id": "m_chicken_biryani",
            "name": "Chicken Dum Biryani",
            "quantity": 3,  # three people tapped I'm in
            "price": 320,
            "total": 960,
            "veg": False,
        }
    ]
    # Swiggy's numbers, not a model's.
    assert proposal["bill"] == {"item_total": 960, "delivery": 0, "taxes": 48, "to_pay": 1008}
    assert proposal["address"] == "Home"
    assert planner.seen[-1].headcount == 3


async def test_a_restart_mid_pause_still_orders(room):
    """Phase 4's "done when": pause at the card, lose the process, tap Confirm."""
    proposal = await _to_proposal(room)

    # The "restart": every connection the graph had is gone. All that's left is
    # what's in Postgres.
    await close_graph()

    await room.tap("Yash", "confirm", proposal, payment="Cash")

    orders = fake.world().food_orders
    assert len(orders) == 1 and orders[0]["status"] == "CONFIRMED"
    assert orders[0]["paymentMethod"] == "Cash" and orders[0]["addressId"] == "addr_fake_home"
    said = await room.potluck_says()
    assert said[-1].startswith("Ordered from Biryani Bros: 3 x Chicken Dum Biryani. ₹1008")


async def test_the_address_is_asked_once_and_remembered(room, db):
    await _to_proposal(room)
    await room.tap("Yash", "not_this", await room.last_card("proposal"))

    await room.say("Rohan", "let's order biryani")
    cards = [
        m["payload"]["card"]["type"]
        for m in await room.messages()
        if m["kind"] == "potluck" and (m["payload"] or {}).get("card")
    ]
    assert cards == ["address", "proposal", "proposal"], "no second address card"
    group = await db.scalar(select(Group).where(Group.id == room.group.id))
    await db.refresh(group)
    assert group.delivery_address_tag == "Home"


# --- people and permissions ----------------------------------------------------


async def test_guests_can_ask_but_not_confirm_or_pick_the_address(room):
    await room.say("Meera", "let's order biryani")
    address = await room.last_card("address")
    denied = await room.tap(
        "Meera", "address", address, expect=403, address_id="addr_fake_home", tag="Home"
    )
    assert "Only flatmates" in denied.json()["error"]["message"]

    await room.tap("Yash", "address", address, address_id="addr_fake_home", tag="Home")
    proposal = await room.last_card("proposal")
    await room.tap("Meera", "confirm", proposal, expect=403, payment="Cash")
    assert fake.world().food_orders == []


async def test_confirm_needs_a_payment_method(room):
    proposal = await _to_proposal(room)
    response = await room.tap("Yash", "confirm", proposal, expect=400)
    assert "UPI or cash" in response.json()["error"]["message"]


async def test_two_confirms_at_once_make_one_order(room):
    proposal = await _to_proposal(room)

    async def confirm(who):
        await room.client.post(
            "/api/room/messages",
            json={
                "client_msg_id": f"race-{who}-{next(_ids):04d}",
                "kind": "answer",
                "action": "confirm",
                "payload": {
                    "card": proposal["id"],
                    "version": proposal["version"],
                    "payment": "Cash",
                },
            },
            headers=room._auth(who),
        )

    await asyncio.gather(confirm("Yash"), confirm("Rohan"))
    await agent.drain()

    assert len(fake.world().food_orders) == 1
    assert "That card isn't open any more." in await room.potluck_says()


async def test_a_retried_confirm_is_one_tap(room):
    proposal = await _to_proposal(room)
    body = {
        "client_msg_id": "confirm-retry-0001",
        "kind": "answer",
        "action": "confirm",
        "payload": {"card": proposal["id"], "version": proposal["version"], "payment": "Cash"},
    }
    for _ in range(2):
        await room.client.post("/api/room/messages", json=body, headers=room._auth("Yash"))
    await agent.drain()
    assert len(fake.world().food_orders) == 1


# --- changing the plan ---------------------------------------------------------


async def test_the_room_can_edit_a_proposal(room):
    first = await _to_proposal(room)
    await room.say("Meera", "add a raita")  # guests can suggest
    second = await room.last_card("proposal")

    assert second["id"] == first["id"] and second["version"] == 2
    assert [(i["name"], i["quantity"]) for i in second["items"]] == [
        ("Chicken Dum Biryani", 3),
        ("Burani Raita", 1),
    ]

    await room.tap("Yash", "confirm", first, payment="Cash")  # the old card
    assert fake.world().food_orders == []
    assert "That's an older card. Use the newest one." in await room.potluck_says()

    await room.tap("Yash", "confirm", second, payment="Cash")
    assert fake.world().food_orders[0]["totalAmount"] == 1050


async def test_a_different_cuisine_replaces_the_proposal(room):
    first = await _to_proposal(room)
    await room.say("Rohan", "actually dosa instead")
    second = await room.last_card("proposal")
    assert second["restaurant"]["name"] == "Dosa Corner"
    assert second["id"] == first["id"] and second["version"] == 2


async def test_not_this_drops_it(room):
    proposal = await _to_proposal(room)
    await room.tap("Rohan", "not_this", proposal)
    await room.tap("Yash", "confirm", proposal, payment="Cash")
    assert fake.world().food_orders == []
    said = await room.potluck_says()
    assert said[-2].startswith("Okay, dropped it")
    assert said[-1] == "That card isn't open any more."


async def test_saying_no_drops_it_too(room):
    await _to_proposal(room)
    await room.say("Yash", "let's not, we'll eat leftovers")
    assert (await room.potluck_says())[-1].startswith("Okay, dropped it")


async def test_cooking_isn_t_supported_yet_and_the_card_stays_open(room):
    proposal = await _to_proposal(room)
    await room.say("Rohan", "should we cook tonight?")
    assert (await room.potluck_says())[-1] == "I can only order in for now."
    await room.tap("Yash", "confirm", proposal, payment="Cash")
    assert len(fake.world().food_orders) == 1


async def test_chatter_is_ignored(room):
    proposal = await _to_proposal(room)
    before = await room.potluck_says()
    await room.say("Meera", "lol rohan you always want biryani")
    assert await room.potluck_says() == before
    await room.tap("Yash", "confirm", proposal, payment="Cash")
    assert len(fake.world().food_orders) == 1


async def test_changing_the_address_asks_again_and_reprices(room):
    await _to_proposal(room)
    await room.say("Yash", "send it to the office")
    address = await room.last_card("address")
    assert address["id"] != "a1"
    work = next(o for o in address["options"] if o["tag"] == "Work")
    await room.tap("Yash", "address", address, address_id=work["id"], tag="Work")
    proposal = await room.last_card("proposal")
    assert proposal["address"] == "Work" and proposal["version"] == 2
    await room.tap("Yash", "confirm", proposal, payment="Cash")
    assert fake.world().food_orders[0]["addressId"] == "addr_fake_work"


# --- paying ----------------------------------------------------------------------


async def test_upi_waits_for_the_money(room):
    proposal = await _to_proposal(room)
    fake.world().upi = "pending"
    await room.tap("Yash", "confirm", proposal, payment="UPI")

    payment = await room.last_card("payment")
    assert payment["amount"] == 1008
    assert fake.world().food_orders[0]["status"] == "PENDING_PAYMENT"

    await room.tap("Yash", "paid", payment)
    assert (await room.potluck_says())[-1].startswith("The payment's still processing")

    fake.world().upi = "succeeds"
    await room.tap("Yash", "paid", payment)
    assert fake.world().food_orders[0]["status"] == "PLACED"
    assert "UPI, paid" in (await room.potluck_says())[-1]


async def test_a_failed_upi_payment_orders_nothing(room):
    proposal = await _to_proposal(room)
    fake.world().upi = "fails"
    await room.tap("Yash", "confirm", proposal, payment="UPI")
    await room.tap("Yash", "paid", await room.last_card("payment"))
    assert fake.world().food_orders[0]["status"] == "PAYMENT_FAILED"
    assert (await room.potluck_says())[-1].startswith("The payment failed")


# --- Swiggy going wrong ----------------------------------------------------------


async def test_swiggy_refusing_is_shown_as_swiggy_said_it(room):
    proposal = await _to_proposal(room)
    fake.world().refuse_orders("Ordering is paused for this account.")
    await room.tap("Yash", "confirm", proposal, payment="Cash")
    assert (await room.potluck_says())[-1] == (
        "Swiggy didn't take the order: Ordering is paused for this account."
    )


async def test_a_timeout_while_ordering_is_never_retried(room):
    proposal = await _to_proposal(room)
    fake.world().fail("place_food_order", "timeout_after_success")
    await room.tap("Yash", "confirm", proposal, payment="Cash")

    assert len(fake.world().food_orders) == 1, "it went through, unseen"
    assert "can't tell whether the order went through" in (await room.potluck_says())[-1]
    assert [c["tool"] for c in _calls() if c["tool"] == "place_food_order"] == ["place_food_order"]


async def test_out_of_stock_dishes_are_never_proposed(room):
    fake.world().out_of_stock("m_chicken_biryani")
    await room.say("Yash", "let's order biryani")
    address = await room.last_card("address")
    await room.tap("Yash", "address", address, address_id="addr_fake_home", tag="Home")
    assert "couldn't put a sensible order together" in (await room.potluck_says())[-1]


async def test_the_planner_falling_over_is_survivable(room, planner):
    planner.fail_next = True
    await room.say("Yash", "let's order biryani")
    assert (await room.potluck_says())[-1].startswith("I couldn't work that out")
    await room.say("Yash", "let's order biryani")
    assert (await room.last_card("address"))["type"] == "address"


# --- the crash that matters --------------------------------------------------------


class _ProcessDied(BaseException):
    """Not an Exception: nothing in the app catches it, like a real kill."""


async def test_dying_while_placing_never_places_twice(room, monkeypatch):
    from potluck.graph.food import Food

    proposal = await _to_proposal(room)
    real_place = Food.place

    async def place_then_die(self, *args, **kwargs):
        await real_place(self, *args, **kwargs)
        raise _ProcessDied

    monkeypatch.setattr(Food, "place", place_then_die)
    with pytest.raises(_ProcessDied):
        await agent.respond(_answer_event(room, proposal, "confirm", payment="Cash"))
    monkeypatch.setattr(Food, "place", real_place)
    await close_graph()

    # The next thing anyone says finds the graph stuck in place_order.
    await room.say("Rohan", "is the food coming?")
    assert len(fake.world().food_orders) == 1, "never placed a second time"
    assert "restarted in the middle of ordering" in " ".join(await room.potluck_says())

    # And the evening carries on: a fresh proposal works.
    await room.say("Rohan", "let's order biryani")
    assert (await room.last_card("proposal"))["version"] == 1


def _answer_event(room, card, action, **extra):
    return agent.RoomEvent(
        group_id=room.group.id,
        room_date=clock.room_date(),
        person_id=1,
        person_name="Yash",
        role=Role.FLATMATE.value,
        kind="answer",
        body="Confirmed",
        action=action,
        payload={"card": card["id"], "version": card["version"], **extra},
    )


def _calls():
    return [{"tool": tool, "args": args} for _, tool, args in fake.world().calls]


async def test_no_api_key_says_so(room, monkeypatch):
    from potluck.agent import day_plan
    from potluck.config import get_settings

    day_plan.set_planner(None)
    monkeypatch.setattr(get_settings(), "openai_api_key", None)
    monkeypatch.setattr(get_settings(), "planner_model", "openai:gpt-6.2-sol")
    await room.say("Yash", "let's order biryani")
    assert "needs OPENAI_API_KEY" in (await room.potluck_says())[-1]


def test_the_key_comes_from_settings_not_the_environment(monkeypatch):
    """`make dev` reads .env through settings only; the SDK must get the key."""
    from potluck import llm
    from potluck.config import get_settings

    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setattr(get_settings(), "openai_api_key", "sk-from-settings")
    monkeypatch.setattr(get_settings(), "planner_model", "openai:gpt-6.2-sol")
    llm.get_chat_model.cache_clear()
    try:
        model = llm.get_chat_model("planner")
        assert model.model_name == "gpt-6.2-sol"
        assert model.openai_api_key.get_secret_value() == "sk-from-settings"
        assert model.use_responses_api is True, "GPT-6 Sol only calls tools there"
    finally:
        llm.get_chat_model.cache_clear()


# --- what the room asked for after trying it (Dec 6) ----------------------------


async def test_what_s_in_the_cart_gets_an_answer(room, planner):
    planner.when("in the cart", action="status")
    await room.say("Yash", "whats in the cart?")
    assert (await room.potluck_says())[-1].startswith("Nothing in the cart yet.")

    await _to_proposal(room)
    await room.say("Rohan", "whats in the cart?")
    said = (await room.potluck_says())[-1]
    assert said.startswith("On the table: Biryani Bros: 3 x Chicken Dum Biryani, ₹1008")


async def test_already_delivering_there_doesn_t_ask_again(room, planner):
    planner.when("deliver to home", action="change_address", address_tag="Home")
    proposal = await _to_proposal(room)
    await room.say("Yash", "deliver to home, purva fountain square")
    assert (await room.potluck_says())[-1] == "Already delivering to Home."
    await room.tap("Yash", "confirm", proposal, payment="Cash")
    assert len(fake.world().food_orders) == 1, "the card stayed open"


async def test_naming_a_saved_address_suggests_it(room, planner):
    planner.when("send it to work", action="change_address", address_tag="Work")
    await _to_proposal(room)
    await room.say("Yash", "send it to work")
    card = await room.last_card("address")
    assert card["suggested"] == "addr_fake_work"
    assert (await room.potluck_says())[-1].startswith("Deliver there instead?")


async def test_talking_while_the_address_card_is_open(room, planner):
    planner.when("in the cart", action="status")
    await room.say("Yash", "whats in the cart?")
    await room.say("Yash", "let's order biryani")  # asks for the address
    address = await room.last_card("address")

    await room.say("Rohan", "whats in the cart?")
    assert "pick where food goes" in (await room.potluck_says())[-1]
    await room.say("Rohan", "actually dosa instead")
    assert (await room.potluck_says())[-1].startswith("Noted.")

    await room.tap("Yash", "address", address, address_id="addr_fake_home", tag="Home")
    assert (await room.last_card("proposal"))["restaurant"]["name"] == "Dosa Corner"


async def test_nothing_found_says_what_the_pretend_swiggy_has(room, planner):
    planner.when("burrito", search="california burrito", wanted=["burrito"])
    await room.say("Yash", "california burrito?")
    address = await room.last_card("address")
    await room.tap("Yash", "address", address, address_id="addr_fake_home", tag="Home")
    said = (await room.potluck_says())[-1]
    assert said.startswith("I couldn't find anywhere open for california burrito")
    assert "pretend Swiggy, which only has biryani" in said


# --- practice mode: real data, no money ---------------------------------------------


@pytest.fixture
def practice(monkeypatch):
    """Practice mode, with the fake standing in for real Swiggy's data so the
    test stays offline. The money guard under test is the real one."""
    from potluck.config import get_settings
    from potluck.swiggy.client import SwiggyClient

    monkeypatch.setattr(get_settings(), "swiggy_data", "live")
    monkeypatch.setattr(SwiggyClient, "live", property(lambda self: False))
    assert get_settings().swiggy_mode == "practice"


async def test_practice_mode_never_sends_an_order(room, practice):
    proposal = await _to_proposal(room)
    await room.tap("Yash", "confirm", proposal, payment="UPI")

    said = (await room.potluck_says())[-1]
    assert said.startswith("Practice mode, so nothing was ordered or charged.")
    assert "Biryani Bros: 3 x Chicken Dum Biryani, ₹1008, UPI, to Home" in said
    assert fake.world().food_orders == []
    assert "place_food_order" not in [c["tool"] for c in _calls()], "never left the client"


async def test_the_money_guard_covers_every_surface(practice):
    from potluck.swiggy.client import SPENDS_MONEY, SwiggyClient
    from potluck.swiggy.servers import Surface

    client = SwiggyClient(db=None)
    for surface, tool in [
        (Surface.FOOD, "place_food_order"),
        (Surface.INSTAMART, "checkout"),
        (Surface.DINEOUT, "book_table"),
    ]:
        result = await client.call_tool(surface, tool, {})
        assert result.structured_content["data"]["status"] == "PRACTICE"
    for tool in ("confirm_order", "check_payment_status"):
        result = await client.call_tool(Surface.FOOD, tool, {"orderId": "x"})
        assert result.is_error and "Practice mode" in result.structured_content["error"]["message"]
    assert fake.world().calls == []
    assert {"place_food_order", "checkout", "book_table"} <= SPENDS_MONEY


async def test_a_card_from_another_mode_can_t_be_confirmed(room, monkeypatch):
    from potluck.config import get_settings
    from potluck.swiggy.client import SwiggyClient

    proposal = await _to_proposal(room)  # made against the fake
    monkeypatch.setattr(get_settings(), "swiggy_data", "live")
    monkeypatch.setattr(SwiggyClient, "live", property(lambda self: False))

    await room.tap("Yash", "confirm", proposal, payment="Cash")
    assert (await room.potluck_says())[-1] == "That card isn't open any more."
    assert fake.world().food_orders == []


async def test_the_room_is_told_which_swiggy_it_s_on(room):
    me = await room.client.get("/api/me", headers=room._auth("Meera"))
    assert me.json()["swiggy"] == "fake"


# --- real Swiggy's shapes ----------------------------------------------------------


def _result(body: dict):
    import json

    from mcp import types

    return types.CallToolResult(
        content=[types.TextContent(type="text", text=json.dumps(body))],
        structured_content=body,
        is_error=False,
    )


class _Answers:
    """A SwiggyClient stand-in that answers each tool with a canned body."""

    def __init__(self, **bodies):
        self.bodies = bodies

    async def call_tool(self, surface, name, arguments=None):
        return _result(self.bodies[name])


async def test_real_swiggy_s_unwrapped_answers_are_read():
    """Live get_addresses sends the data itself, not {success, data, message}."""
    from potluck.graph.food import Food

    food = Food(
        _Answers(
            get_addresses={
                "addresses": [
                    {"id": "real-1", "addressTag": "Home", "area": "Bellandur"},
                    {"id": "real-2", "addressTag": "Office"},
                ],
                "resolution": {"needsUserClarification": True},
            }
        )
    )
    assert await food.addresses() == [
        {"id": "real-1", "tag": "Home", "area": "Bellandur"},
        {"id": "real-2", "tag": "Office", "area": ""},
    ]


async def test_an_unknown_shape_says_so_instead_of_no_addresses():
    from potluck.graph.food import Food, SwiggyShape

    food = Food(_Answers(get_addresses={"savedLocations": [{"id": "x"}]}))
    with pytest.raises(SwiggyShape, match="no 'addresses'"):
        await food.addresses()


# --- addresses near you, and cards that can't collide ---------------------------

INDIRANAGAR = {"lat": 12.97191, "lng": 77.64123}  # near the fake's "Friend's place"


async def test_card_ids_never_repeat_across_swiggy_modes(room, monkeypatch):
    """Practice mode's first card was "a1" again, and the page had already seen
    the fake's "a1" closed, so it hid the new card's addresses."""
    from potluck.config import get_settings
    from potluck.swiggy.client import SwiggyClient

    await room.say("Yash", "let's order biryani")
    fake_card = await room.last_card("address")
    monkeypatch.setattr(get_settings(), "swiggy_data", "live")
    monkeypatch.setattr(SwiggyClient, "live", property(lambda self: False))
    await room.say("Yash", "let's order biryani")
    practice_card = await room.last_card("address")

    assert fake_card["id"] == "a1-fake" and practice_card["id"] == "a1-practice"


async def test_nearest_to_me_reorders_the_card(room, db):
    await room.say("Yash", "let's order biryani")
    first = await room.last_card("address")
    assert [o["tag"] for o in first["options"]][0] == "Home"

    await room.tap("Rohan", "locate", first, location=INDIRANAGAR)
    second = await room.last_card("address")
    assert second["id"] == first["id"] and second["version"] == 2 and second["near"] == "Rohan"
    assert [o["tag"] for o in second["options"]][0] == "Friend's place"

    calls = [args for _, tool, args in fake.world().calls if tool == "get_addresses"]
    assert calls[-1] == {"latitude": 12.972, "longitude": 77.641}, "rounded to ~100 m"

    await room.tap("Rohan", "address", first, address_id="addr_fake_friend", tag="x")
    assert (await room.potluck_says())[-1] == "That's an older card. Use the newest one."


async def test_a_message_with_a_location_gets_a_sorted_first_card(room):
    await room.say("Yash", "let's order biryani", location=INDIRANAGAR)
    card = await room.last_card("address")
    assert card["near"] == "Yash" and card["options"][0]["tag"] == "Friend's place"


async def test_a_location_is_never_stored(room, db):
    from sqlalchemy import text

    await room.say("Yash", "let's order biryani", location=INDIRANAGAR)
    card = await room.last_card("address")
    await room.tap("Rohan", "locate", card, location=INDIRANAGAR)

    import json

    from potluck.graph import get_graph, thread_id

    messages = (await db.execute(text("SELECT payload::text FROM messages"))).scalars().all()
    graph = await get_graph()
    config = {"configurable": {"thread_id": thread_id(room.group.id, clock.room_date())}}
    history = [snap async for snap in graph.aget_state_history(config)]
    plans = [json.dumps(snap.values, default=str) for snap in history]
    stored = " ".join(str(x) for x in (*messages, *plans))
    assert len(history) > 3, "looked at every checkpoint, not none"
    assert "12.97" not in stored and "77.64" not in stored
    assert "location" not in stored


async def test_guests_can_t_reorder_addresses(room):
    await room.say("Meera", "let's order biryani")
    card = await room.last_card("address")
    await room.tap("Meera", "locate", card, expect=403, location=INDIRANAGAR)

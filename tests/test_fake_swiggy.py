"""The fake Swiggy, driven through the same `SwiggyClient` the agent will use.

Phase 3's "done when": everything here runs with no network (conftest blocks
it), and every failure the agent must survive can be made to happen on demand.
"""

import socket
from datetime import date, timedelta

import pytest

from potluck.swiggy import fake, tokens
from potluck.swiggy.client import SwiggyClient
from potluck.swiggy.fake.server import TOOLS, served_definition, snapshot
from potluck.swiggy.servers import Surface

FOOD, IM, DO = Surface.FOOD, Surface.INSTAMART, Surface.DINEOUT
HOME = "addr_fake_home"
CASH = {"addressId": HOME, "paymentMethod": "Cash"}


@pytest.fixture
def swiggy():
    fake.world().reset()
    client = SwiggyClient(db=None)  # the fake needs no database and no token
    assert client.live is False
    return client


def ok(result) -> dict:
    assert not result.is_error, result.structured_content
    assert result.structured_content["success"] is True
    return result.structured_content["data"]


def error(result) -> str:
    assert result.is_error
    return result.structured_content["error"]["message"]


async def _biryani_in_cart(swiggy, quantity=2):
    ok(
        await swiggy.call_tool(
            FOOD,
            "update_food_cart",
            {
                "restaurantId": "r_biryani_bros",
                "addressId": HOME,
                "cartItems": [{"menu_item_id": "m_chicken_biryani", "quantity": quantity}],
            },
        )
    )


# --- the shape of it -------------------------------------------------------


async def test_each_surface_lists_its_tools(swiggy):
    food = {t["name"] for t in await swiggy.list_tools(FOOD)}
    instamart = {t["name"] for t in await swiggy.list_tools(IM, include_schema=True)}
    dineout = {t["name"] for t in await swiggy.list_tools(DO)}
    assert {"search_restaurants", "update_food_cart", "place_food_order", "confirm_order"} <= food
    assert {"search_products", "update_cart", "checkout", "get_orders"} <= instamart
    assert {"get_available_slots", "book_table"} <= dineout


async def test_bad_arguments_are_refused_like_the_real_server(swiggy):
    message = error(await swiggy.call_tool(FOOD, "search_restaurants", {"addressId": HOME}))
    assert "'query' is a required property" in message
    # Food wants an addressId or a latitude/longitude pair, and says so.
    no_location = error(await swiggy.call_tool(FOOD, "search_restaurants", {"query": "x"}))
    assert "is not valid under any of the given schemas" in no_location


async def test_addresses_decline_to_guess(swiggy):
    data = ok(await swiggy.call_tool(IM, "get_addresses", {}))
    assert data["resolution"]["needsUserClarification"] is True
    assert [a["addressTag"] for a in data["addresses"]] == ["Home", "Work", "Friend's place"]


async def _place(swiggy, method="Cash"):
    return await swiggy.call_tool(
        FOOD, "place_food_order", {"addressId": HOME, "paymentMethod": method}
    )


async def _food_orders(swiggy, active_only=False):
    args = {"addressId": HOME, "activeOnly": active_only}
    return ok(await swiggy.call_tool(FOOD, "get_food_orders", args))["orders"]


async def test_same_calls_same_answers(swiggy):
    async def run():
        fake.world().reset()
        await _biryani_in_cart(swiggy)
        return ok(await _place(swiggy))

    assert await run() == await run()


# --- food --------------------------------------------------------------------


async def test_a_cash_food_order_end_to_end(swiggy):
    query = {"query": "biryani", "addressId": HOME}
    found = ok(await swiggy.call_tool(FOOD, "search_restaurants", query))
    assert found["restaurants"][0]["id"] == "r_biryani_bros"

    await _biryani_in_cart(swiggy)
    cart = ok(await swiggy.call_tool(FOOD, "get_food_cart", {"addressId": HOME}))
    assert cart["pricing"] == {
        "item_total": 640,
        "delivery_charge": 0,
        "delivery_charge_strikeoff": 40,
        "taxes_and_charges": 32,
        "to_pay": 672,
    }

    placed = ok(await _place(swiggy))
    assert placed["status"] == "CONFIRMED" and placed["totalAmount"] == 672

    assert [o["orderId"] for o in await _food_orders(swiggy)] == [placed["orderId"]]
    assert ok(await swiggy.call_tool(FOOD, "get_food_cart", {"addressId": HOME}))["item_count"] == 0

    tracked = ok(await swiggy.call_tool(FOOD, "track_food_order", {}))["orders"]
    assert [t["orderId"] for t in tracked] == [placed["orderId"]], "no id: every active order"


async def test_no_payment_method_is_rejected_not_defaulted(swiggy):
    await _biryani_in_cart(swiggy)
    message = error(await swiggy.call_tool(FOOD, "place_food_order", {"addressId": HOME}))
    assert "paymentMethod is required" in message
    assert await _food_orders(swiggy) == []


async def test_a_closed_restaurant_takes_no_cart(swiggy):
    message = error(
        await swiggy.call_tool(
            FOOD,
            "update_food_cart",
            {
                "restaurantId": "r_midnight_momos",
                "addressId": HOME,
                "cartItems": [{"menu_item_id": "m_veg_momos", "quantity": 1}],
            },
        )
    )
    assert "not accepting orders" in message


async def _upi_order(swiggy):
    await _biryani_in_cart(swiggy)
    placed = ok(await _place(swiggy, "UPI"))
    assert placed["status"] == "PENDING_PAYMENT"
    return placed


async def test_upi_success_is_settled_by_the_status_check(swiggy):
    placed = await _upi_order(swiggy)
    status = ok(await swiggy.call_tool(FOOD, "check_payment_status", {"paasId": placed["paasId"]}))
    assert status["paymentStatus"] == "SUCCESS" and status["settled"] is True
    assert status["orderStatus"] == "PLACED"
    again = {"orderId": placed["orderId"], "addressId": HOME}
    assert ok(await swiggy.call_tool(FOOD, "confirm_order", again))["status"] == "PLACED"


async def test_upi_pending_is_not_an_order_and_times_out(swiggy):
    fake.world().upi = "pending"
    placed = await _upi_order(swiggy)
    paas = {"paasId": placed["paasId"]}
    status = ok(await swiggy.call_tool(FOOD, "check_payment_status", paas))
    assert status["paymentStatus"] == "PENDING" and status["settled"] is False

    # confirm_order while still pending is the end of the wait: the order fails.
    confirm = {"orderId": placed["orderId"], "addressId": HOME}
    assert "timed out" in error(await swiggy.call_tool(FOOD, "confirm_order", confirm))
    assert (await _food_orders(swiggy))[0]["status"] == "PAYMENT_FAILED"
    assert await _food_orders(swiggy, active_only=True) == []


async def test_upi_can_fail(swiggy):
    fake.world().upi = "fails"
    placed = await _upi_order(swiggy)
    paas = {"paasId": placed["paasId"]}
    status = ok(await swiggy.call_tool(FOOD, "check_payment_status", paas))
    assert status["paymentStatus"] == "FAILED"
    confirm = {"orderId": placed["orderId"], "addressId": HOME}
    assert "fresh payment" in error(await swiggy.call_tool(FOOD, "confirm_order", confirm))


async def test_food_confirm_needs_the_address(swiggy):
    placed = await _upi_order(swiggy)
    confirm = {"orderId": placed["orderId"]}
    assert "addressId is required" in error(await swiggy.call_tool(FOOD, "confirm_order", confirm))


async def test_out_of_stock_food(swiggy):
    fake.world().out_of_stock("m_chicken_biryani")
    query = {"query": "chicken dum", "addressId": HOME}
    menu = ok(await swiggy.call_tool(FOOD, "search_menu", query))
    assert menu["items"][0]["inStock"] is False
    with pytest.raises(AssertionError):
        await _biryani_in_cart(swiggy)


async def test_swiggy_can_refuse_an_order(swiggy):
    """There's no cart-value limit; Swiggy refuses what the account can't do."""
    fake.world().refuse_orders("Ordering is not permitted for this account right now.")
    await _biryani_in_cart(swiggy, quantity=5)
    assert "not permitted" in error(await _place(swiggy))
    cart = ok(await swiggy.call_tool(FOOD, "get_food_cart", {"addressId": HOME}))
    assert cart["item_count"] == 5, "cart kept"
    fake.world().refuse_orders(None)
    assert ok(await _place(swiggy))["status"] == "CONFIRMED"


# --- instamart ---------------------------------------------------------------


async def _milk_and_eggs(swiggy, **extra):
    return ok(
        await swiggy.call_tool(
            IM,
            "update_cart",
            {
                "selectedAddressId": HOME,
                "items": [
                    {"spinId": "spin_milk_1l", "skuId": "sku_milk_1l", "quantity": 2},
                    {"spinId": "spin_eggs_12", "skuId": "sku_eggs_12", "quantity": 1},
                ],
                **extra,
            },
        )
    )


async def test_groceries_end_to_end_and_a_duplicate_is_caught(swiggy):
    found = ok(await swiggy.call_tool(IM, "search_products", {"query": "milk", "addressId": HOME}))
    assert [v["spinId"] for v in found["products"][0]["variations"]] == [
        "spin_milk_500ml",
        "spin_milk_1l",
    ]
    cart = await _milk_and_eggs(swiggy)
    assert cart["billBreakdown"]["toPay"]["value"] == 56 * 2 + 92 + 0 + 5

    first = ok(await swiggy.call_tool(IM, "checkout", CASH))
    assert first["status"] == "CONFIRMED"

    await _milk_and_eggs(swiggy)
    message = error(await swiggy.call_tool(IM, "checkout", CASH))
    assert "duplicate" in message and first["orderId"] in message

    second = ok(await swiggy.call_tool(IM, "checkout", {**CASH, "confirmDuplicate": True}))
    assert second["orderId"] != first["orderId"]
    assert ok(await swiggy.call_tool(IM, "get_orders", {}))["count"] == 2


async def test_a_grocery_upi_order_settles_on_the_status_check(swiggy):
    await _milk_and_eggs(swiggy)
    placed = ok(await swiggy.call_tool(IM, "checkout", {**CASH, "paymentMethod": "UPI"}))
    assert placed["status"] == "PENDING_PAYMENT"
    paas = {"paasId": placed["paasId"], "orderId": placed["orderId"]}
    assert ok(await swiggy.call_tool(IM, "check_payment_status", paas))["orderStatus"] == "PLACED"
    # Instamart's confirm needs the paasId, Food's the addressId.
    no_paas = {"orderId": placed["orderId"]}
    assert "paasId is required" in error(await swiggy.call_tool(IM, "confirm_order", no_paas))
    assert ok(await swiggy.call_tool(IM, "confirm_order", paas))["status"] == "PLACED"
    track = {"orderId": placed["orderId"], "lat": 12.93, "lng": 77.62}
    assert ok(await swiggy.call_tool(IM, "track_order", track))["status"] == "PACKING"


async def test_out_of_stock_groceries_are_left_out(swiggy):
    fake.world().out_of_stock("sku_eggs_12")
    cart = await _milk_and_eggs(swiggy)
    assert [i["spinId"] for i in cart["items"]] == ["spin_milk_1l"]
    assert cart["removedOutOfStockItems"][0]["spinId"] == "spin_eggs_12"


async def test_too_many_is_capped(swiggy):
    cart = ok(
        await swiggy.call_tool(
            IM,
            "update_cart",
            {"selectedAddressId": HOME, "items": [{"spinId": "spin_bread_400g", "quantity": 9}]},
        )
    )
    assert cart["items"][0]["quantity"] == 5
    assert cart["reducedQuantityItems"][0]["cappedQuantity"] == 5


# --- dineout ---------------------------------------------------------------


async def _first_slot(swiggy):
    tomorrow = (date.today() + timedelta(days=1)).isoformat()
    slots = ok(
        await swiggy.call_tool(
            DO,
            "get_available_slots",
            {
                "restaurantId": "d_terrace_table",
                "date": tomorrow,
                "latitude": 12.97,
                "longitude": 77.64,
            },
        )
    )["slots"]
    return slots[0]


async def _book(swiggy, slot):
    return await swiggy.call_tool(
        DO,
        "book_table",
        {
            "restaurantId": "d_terrace_table",
            "slotId": slot["slotId"],
            "itemId": slot["deals"][0]["itemId"],
            "reservationTime": slot["reservationTime"],
            "guestCount": 4,
            "latitude": 12.97,
            "longitude": 77.64,
        },
    )


async def test_a_table_is_booked(swiggy):
    found = ok(
        await swiggy.call_tool(
            DO,
            "search_restaurants_dineout",
            {"query": "indiranagar", "latitude": 12.97, "longitude": 77.64},
        )
    )
    assert found["restaurants"][0]["id"] == "d_terrace_table"
    slot = await _first_slot(swiggy)
    assert slot["displayTime"] == "7:00 PM"
    booking = ok(await _book(swiggy, slot))
    assert booking["status"] == "CONFIRMED" and booking["guestCount"] == 4
    assert booking["reservationTime"] == "7:00 PM"


async def test_a_slot_can_fill_up_while_you_decide(swiggy):
    slot = await _first_slot(swiggy)
    fake.world().slot_taken(slot["slotId"])
    assert "no longer available" in error(await _book(swiggy, slot))


# --- the connection going wrong ----------------------------------------------


async def test_a_timeout_before_swiggy_means_nothing_happened(swiggy):
    await _biryani_in_cart(swiggy)
    fake.world().fail("place_food_order", "timeout")
    with pytest.raises(fake.FakeTimeout):
        await _place(swiggy)
    assert await _food_orders(swiggy) == []


async def test_a_timeout_after_success_hides_a_real_order(swiggy):
    """The case phase 7 exists for: the caller saw a failure, Swiggy saw an order.

    Swiggy's own advice for it: never place again after a timeout; look in
    get_food_orders with activeOnly=true first.
    """
    await _biryani_in_cart(swiggy)
    fake.world().fail("place_food_order", "timeout_after_success")
    with pytest.raises(fake.FakeTimeout, match="may have gone through"):
        await _place(swiggy)
    active = await _food_orders(swiggy, active_only=True)
    assert len(active) == 1 and active[0]["status"] == "CONFIRMED"


async def test_a_server_error_changes_nothing_and_can_repeat(swiggy):
    await _milk_and_eggs(swiggy)
    fake.world().fail("checkout", "server_error", times=2)
    assert "503" in error(await swiggy.call_tool(IM, "checkout", CASH))
    assert "503" in error(await swiggy.call_tool(IM, "checkout", CASH))
    assert ok(await swiggy.call_tool(IM, "checkout", CASH))["status"] == "CONFIRMED"
    assert ok(await swiggy.call_tool(IM, "get_orders", {}))["count"] == 1


async def test_an_expired_token_asks_for_a_human(swiggy):
    fake.world().fail("get_food_orders", "token_expired")
    with pytest.raises(tokens.NeedsAuthorization):
        await swiggy.call_tool(FOOD, "get_food_orders", {"addressId": HOME})


def test_unknown_failure_kinds_are_refused():
    with pytest.raises(ValueError):
        fake.world().fail("checkout", "gremlins")


# --- the switches over HTTP ----------------------------------------------------


async def test_the_switches_work_over_http(client):
    fake.world().reset()
    response = await client.post(
        "/fake-swiggy/fail", json={"tool": "checkout", "kind": "timeout_after_success", "times": 2}
    )
    assert response.status_code == 200
    assert response.json()["failures"]["checkout"] == {
        "kind": "timeout_after_success",
        "remaining": 2,
    }
    assert (await client.post("/fake-swiggy/upi", json={"mode": "sideways"})).status_code == 400
    refused = await client.post("/fake-swiggy/refuse", json={"reason": "Not today."})
    assert refused.json()["order_refusal"] == "Not today."
    await client.post("/fake-swiggy/reset")
    assert (await client.get("/fake-swiggy/state")).json()["failures"] == {}


# --- staying honest ----------------------------------------------------------


@pytest.mark.parametrize("surface", list(Surface))
def test_the_fake_matches_real_swiggy(surface):
    """Every faked tool exists on the real server with the same parameters.

    Needs `make probe c="snapshot"` to have recorded the real schemas; skipped
    until then. When Swiggy renames something, this is the test that says so.
    """
    real = snapshot(surface)
    if not real:
        pytest.skip(f'no snapshot for {surface}: run `make probe c="snapshot"`')
    problems = []
    for tool in TOOLS[surface]:
        if tool.name not in real:
            problems.append(f"{tool.name}: not on the real {surface} server")
            continue
        real_schema = real[tool.name]["input_schema"] or {}
        real_props = set((real_schema.get("properties") or {}).keys())
        ours = set(tool.schema["properties"])
        if ours - real_props:
            problems.append(
                f"{tool.name}: fake has {sorted(ours - real_props)} that Swiggy doesn't"
            )
        if set(real_schema.get("required") or []) != set(tool.schema["required"]):
            problems.append(
                f"{tool.name}: required {sorted(tool.schema['required'])} "
                f"vs Swiggy's {sorted(real_schema.get('required') or [])}"
            )
        # The fake advertises Swiggy's own schema once it has it.
        assert served_definition(surface, tool)[1] == real_schema
    assert not problems, "\n".join(problems)


def test_tests_cannot_reach_the_network():
    with pytest.raises(Exception, match="may not reach the network"):
        socket.create_connection(("203.0.113.7", 443), timeout=1)  # TEST-NET, never routed

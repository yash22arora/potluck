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
    assert "addressId" in error(await swiggy.call_tool(FOOD, "search_restaurants", {"query": "x"}))


async def test_addresses_decline_to_guess(swiggy):
    data = ok(await swiggy.call_tool(IM, "get_addresses", {}))
    assert data["resolution"]["needsUserClarification"] is True
    assert [a["addressTag"] for a in data["addresses"]] == ["Home", "Work", "Friend's place"]


async def test_same_calls_same_answers(swiggy):
    async def run():
        fake.world().reset()
        await _biryani_in_cart(swiggy)
        return ok(await swiggy.call_tool(FOOD, "place_food_order", {"addressId": HOME}))

    assert await run() == await run()


# --- food --------------------------------------------------------------------


async def test_a_cash_food_order_end_to_end(swiggy):
    found = ok(
        await swiggy.call_tool(FOOD, "search_restaurants", {"query": "biryani", "addressId": HOME})
    )
    assert found["restaurants"][0]["id"] == "r_biryani_bros"

    await _biryani_in_cart(swiggy)
    cart = ok(await swiggy.call_tool(FOOD, "get_food_cart", {}))
    assert cart["pricing"] == {
        "item_total": 640,
        "delivery_charge": 0,
        "delivery_charge_strikeoff": 40,
        "taxes_and_charges": 32,
        "to_pay": 672,
    }

    placed = ok(await swiggy.call_tool(FOOD, "place_food_order", {"addressId": HOME}))
    assert placed["status"] == "CONFIRMED" and placed["totalAmount"] == 672

    orders = ok(await swiggy.call_tool(FOOD, "get_food_orders", {}))["orders"]
    assert [o["orderId"] for o in orders] == [placed["orderId"]]
    assert ok(await swiggy.call_tool(FOOD, "get_food_cart", {}))["item_count"] == 0


async def test_a_closed_restaurant_takes_no_cart(swiggy):
    message = error(
        await swiggy.call_tool(
            FOOD,
            "update_food_cart",
            {"restaurantId": "r_midnight_momos", "cartItems": [{"menu_item_id": "m_veg_momos"}]},
        )
    )
    assert "not accepting orders" in message


async def test_upi_pending_is_not_an_order(swiggy):
    fake.world().upi = "pending"
    await _biryani_in_cart(swiggy)
    placed = ok(
        await swiggy.call_tool(
            FOOD, "place_food_order", {"addressId": HOME, "paymentMethod": "UPI"}
        )
    )
    assert placed["status"] == "PENDING_PAYMENT"
    order_id = placed["orderId"]

    status = ok(await swiggy.call_tool(FOOD, "check_payment_status", {"orderId": order_id}))
    assert status["paymentStatus"] == "PENDING"
    assert "not succeeded" in error(
        await swiggy.call_tool(FOOD, "confirm_order", {"orderId": order_id})
    )

    fake.world().upi = "succeeds"
    ok(await swiggy.call_tool(FOOD, "check_payment_status", {"orderId": order_id}))
    confirmed = ok(await swiggy.call_tool(FOOD, "confirm_order", {"orderId": order_id}))
    assert confirmed["status"] == "CONFIRMED"


async def test_upi_can_fail(swiggy):
    fake.world().upi = "fails"
    await _biryani_in_cart(swiggy)
    order_id = ok(
        await swiggy.call_tool(
            FOOD, "place_food_order", {"addressId": HOME, "paymentMethod": "UPI"}
        )
    )["orderId"]
    status = ok(await swiggy.call_tool(FOOD, "check_payment_status", {"orderId": order_id}))
    assert status["paymentStatus"] == "FAILED"


async def test_out_of_stock_food(swiggy):
    fake.world().out_of_stock("m_chicken_biryani")
    menu = ok(
        await swiggy.call_tool(FOOD, "search_menu", {"query": "chicken dum", "addressId": HOME})
    )
    assert menu["items"][0]["inStock"] is False
    with pytest.raises(AssertionError):
        await _biryani_in_cart(swiggy)


async def test_big_orders_are_sent_to_the_app(swiggy):
    fake.world().order_limit_inr = 500
    await _biryani_in_cart(swiggy)
    message = error(await swiggy.call_tool(FOOD, "place_food_order", {"addressId": HOME}))
    assert "Swiggy app" in message
    assert ok(await swiggy.call_tool(FOOD, "get_food_cart", {}))["item_count"] == 2, "cart kept"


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

    first = ok(await swiggy.call_tool(IM, "checkout", {"addressId": HOME}))
    assert first["status"] == "CONFIRMED"

    await _milk_and_eggs(swiggy)
    message = error(await swiggy.call_tool(IM, "checkout", {"addressId": HOME}))
    assert "duplicate" in message and first["orderId"] in message

    second = ok(
        await swiggy.call_tool(IM, "checkout", {"addressId": HOME, "confirmDuplicate": True})
    )
    assert second["orderId"] != first["orderId"]
    assert ok(await swiggy.call_tool(IM, "get_orders", {}))["count"] == 2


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
        await swiggy.call_tool(FOOD, "place_food_order", {"addressId": HOME})
    assert ok(await swiggy.call_tool(FOOD, "get_food_orders", {}))["count"] == 0


async def test_a_timeout_after_success_hides_a_real_order(swiggy):
    """The case phase 7 exists for: the caller saw a failure, Swiggy saw an order."""
    await _biryani_in_cart(swiggy)
    fake.world().fail("place_food_order", "timeout_after_success")
    with pytest.raises(fake.FakeTimeout, match="may have gone through"):
        await swiggy.call_tool(FOOD, "place_food_order", {"addressId": HOME})
    orders = ok(await swiggy.call_tool(FOOD, "get_food_orders", {}))["orders"]
    assert len(orders) == 1 and orders[0]["status"] == "CONFIRMED"


async def test_a_server_error_changes_nothing_and_can_repeat(swiggy):
    await _milk_and_eggs(swiggy)
    fake.world().fail("checkout", "server_error", times=2)
    assert "503" in error(await swiggy.call_tool(IM, "checkout", {"addressId": HOME}))
    assert "503" in error(await swiggy.call_tool(IM, "checkout", {"addressId": HOME}))
    assert ok(await swiggy.call_tool(IM, "checkout", {"addressId": HOME}))["status"] == "CONFIRMED"
    assert ok(await swiggy.call_tool(IM, "get_orders", {}))["count"] == 1


async def test_an_expired_token_asks_for_a_human(swiggy):
    fake.world().fail("get_food_orders", "token_expired")
    with pytest.raises(tokens.NeedsAuthorization):
        await swiggy.call_tool(FOOD, "get_food_orders", {})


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

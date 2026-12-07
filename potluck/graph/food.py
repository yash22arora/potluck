"""Swiggy Food, as the day-plan graph needs it.

A thin layer over `SwiggyClient` that unwraps Swiggy's answer and turns a "no"
into `SwiggyRefused` with Swiggy's own words, so a node can show the room
exactly what Swiggy said.

Two shapes come back, and both are handled: the docs' (and the fake's)
`{success, data, message}` envelope, and what the live servers actually send
for at least `get_addresses`, which is the data itself at the top level
(`{"addresses": [...], "resolution": ...}`). Found Dec 6, 2026, when practice
mode read an empty address list from a real account.

Field names come from the live tool schemas (`snapshot/food.json`) and the
fake's responses, which follow Swiggy's docs. Reads use `.get()` with
fallbacks: a missing field should make a card plainer, not crash dinner.
"""

from __future__ import annotations

import json
from typing import Any

from potluck.logging import get_logger
from potluck.swiggy.client import SwiggyClient
from potluck.swiggy.servers import Surface

log = get_logger(__name__)


class SwiggyRefused(Exception):
    """Swiggy answered and said no: out of stock, closed, not permitted..."""


class SwiggyShape(SwiggyRefused):
    """Swiggy answered, but not in a shape this code knows how to read."""


_ENVELOPE_KEYS = {"success", "data", "message", "error"}


def _data(envelope: dict) -> dict:
    """The payload, whether or not it came wrapped in an envelope."""
    data = envelope.get("data")
    if isinstance(data, dict):
        return data
    return {k: v for k, v in envelope.items() if k not in _ENVELOPE_KEYS}


def _envelope(result) -> dict:
    content = getattr(result, "structured_content", None)
    if isinstance(content, dict):
        return content
    text = " ".join(getattr(c, "text", "") for c in (result.content or []))
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return parsed
    except ValueError:
        pass
    return {"success": not result.is_error, "data": {}, "message": text}


def _reason(envelope: dict) -> str:
    error = envelope.get("error")
    if isinstance(error, dict) and error.get("message"):
        return str(error["message"])
    return str(envelope.get("message") or "Swiggy said no, without a reason.")


class Food:
    def __init__(self, client: SwiggyClient):
        self.client = client

    async def _call(self, tool: str, arguments: dict[str, Any]) -> dict:
        result = await self.client.call_tool(Surface.FOOD, tool, arguments)
        envelope = _envelope(result)
        if result.is_error or envelope.get("success") is False:
            raise SwiggyRefused(_reason(envelope))
        return _data(envelope)

    def _expect(self, tool: str, data: dict, key: str) -> list:
        """The list under `key`, or a clear error. An answer without it means
        Swiggy's shape isn't the one this code reads; logging the keys (never
        the values: addresses are personal) is what makes that fixable."""
        value = data.get(key)
        if isinstance(value, list):
            return value
        log.warning("swiggy_unexpected_shape", tool=tool, wanted=key, keys=sorted(data)[:20])
        raise SwiggyShape(
            f"I couldn't read Swiggy's answer to {tool} (no {key!r} in it). "
            'Run `make probe c="food biryani"` to see what it sent.'
        )

    async def addresses(self, near: tuple[float, float] | None = None) -> list[dict]:
        """Saved addresses in Swiggy's order (first page, up to 10). With `near`,
        Swiggy may put the ones close to that spot first; it never says where
        an address is, so this is its ranking, not a distance we measure."""
        args = {"latitude": near[0], "longitude": near[1]} if near else {}
        data = await self._call("get_addresses", args)
        return [
            {
                "id": a["id"],
                "tag": a.get("addressTag") or a.get("annotation") or "Saved address",
                "area": a.get("area") or "",
            }
            for a in self._expect("get_addresses", data, "addresses")
            if a.get("id")
        ]

    async def restaurants(self, query: str, address_id: str) -> list[dict]:
        """Swiggy's own ranking, open restaurants only."""
        data = await self._call("search_restaurants", {"query": query, "addressId": address_id})
        return [
            {
                "id": r["id"],
                "name": r.get("name", "A restaurant"),
                "eta": r.get("deliveryTimeMinutes"),
            }
            for r in self._expect("search_restaurants", data, "restaurants")
            if r.get("availabilityStatus", "OPEN") == "OPEN" and r.get("id")
        ]

    async def menu(self, restaurant_id: str, address_id: str, dishes: list[str]) -> list[dict]:
        """The restaurant's menu, plus a targeted search for each dish asked for.

        Swiggy's full menu can come back as categories without every item (it
        pages), so searching for what people asked for is what makes sure those
        items are in front of the planner.
        """
        found: dict[str, dict] = {}

        def add(item: dict) -> None:
            item_id = item.get("menu_item_id") or item.get("id")
            if not item_id or item_id in found:
                return
            found[item_id] = {
                "id": item_id,
                "name": item.get("name", "Item"),
                "price": item.get("price"),
                "veg": bool(item.get("isVeg", item.get("is_veg", False))),
                "category": item.get("category"),
                "in_stock": item.get("inStock", item.get("in_stock", True)) is not False,
                "has_options": bool(item.get("hasVariants") or item.get("hasAddons")),
            }

        args = {"restaurantId": restaurant_id, "addressId": address_id}
        data = await self._call("get_restaurant_menu", args)
        for category in data.get("categories", []):
            for item in category.get("items", []):
                add(item)
        for dish in dishes[:5]:
            query = {
                "query": dish,
                "addressId": address_id,
                "restaurantIdOfAddedItem": restaurant_id,
            }
            for item in (await self._call("search_menu", query)).get("items", []):
                if item.get("restaurant_id", restaurant_id) == restaurant_id:
                    add(item)
        return list(found.values())

    async def set_cart(
        self, restaurant_id: str, restaurant_name: str, items: list[dict], address_id: str
    ) -> dict:
        return await self._call(
            "update_food_cart",
            {
                "restaurantId": restaurant_id,
                "restaurantName": restaurant_name,
                "addressId": address_id,
                "cartItems": [{"menu_item_id": i["id"], "quantity": i["quantity"]} for i in items],
            },
        )

    async def cart(self, address_id: str, restaurant_name: str) -> dict:
        return await self._call(
            "get_food_cart", {"addressId": address_id, "restaurantName": restaurant_name}
        )

    async def place(self, address_id: str, payment: str, note: str | None) -> dict:
        args: dict[str, Any] = {"addressId": address_id, "paymentMethod": payment}
        if note:
            args["noteToRestaurant"] = note
        return await self._call("place_food_order", args)

    async def payment_status(self, paas_id: str, order_id: str, address_id: str) -> dict:
        return await self._call(
            "check_payment_status",
            {"paasId": paas_id, "orderId": order_id, "addressId": address_id},
        )


def bill(cart: dict) -> dict:
    """The numbers for the card, straight from Swiggy's cart. Integer rupees as
    Swiggy sends them; nothing here is computed by a model."""
    pricing = cart.get("pricing") or {}
    return {
        "item_total": pricing.get("item_total"),
        "delivery": pricing.get("delivery_charge"),
        "taxes": pricing.get("taxes_and_charges"),
        "to_pay": pricing.get("to_pay"),
    }


def cart_items(cart: dict) -> list[dict]:
    return [
        {
            "id": i.get("menu_item_id"),
            "name": i.get("name", "Item"),
            "quantity": int(i.get("quantity", 1)),
            "price": i.get("final_price"),
            "total": i.get("total"),
            "veg": bool(i.get("is_veg", False)),
        }
        for i in cart.get("items", [])
    ]

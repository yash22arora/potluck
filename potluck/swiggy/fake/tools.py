"""The fake's tools.

Names, parameters and response fields follow Swiggy's reference docs
(mcp.swiggy.com/builders/docs/reference/...), checked Dec 2026. Where the docs
leave something out — the fields inside a food cart item, for one — the choice
here is a guess, marked as such, until `make probe c="snapshot"` records the
real schemas and the contract test says whether the guess was right.

Checked against the live schemas (`make probe c="snapshot"`) on Dec 6, 2026.

Not faked yet (add when a phase needs them): food coupons, address
create/delete, report_error, get_food_delivery_status, Instamart clear_cart,
gift packs and "your go-to items", Dineout paid-deal carts and payments.

Each handler takes the world and the arguments and returns the `data` part of
Swiggy's `{success, data, message}` envelope, or raises `ToolError`.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

from potluck.swiggy.fake.world import (
    ADDRESSES,
    DINEOUT,
    IST,
    PRODUCTS,
    RESTAURANTS,
    SLOT_TIMES,
    World,
)


class ToolError(Exception):
    """What Swiggy reports as `{"success": false, "error": {"message"}}`."""


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    schema: dict
    handler: Callable[[World, dict], tuple[dict, str]]


# --- schema helpers --------------------------------------------------------

_STR = {"type": "string"}
_NUM = {"type": "number"}
_BOOL = {"type": "boolean"}
_LOCATION = {"addressId": _STR, "latitude": _NUM, "longitude": _NUM}


def _schema(properties: dict, required: tuple[str, ...] = ()) -> dict:
    return {"type": "object", "properties": properties, "required": list(required)}


def _located(properties: dict, required: tuple[str, ...] = ()) -> dict:
    """Food's rule, from the real schemas: an addressId, or latitude and longitude."""
    return {
        **_schema({**_LOCATION, **properties}, required),
        "anyOf": [{"required": ["addressId"]}, {"required": ["latitude", "longitude"]}],
    }


_PAGE = {"page": _NUM, "pageSize": _NUM}
_CART_ITEM = {
    "type": "object",
    "properties": {
        "menu_item_id": _STR,
        "quantity": _NUM,
        "variants": {"type": "array", "items": {"type": "object"}},
        "variantsV2": {"type": "array", "items": {"type": "object"}},
        "addons": {"type": "array", "items": {"type": "object"}},
    },
    "required": ["menu_item_id", "quantity"],
}
_PAYMENT_STATUS = {
    "paasId": _STR,
    "orderId": _STR,
    "addressId": _STR,
    "cartId": _STR,
    "lat": _NUM,
    "lng": _NUM,
    "finalize": _BOOL,
}
_CONFIRM = {
    "orderId": _STR,
    "transactionId": _STR,
    "paasId": _STR,
    "addressId": _STR,
    "cartId": _STR,
    "lat": _NUM,
    "lng": _NUM,
}


def _need_location(args: dict) -> None:
    if not args.get("addressId") and not (
        args.get("latitude") is not None and args.get("longitude") is not None
    ):
        raise ToolError("Pass an addressId from get_addresses, or latitude and longitude.")


def _address(address_id: str) -> dict:
    for address in ADDRESSES:
        if address["id"] == address_id:
            return address
    raise ToolError(f"Address {address_id} was not found in your saved addresses.")


def _matches(query: str, *fields: str) -> bool:
    q = query.strip().lower()
    return any(q in f.lower() for f in fields)


# --- shared: addresses -----------------------------------------------------


def get_addresses(world: World, args: dict) -> tuple[dict, str]:
    # Like the real one, it declines to pick for you, and a location hint puts
    # nearby addresses first (the real one does this for eligible accounts).
    addresses = list(ADDRESSES)
    if args.get("latitude") is not None and args.get("longitude") is not None:
        here = (args["latitude"], args["longitude"])
        addresses.sort(key=lambda a: _distance_km(here, (a["latitude"], a["longitude"])))
    return (
        {
            "addresses": [
                {
                    "id": a["id"],
                    "addressTag": a["annotation"],
                    "addressCategory": a["category"],
                    "area": a["area"],
                    "city": a["city"],
                }
                for a in addresses
            ],
            "resolution": {
                "needsUserClarification": True,
                "candidateAddressIds": [a["id"] for a in addresses],
            },
        },
        f"Found {len(ADDRESSES)} saved addresses. Ask the user which one to use.",
    )


def _distance_km(a: tuple[float, float], b: tuple[float, float]) -> float:
    lat1, lng1, lat2, lng2 = map(math.radians, (*a, *b))
    h = (
        math.sin((lat2 - lat1) / 2) ** 2
        + math.cos(lat1) * math.cos(lat2) * math.sin((lng2 - lng1) / 2) ** 2
    )
    return 2 * 6371 * math.asin(math.sqrt(h))


# --- food ------------------------------------------------------------------


def _restaurant(restaurant_id: str) -> dict:
    for r in RESTAURANTS:
        if r["id"] == restaurant_id:
            return r
    raise ToolError(f"Restaurant {restaurant_id} was not found.")


def _menu_item(restaurant: dict, menu_item_id: str) -> tuple:
    for item in restaurant["menu"]:
        if item[0] == menu_item_id:
            return item
    raise ToolError(f"Menu item {menu_item_id} is not on {restaurant['name']}'s menu.")


def _item_summary(world: World, restaurant: dict, item: tuple) -> dict:
    item_id, name, price, veg, category = item
    return {
        "menu_item_id": item_id,
        "name": name,
        "price": price,
        "isVeg": veg,
        "category": category,
        "inStock": item_id not in world.out_of_stock_ids,
        "restaurant_id": restaurant["id"],
        "restaurant_name": restaurant["name"],
        "hasVariants": False,
        "hasAddons": False,
    }


def search_restaurants(world: World, args: dict) -> tuple[dict, str]:
    _need_location(args)
    query = args.get("query", "")
    if not query.strip():
        raise ToolError("query cannot be empty.")
    found = [
        r
        for r in RESTAURANTS
        if _matches(query, r["name"], *r["cuisines"])
        or any(_matches(query, item[1]) for item in r["menu"])
    ]
    dishes = [
        {
            "id": item[0],
            "name": item[1],
            "price": item[2],
            "isVeg": item[3],
            "category": item[4],
            "inStock": item[0] not in world.out_of_stock_ids,
            "restaurantId": r["id"],
            "restaurantName": r["name"],
            "deliveryTimeMinutes": r["deliveryTimeMinutes"],
        }
        for r in RESTAURANTS
        for item in r["menu"]
        if _matches(query, item[1])
    ]
    restaurants = [{k: v for k, v in r.items() if k != "menu"} for r in found]
    return (
        {
            "restaurants": restaurants,
            "dishes": dishes,
            "query": query,
            "totalRestaurants": len(restaurants),
            "hasMore": False,
            "nextOffset": None,
        },
        f"Found {len(restaurants)} restaurants for '{query}'.",
    )


def search_menu(world: World, args: dict) -> tuple[dict, str]:
    _need_location(args)
    query = args.get("query", "")
    if not query.strip():
        raise ToolError("query cannot be empty.")
    only = args.get("restaurantIdOfAddedItem")
    veg_only = args.get("vegFilter") == 1
    items = [
        _item_summary(world, r, item)
        for r in RESTAURANTS
        if not only or r["id"] == only
        for item in r["menu"]
        if _matches(query, item[1], item[4]) and (item[3] or not veg_only)
    ]
    return (
        {"items": items, "query": query, "totalItems": len(items), "hasMore": False},
        f"Found {len(items)} dishes.",
    )


def get_restaurant_menu(world: World, args: dict) -> tuple[dict, str]:
    _need_location(args)
    restaurant = _restaurant(args.get("restaurantId", ""))
    categories: dict[str, list] = {}
    for item in restaurant["menu"]:
        categories.setdefault(item[4], []).append(_item_summary(world, restaurant, item))
    return (
        {
            "restaurant": {k: v for k, v in restaurant.items() if k != "menu"},
            "categories": [{"name": name, "items": items} for name, items in categories.items()],
        },
        f"{restaurant['name']} has {len(restaurant['menu'])} items.",
    )


def _food_pricing(items: list[dict]) -> dict:
    item_total = sum(i["total"] for i in items)
    delivery = 0 if item_total >= 499 else 40
    taxes = round(item_total * 0.05)
    return {
        "item_total": item_total,
        "delivery_charge": delivery,
        "delivery_charge_strikeoff": 40 if delivery == 0 else None,
        "taxes_and_charges": taxes,
        "to_pay": item_total + delivery + taxes,
    }


def update_food_cart(world: World, args: dict) -> tuple[dict, str]:
    restaurant = _restaurant(args.get("restaurantId", ""))
    if restaurant["availabilityStatus"] != "OPEN":
        raise ToolError(
            f"{restaurant['name']} is not accepting orders right now. "
            f"{restaurant.get('nextOpenTime', '')}".strip()
        )
    items = []
    # Guess: the docs don't define cartItems' fields; menu_item_id + quantity
    # mirrors what get_food_cart returns. The snapshot will say.
    for entry in args.get("cartItems") or []:
        item_id = entry.get("menu_item_id") or entry.get("menuItemId") or entry.get("id")
        quantity = int(entry.get("quantity", 1))
        if quantity <= 0:
            continue
        item_id_, name, price, veg, _ = _menu_item(restaurant, item_id)
        if item_id_ in world.out_of_stock_ids:
            raise ToolError(f"{name} is out of stock at {restaurant['name']} right now.")
        items.append(
            {
                "menu_item_id": item_id_,
                "name": name,
                "quantity": quantity,
                "is_veg": veg,
                "subtotal": price * quantity,
                "total": price * quantity,
                "final_price": price,
                "in_stock": True,
                "variants": [],
                "addons": [],
                "valid_addons": [],
            }
        )
    world.food_cart = {
        "cart_id": world.next_id("FC"),
        "result": "UPDATED",
        "restaurant": {
            "id": restaurant["id"],
            "name": restaurant["name"],
            "area": restaurant["areaName"],
            "deliverySubtitle": f"{restaurant['deliveryTimeMinutes']} mins",
        },
        "items": items,
        "item_count": sum(i["quantity"] for i in items),
        "pricing": _food_pricing(items),
        "offers": {"coupon_applied": None, "coupon_discount": 0, "free_delivery_applied": False},
        "addressId": args.get("addressId"),
    }
    return world.food_cart, "Cart updated. Call get_food_cart to show it."


def get_food_cart(world: World, args: dict) -> tuple[dict, str]:
    if not world.food_cart or not world.food_cart["items"]:
        return {"items": [], "item_count": 0, "cartAbsent": True}, "Your food cart is empty."
    return (
        world.food_cart,
        f"{world.food_cart['item_count']} items from {world.food_cart['restaurant']['name']}.",
    )


def flush_food_cart(world: World, args: dict) -> tuple[dict, str]:
    world.food_cart = None
    return {"result": "FLUSHED"}, "Cart cleared."


def get_payment_options(world: World, args: dict) -> tuple[dict, str]:
    upi = [
        {"id": "gpay", "displayName": "Google Pay", "enabled": True},
        {"id": "phonepe", "displayName": "PhonePe", "enabled": True},
    ]
    return (
        {
            "platforms": {
                "mobile": {"methods": upi},
                "desktop": {"methods": [{"id": "PayWithQR", "displayName": "Scan QR"}]},
            },
            "cod": {"id": "Cash", "displayName": "Cash on delivery", "enabled": True},
            "allMethods": [*upi, {"id": "Cash", "displayName": "Cash on delivery"}],
            "addressId": args.get("addressId"),
        },
        "Ask the user how they want to pay.",
    )


PAYMENT_METHODS = ("UPI", "Cash")


def _check_order_allowed(world: World, args: dict) -> str:
    """What place_food_order and checkout both do before anything else.

    Real Swiggy has no cart-value limit; it refuses an order that isn't
    permitted for the account, with a reason. And for UPI-eligible users (which
    the fake assumes) a missing payment method is rejected, never defaulted.
    """
    method = args.get("paymentMethod")
    if not method:
        raise ToolError(
            "paymentMethod is required. Call get_payment_options and ask the user "
            'how they want to pay; pass "UPI" (with intentApp) or "Cash".'
        )
    if method not in PAYMENT_METHODS:
        raise ToolError(f"Unsupported payment method {method!r}.")
    if world.order_refusal:
        raise ToolError(world.order_refusal)
    return method


def _upi_pending(order: dict, args: dict) -> dict:
    order.update(
        status="PENDING_PAYMENT",
        normalizedStatus="pending",
        paasId=f"paas_{order['orderId']}",
        paymentStatus="PENDING",
    )
    return {
        "paasId": order["paasId"],
        "transactionId": f"txn_{order['orderId']}",
        "upiIntentUrl": f"upi://pay?tr={order['orderId']}",
        "isQrFlow": bool(args.get("generateUPIQR")),
        "pollingIntervalInMs": 3000,
        "maxTimeToPollForInMs": 300000,
    }


PENDING_MESSAGE = (
    "Payment pending. The order is NOT placed until payment succeeds; "
    "check_payment_status confirms it once it does."
)


def place_food_order(world: World, args: dict) -> tuple[dict, str]:
    cart = world.food_cart
    if not cart or not cart["items"]:
        raise ToolError("Your cart is empty. Add items with update_food_cart first.")
    address = _address(args.get("addressId", ""))
    method = _check_order_allowed(world, args)
    order = {
        "orderId": world.next_id("FO"),
        "cartId": f"cart_{world.next_id('C')}",
        "restaurantName": cart["restaurant"]["name"],
        "restaurantAddress": cart["restaurant"]["area"],
        "items": [
            {"name": i["name"], "quantity": i["quantity"], "total": i["total"]}
            for i in cart["items"]
        ],
        "totalAmount": cart["pricing"]["to_pay"],
        "estimatedDelivery": "35-40 mins",
        "deliveryAddress": address["annotation"],
        "addressId": address["id"],
        "paymentMethod": method,
        "placedAt": world.now().isoformat(),
        "noteToRestaurant": args.get("noteToRestaurant"),
    }
    world.food_orders.append(order)
    world.food_cart = None

    if method == "UPI":
        payment = _upi_pending(order, args)
        keys = ("orderId", "cartId", "status", "normalizedStatus", "paymentMethod", "addressId")
        return {**{k: order[k] for k in keys}, **payment}, PENDING_MESSAGE

    order.update(status="CONFIRMED", normalizedStatus="success")
    keys = (
        "orderId",
        "status",
        "normalizedStatus",
        "items",
        "restaurantName",
        "restaurantAddress",
        "totalAmount",
        "estimatedDelivery",
        "deliveryAddress",
    )
    return (
        {k: order[k] for k in keys},
        f"Swiggy order placed successfully with {order['restaurantName']}. Pay on the "
        "Swiggy app any time before it arrives, or on delivery.",
    )


# --- UPI, shared by Food and Instamart ------------------------------------
#
# Real Swiggy: check_payment_status (by paasId) settles a final status itself:
# SUCCESS places the order, FAILED fails it, PENDING changes nothing.
# confirm_order is the fallback, and fired while still pending it means the
# wait ran out: the order is failed. Status after a UPI order lands is PLACED.

SETTLED = ("PLACED", "PAYMENT_FAILED")


def _payment_now(world: World) -> str:
    return {"succeeds": "SUCCESS", "pending": "PENDING", "fails": "FAILED"}[world.upi]


def _settle(order: dict, status: str) -> None:
    order["paymentStatus"] = status
    if status == "SUCCESS":
        order.update(status="PLACED", normalizedStatus="success")
    elif status == "FAILED":
        order.update(status="PAYMENT_FAILED", normalizedStatus="failed")


def _payment_tools(orders: Callable[[World], list[dict]], needs: str):
    def find(world: World, field_name: str, value: str) -> dict:
        for order in orders(world):
            if order.get(field_name) == value:
                return order
        raise ToolError(f"No order with {field_name} {value}.")

    def check_payment_status(world: World, args: dict) -> tuple[dict, str]:
        order = find(world, "paasId", args["paasId"])
        if order["status"] in SETTLED or order["status"] == "CONFIRMED":
            data = {"orderId": order["orderId"], "paymentStatus": order["paymentStatus"]}
            return {**data, "settled": False, "alreadySettled": True}, "Already settled."
        status = _payment_now(world)
        _settle(order, status)
        data = {
            "orderId": order["orderId"],
            "paymentStatus": status,
            "orderStatus": order["status"],
            "settled": status != "PENDING",
        }
        message = {
            "SUCCESS": "Payment succeeded and the order is confirmed. Do not call confirm_order.",
            "PENDING": "Payment is still processing. It will update automatically.",
            "FAILED": "Payment failed. Do not call confirm_order; offer to pay again.",
        }[status]
        return data, message

    def confirm_order(world: World, args: dict) -> tuple[dict, str]:
        if not args.get(needs):
            raise ToolError(f"{needs} is required to confirm this order.")
        order = find(world, "orderId", args["orderId"])
        if order["status"] == "PLACED":
            return {"orderId": order["orderId"], "status": "PLACED"}, "Already confirmed."
        if order["status"] == "PAYMENT_FAILED":
            raise ToolError("Payment failed for this order; start a fresh payment.")
        status = _payment_now(world)
        if status == "PENDING":
            # Fired at the end of the wait: the backend gives up on it.
            order.update(status="PAYMENT_FAILED", normalizedStatus="failed")
            order["paymentStatus"] = "TIMED_OUT"
            raise ToolError("Payment timed out - retry?")
        _settle(order, status)
        if status == "FAILED":
            raise ToolError("Payment failed for this order; start a fresh payment.")
        data = {"orderId": order["orderId"], "status": "PLACED"}
        return data, f"Order {order['orderId']} placed."

    return check_payment_status, confirm_order


food_check_payment, food_confirm = _payment_tools(lambda w: w.food_orders, "addressId")
instamart_check_payment, instamart_confirm = _payment_tools(lambda w: w.instamart_orders, "paasId")


def _food_order(world: World, order_id: str) -> dict:
    for order in world.food_orders:
        if order["orderId"] == order_id:
            return order
    raise ToolError(f"Order {order_id} was not found.")


def _food_stage(world: World, order: dict) -> str:
    if order["status"] not in ("CONFIRMED", "PLACED"):
        return order["status"]
    minutes = (world.now() - datetime.fromisoformat(order["placedAt"])).total_seconds() / 60
    return "PREPARING" if minutes < 15 else "OUT_FOR_DELIVERY" if minutes < 35 else "DELIVERED"


def _food_active(world: World, order: dict) -> bool:
    return _food_stage(world, order) not in ("DELIVERED", "PAYMENT_FAILED")


def get_food_orders(world: World, args: dict) -> tuple[dict, str]:
    count = min(int(args.get("orderCount") or 5), 15)
    found = [
        o
        for o in reversed(world.food_orders)
        if not args.get("activeOnly") or _food_active(world, o)
    ][:count]
    keys = ("orderId", "status", "restaurantName", "totalAmount", "placedAt", "items")
    orders = [{k: o.get(k) for k in keys} for o in found]
    return {"orders": orders, "count": len(orders)}, f"{len(orders)} recent orders."


def get_food_order_details(world: World, args: dict) -> tuple[dict, str]:
    return dict(_food_order(world, args["orderId"])), "Order details."


def track_food_order(world: World, args: dict) -> tuple[dict, str]:
    if args.get("orderId"):
        orders = [_food_order(world, args["orderId"])]
    else:
        orders = [o for o in world.food_orders if _food_active(world, o)]
    tracked = [
        {
            "orderId": o["orderId"],
            "status": _food_stage(world, o),
            "trackUrl": f"https://www.swiggy.com/track-order/{o['orderId']}",
        }
        for o in orders
    ]
    return {"orders": tracked}, f"{len(tracked)} order(s) tracked."


# --- instamart ---------------------------------------------------------------


def _variant(spin_id: str) -> tuple[str, tuple, tuple]:
    for product_id, (brand, name, variants) in PRODUCTS.items():
        for variant in variants:
            if f"spin_{variant[0]}" == spin_id:
                return product_id, (brand, name), variant
    raise ToolError(f"Item {spin_id} was not found. Search for it first.")


def _variant_view(world: World, brand: str, name: str, variant: tuple) -> dict:
    key, qty, mrp, offer = variant
    return {
        "spinId": f"spin_{key}",
        "skuId": f"sku_{key}",
        "quantityDescription": qty,
        "displayName": f"{brand} {name}",
        "brandName": brand,
        "price": {"mrp": mrp, "offerPrice": offer},
        "isInStockAndAvailable": f"sku_{key}" not in world.out_of_stock_ids
        and f"spin_{key}" not in world.out_of_stock_ids,
        "maxQuantity": 5,
    }


def search_products(world: World, args: dict) -> tuple[dict, str]:
    query = args.get("query", "")
    if not query.strip():
        raise ToolError("query cannot be empty.")
    _need_location(args)
    if args.get("addressId"):
        _address(args["addressId"])
    products = []
    for product_id, (brand, name, variants) in PRODUCTS.items():
        if not _matches(query, brand, name):
            continue
        views = [_variant_view(world, brand, name, v) for v in variants]
        in_stock = any(v["isInStockAndAvailable"] for v in views)
        products.append(
            {
                "displayName": f"{brand} {name}",
                "brand": brand,
                "inStock": in_stock,
                "isAvail": in_stock,
                "productId": product_id,
                "parentProductId": product_id,
                "variations": views,
            }
        )
    return (
        {"products": products, "nextOffset": "0"},
        f"Found {len(products)} products. Ask the user which variant they want.",
    )


def _instamart_cart_view(world: World) -> dict:
    items = []
    for entry in world.instamart_cart:
        product_id, (brand, name), variant = _variant(entry["spinId"])
        view = _variant_view(world, brand, name, variant)
        items.append(
            {
                "spinId": view["spinId"],
                "skuId": view["skuId"],
                "productId": product_id,
                "itemName": f"{brand} {name}",
                "itemVariant": view["quantityDescription"],
                "quantity": entry["quantity"],
                "isInStockAndAvailable": view["isInStockAndAvailable"],
                "mrp": view["price"]["mrp"] * entry["quantity"],
                "discountedFinalPrice": view["price"]["offerPrice"] * entry["quantity"],
                "maxQuantity": view["maxQuantity"],
            }
        )
    item_total = sum(i["discountedFinalPrice"] for i in items if i["isInStockAndAvailable"])
    delivery = 0 if item_total >= 199 or not items else 30
    handling = 5 if items else 0
    to_pay = item_total + delivery + handling
    address = _address(world.instamart_address) if world.instamart_address else None
    return {
        "selectedAddress": world.instamart_address,
        "selectedAddressDetails": None
        if address is None
        else {"id": address["id"], "annotation": address["annotation"], "area": address["area"]},
        "cartTotalAmount": to_pay,
        "items": items,
        "billBreakdown": {
            "lineItems": [
                {"label": "Item total", "value": item_total},
                {"label": "Delivery fee", "value": delivery},
                {"label": "Handling fee", "value": handling},
            ],
            "toPay": {"label": "To pay", "value": to_pay},
        },
        "cartAbsent": not items,
        "availablePaymentMethods": ["UPI", "Cash", "SwiggyPay"],
    }


def update_cart(world: World, args: dict) -> tuple[dict, str]:
    if args.get("selectedAddressId"):
        world.instamart_address = _address(args["selectedAddressId"])["id"]
    elif args.get("latitude") is None and not world.instamart_address:
        raise ToolError("Pass selectedAddressId from get_addresses.")
    removed, reduced, cart = [], [], []
    for entry in args.get("items") or []:
        spin_id = entry.get("spinId") or f"spin_{(entry.get('skuId') or '')[4:]}"
        quantity = int(entry.get("quantity", 1))
        if quantity <= 0:
            continue
        product_id, (brand, name), variant = _variant(spin_id)
        view = _variant_view(world, brand, name, variant)
        if not view["isInStockAndAvailable"]:
            removed.append(
                {"spinId": spin_id, "itemName": view["displayName"], "quantity": quantity}
            )
            continue
        if quantity > view["maxQuantity"]:
            reduced.append(
                {
                    "spinId": spin_id,
                    "itemName": view["displayName"],
                    "requestedQuantity": quantity,
                    "cappedQuantity": view["maxQuantity"],
                    "reason": "MAX_QUANTITY",
                }
            )
            quantity = view["maxQuantity"]
        cart.append({"spinId": spin_id, "quantity": quantity})
    # The real tool replaces the whole cart with what it is given.
    world.instamart_cart = cart
    data = _instamart_cart_view(world)
    if removed:
        data["removedOutOfStockItems"] = removed
    if reduced:
        data["reducedQuantityItems"] = reduced
    message = "Cart updated."
    if removed:
        message += f" {len(removed)} item(s) were out of stock and left out."
    return data, message


def get_cart(world: World, args: dict) -> tuple[dict, str]:
    data = _instamart_cart_view(world)
    return data, "Your cart is empty." if data["cartAbsent"] else f"{len(data['items'])} items."


def checkout(world: World, args: dict) -> tuple[dict, str]:
    address = _address(args.get("addressId", ""))
    view = _instamart_cart_view(world)
    if view["cartAbsent"]:
        raise ToolError("Your cart is empty.")
    method = _check_order_allowed(world, args)
    signature = sorted((i["spinId"], i["quantity"]) for i in view["items"])
    recent = world.now() - timedelta(minutes=15)
    for order in reversed(world.instamart_orders):
        placed = datetime.fromisoformat(order["placedAt"])
        if order["signature"] == signature and placed > recent and not args.get("confirmDuplicate"):
            raise ToolError(
                f"This looks like a duplicate of order {order['orderId']} placed a few minutes "
                "ago. If the user really wants a second order, retry with confirmDuplicate=true."
            )
    order = {
        "orderId": world.next_id("IM"),
        "status": "CONFIRMED",
        "paymentMethod": method,
        "cartTotal": view["cartTotalAmount"],
        "addressId": address["id"],
        "deliveryAddress": address["area"],
        "deliveryLabel": address["annotation"],
        "placedAt": world.now().isoformat(),
        "signature": signature,
        "items": [{"itemName": i["itemName"], "quantity": i["quantity"]} for i in view["items"]],
    }
    world.instamart_orders.append(order)
    world.instamart_cart = []
    keys = (
        "orderId",
        "status",
        "paymentMethod",
        "cartTotal",
        "addressId",
        "deliveryAddress",
        "deliveryLabel",
    )
    if method == "UPI":
        payment = _upi_pending(order, args)
        return {**{k: order[k] for k in keys}, **payment}, PENDING_MESSAGE
    data = {k: order[k] for k in keys}
    return data, f"Order {order['orderId']} placed. Arriving in about 12 minutes."


def _instamart_order(world: World, order_id: str) -> dict:
    for order in world.instamart_orders:
        if order["orderId"] == order_id:
            return order
    raise ToolError(f"Order {order_id} was not found.")


def _instamart_stage(world: World, order: dict) -> str:
    if order["status"] not in ("CONFIRMED", "PLACED"):
        return order["status"]
    minutes = (world.now() - datetime.fromisoformat(order["placedAt"])).total_seconds() / 60
    return "PACKING" if minutes < 5 else "OUT_FOR_DELIVERY" if minutes < 12 else "DELIVERED"


def get_orders(world: World, args: dict) -> tuple[dict, str]:
    active = args.get("activeOnly")
    found = [
        o
        for o in reversed(world.instamart_orders)
        if not active or _instamart_stage(world, o) not in ("DELIVERED", "PAYMENT_FAILED")
    ][: int(args.get("count") or 10)]
    keys = ("orderId", "status", "cartTotal", "placedAt", "items")
    orders = [{k: o[k] for k in keys} for o in found]
    return {"orders": orders, "count": len(orders)}, f"{len(orders)} recent orders."


def track_order(world: World, args: dict) -> tuple[dict, str]:
    order = _instamart_order(world, args["orderId"])
    stage = _instamart_stage(world, order)
    return {"orderId": order["orderId"], "status": stage}, f"Order is {stage.lower()}."


# --- dineout -----------------------------------------------------------------


def _dineout(restaurant_id: str) -> dict:
    for r in DINEOUT:
        if r["id"] == restaurant_id:
            return r
    raise ToolError(f"Restaurant {restaurant_id} was not found on Dineout.")


def _slot_id(restaurant_id: str, day: date, hhmm: str) -> int:
    index = [r["id"] for r in DINEOUT].index(restaurant_id)
    return int(f"{index + 1}{day:%m%d}{hhmm.replace(':', '')}")


def _epoch_ist(day: date, hour: int, minute: int) -> int:
    """A local time in India as a Unix timestamp, like Swiggy's reservationTime."""
    return int((datetime(day.year, day.month, day.day, hour, minute, tzinfo=UTC) - IST).timestamp())


def search_restaurants_dineout(world: World, args: dict) -> tuple[dict, str]:
    query = args.get("query", "")
    if not query.strip():
        raise ToolError("query cannot be empty.")
    found = [
        {k: v for k, v in r.items() if k not in ("latitude", "longitude")}
        for r in DINEOUT
        if _matches(query, r["name"], r["locality"], *r["cuisine"])
    ]
    limit = int(args.get("limit") or 10)
    return (
        {
            "restaurants": found[:limit],
            "latitude": args.get("latitude"),
            "longitude": args.get("longitude"),
            "total": len(found),
            "offset": 0,
        },
        f"Found {len(found)} restaurants for '{query}'.",
    )


def get_restaurant_details(world: World, args: dict) -> tuple[dict, str]:
    restaurant = _dineout(args.get("restaurantId", ""))
    return (
        {**restaurant, "timings": "12 PM to 11:30 PM", "avgRating": restaurant["rating"]["value"]},
        restaurant["name"],
    )


def get_available_slots(world: World, args: dict) -> tuple[dict, str]:
    restaurant = _dineout(args.get("restaurantId", ""))
    raw = str(args.get("date", ""))
    try:
        start = (
            date.fromisoformat(raw)
            if "-" in raw
            else (datetime.fromtimestamp(int(raw), UTC) + IST).date()
        )
    except ValueError as exc:
        raise ToolError("date must be YYYY-MM-DD or an epoch timestamp.") from exc
    slots = []
    for offset in range(7):
        day = start + timedelta(days=offset)
        for hhmm in SLOT_TIMES:
            slot_id = _slot_id(restaurant["id"], day, hhmm)
            taken = slot_id in world.taken_slots
            slots.append(
                {
                    "slotId": slot_id,
                    "displayTime": datetime.strptime(hhmm, "%H:%M").strftime("%-I:%M %p"),
                    "reservationTime": _epoch_ist(day, *map(int, hhmm.split(":"))),
                    "slotGroupName": "Dinner",
                    "dateStr": day.isoformat(),
                    "availableInventory": 0 if taken else 5,
                    "isFree": True,
                    "deals": [
                        {
                            "itemId": f"{restaurant['id']}_t_free",
                            "ticketId": "t_free",
                            "slotId": slot_id,
                            "title": "Table reservation",
                            "isFree": True,
                            "soldOut": taken,
                        }
                    ],
                }
            )
    return (
        {
            "slots": slots,
            "restaurantId": restaurant["id"],
            "restaurantName": restaurant["name"],
            "date": start.isoformat(),
            "latitude": args.get("latitude"),
            "longitude": args.get("longitude"),
        },
        "Show the user the times and wait for them to pick one.",
    )


def book_table(world: World, args: dict) -> tuple[dict, str]:
    restaurant = _dineout(args.get("restaurantId", ""))
    guests = int(args.get("guestCount", 0))
    if not 1 <= guests <= 20:
        raise ToolError("guestCount must be between 1 and 20.")
    slot_id = int(args.get("slotId", 0))
    if slot_id in world.taken_slots:
        raise ToolError("This slot is no longer available. Fetch slots again and pick another.")
    if args.get("paymentMethod") == "UPI":
        raise ToolError("Paid deals are not supported by the fake yet; book the free table.")
    reservation = datetime.fromtimestamp(int(args.get("reservationTime", 0)), UTC) + IST
    booking = {
        "orderId": world.next_id("DO"),
        "isDineout": True,
        "restaurantName": restaurant["name"],
        "restaurantLocation": restaurant["locality"],
        "reservationDate": reservation.date().isoformat(),
        "reservationTime": reservation.strftime("%-I:%M %p"),
        "guestCount": guests,
        "status": "CONFIRMED",
        "slotId": slot_id,
    }
    world.bookings.append(booking)
    return {k: v for k, v in booking.items() if k != "slotId"}, (
        f"Table for {guests} booked at {restaurant['name']}."
    )


def get_booking_status(world: World, args: dict) -> tuple[dict, str]:
    for booking in world.bookings:
        if booking["orderId"] == args.get("orderId"):
            return {k: v for k, v in booking.items() if k != "slotId"}, booking["status"]
    raise ToolError(f"Booking {args.get('orderId')} was not found.")


# --- the registry ------------------------------------------------------------

ADDRESSES_TOOL = Tool(
    "get_addresses",
    "Get the user's saved delivery addresses. Ask the user which one to use.",
    _schema(
        {
            "explicitAddressId": _STR,
            "selectedAddressId": _STR,
            "latitude": _NUM,
            "longitude": _NUM,
            **_PAGE,
        }
    ),
    get_addresses,
)
PAYMENT_OPTIONS_TOOL = Tool(
    "get_payment_options",
    "Live payment methods for the current cart.",
    _schema({"cartAmount": _NUM, "addressId": _STR}),
    get_payment_options,
)

FOOD: list[Tool] = [
    ADDRESSES_TOOL,
    Tool(
        "search_restaurants",
        "Search restaurants for delivery by name, cuisine or dish.",
        _located({"query": _STR, "offset": _NUM}, ("query",)),
        search_restaurants,
    ),
    Tool(
        "search_menu",
        "Search dishes across restaurants, or within one.",
        _located(
            {
                "query": _STR,
                "restaurantIdOfAddedItem": _STR,
                "vegFilter": {"type": "number", "enum": [0, 1]},
                "offset": _NUM,
            },
            ("query",),
        ),
        search_menu,
    ),
    Tool(
        "get_restaurant_menu",
        "Get a restaurant's full menu.",
        _located({"restaurantId": _STR, **_PAGE}, ("restaurantId",)),
        get_restaurant_menu,
    ),
    Tool(
        "update_food_cart",
        "Replace the food cart with these items from one restaurant.",
        _located(
            {
                "restaurantId": _STR,
                "restaurantName": _STR,
                "cartItems": {"type": "array", "items": _CART_ITEM},
                "cutleryOptIn": _BOOL,
            },
            ("restaurantId", "cartItems"),
        ),
        update_food_cart,
    ),
    Tool(
        "get_food_cart",
        "Get the current food cart and bill.",
        _schema({"addressId": _STR, "restaurantName": _STR}, ("addressId",)),
        get_food_cart,
    ),
    Tool("flush_food_cart", "Empty the food cart.", _schema({}), flush_food_cart),
    PAYMENT_OPTIONS_TOOL,
    Tool(
        "place_food_order",
        "Place the food order. Get explicit user confirmation first.",
        _schema(
            {
                "addressId": _STR,
                "paymentMethod": _STR,
                "intentApp": _STR,
                "generateUPIQR": _BOOL,
                "noteToRestaurant": _STR,
            },
            ("addressId",),
        ),
        place_food_order,
    ),
    Tool(
        "check_payment_status",
        "Check a UPI payment; a final status settles the order.",
        _schema(_PAYMENT_STATUS, ("paasId",)),
        food_check_payment,
    ),
    Tool(
        "confirm_order",
        "Confirm a UPI order when check_payment_status asks you to.",
        _schema(_CONFIRM, ("orderId",)),
        food_confirm,
    ),
    Tool(
        "get_food_orders",
        "Food order history across all addresses, newest first.",
        _schema({"addressId": _STR, "activeOnly": _BOOL, "orderCount": _NUM}, ("addressId",)),
        get_food_orders,
    ),
    Tool(
        "get_food_order_details",
        "One food order.",
        _schema({"orderId": _STR}, ("orderId",)),
        get_food_order_details,
    ),
    Tool(
        "track_food_order",
        "Where a food order is; every active order if no orderId.",
        _schema({"orderId": _STR}),
        track_food_order,
    ),
]

INSTAMART: list[Tool] = [
    ADDRESSES_TOOL,
    Tool(
        "search_products",
        "Search Instamart products. Ask which variant before adding.",
        _schema({**_LOCATION, "query": _STR, "offset": _NUM}, ("query",)),
        search_products,
    ),
    Tool(
        "update_cart",
        "Replace the Instamart cart with these items.",
        _schema(
            {
                "selectedAddressId": _STR,
                "latitude": _NUM,
                "longitude": _NUM,
                "items": {"type": "array", "items": {"type": "object"}},
            },
            ("items",),
        ),
        update_cart,
    ),
    Tool("get_cart", "The Instamart cart and bill.", _schema({}), get_cart),
    PAYMENT_OPTIONS_TOOL,
    Tool(
        "checkout",
        "Place and confirm the Instamart order. Get explicit user confirmation first.",
        _schema(
            {
                "addressId": _STR,
                "paymentMethod": _STR,
                "intentApp": _STR,
                "generateUPIQR": _BOOL,
                "confirmDuplicate": _BOOL,
            },
            ("addressId",),
        ),
        checkout,
    ),
    Tool(
        "check_payment_status",
        "Check a UPI payment; a final status settles the order.",
        _schema(_PAYMENT_STATUS, ("paasId",)),
        instamart_check_payment,
    ),
    Tool(
        "confirm_order",
        "Confirm a UPI order when check_payment_status asks you to.",
        _schema(_CONFIRM, ("orderId",)),
        instamart_confirm,
    ),
    Tool(
        "get_orders",
        "Instamart orders from the last 15 days.",
        _schema({"count": _NUM, "orderType": _STR, "activeOnly": _BOOL, "cursor": _STR}),
        get_orders,
    ),
    Tool(
        "track_order",
        "Where an Instamart order is.",
        _schema({"orderId": _STR, "lat": _NUM, "lng": _NUM}, ("orderId", "lat", "lng")),
        track_order,
    ),
]

DINEOUT_TOOLS: list[Tool] = [
    Tool(
        "search_restaurants_dineout",
        "Search restaurants to book a table at.",
        _schema(
            {
                "query": _STR,
                "entityType": _STR,
                "latitude": _NUM,
                "longitude": _NUM,
                "limit": _NUM,
                "filters": {"type": "array", "items": _STR},
                "sortKey": _STR,
                "offset": _NUM,
            },
            ("query", "latitude", "longitude"),
        ),
        search_restaurants_dineout,
    ),
    Tool(
        "get_restaurant_details",
        "Details of one Dineout restaurant.",
        _schema(
            {"restaurantId": _STR, "latitude": _NUM, "longitude": _NUM},
            ("restaurantId", "latitude", "longitude"),
        ),
        get_restaurant_details,
    ),
    Tool(
        "get_available_slots",
        "Bookable slots for 7 days from a date.",
        _schema(
            {"restaurantId": _STR, "date": _STR, "latitude": _NUM, "longitude": _NUM},
            ("restaurantId", "date", "latitude", "longitude"),
        ),
        get_available_slots,
    ),
    Tool(
        "book_table",
        "Book a table. Get explicit user confirmation first.",
        _schema(
            {
                "restaurantId": _STR,
                "slotId": _NUM,
                "itemId": _STR,
                "reservationTime": _NUM,
                "guestCount": _NUM,
                "latitude": _NUM,
                "longitude": _NUM,
                "paymentMethod": {"type": "string", "enum": ["Cash", "UPI"]},
                "cartKey": _STR,
                "intentApp": _STR,
                "generateUPIQR": _BOOL,
                "tidOverride": _STR,
            },
            (
                "restaurantId",
                "slotId",
                "itemId",
                "reservationTime",
                "guestCount",
                "latitude",
                "longitude",
            ),
        ),
        book_table,
    ),
    Tool(
        "get_booking_status",
        "Status of a booking.",
        _schema({"orderId": _STR}, ("orderId",)),
        get_booking_status,
    ),
]

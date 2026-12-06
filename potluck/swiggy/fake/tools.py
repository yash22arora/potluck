"""The fake's tools.

Names, parameters and response fields follow Swiggy's reference docs
(mcp.swiggy.com/builders/docs/reference/...), checked Dec 2026. Where the docs
leave something out — the fields inside a food cart item, for one — the choice
here is a guess, marked as such, until `make probe c="snapshot"` records the
real schemas and the contract test says whether the guess was right.

Not faked yet (add when a phase needs them): food coupons, address
create/delete, report_error, Instamart coupons and "your go-to items",
Dineout paid-deal carts and cancellation.

Each handler takes the world and the arguments and returns the `data` part of
Swiggy's `{success, data, message}` envelope, or raises `ToolError`.
"""

from __future__ import annotations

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
    # Like the real one, it declines to pick for you.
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
                for a in ADDRESSES
            ],
            "resolution": {
                "needsUserClarification": True,
                "candidateAddressIds": [a["id"] for a in ADDRESSES],
            },
        },
        f"Found {len(ADDRESSES)} saved addresses. Ask the user which one to use.",
    )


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
            "allMethods": [
                {"id": "UPI", "displayName": "UPI", "enabled": True},
                {"id": "Cash", "displayName": "Cash on delivery", "enabled": True},
                {"id": "SwiggyPay", "displayName": "Swiggy Money", "enabled": True},
            ],
            "upiMethods": upi,
            "paymentAmount": (world.food_cart or {}).get("pricing", {}).get("to_pay"),
        },
        "Ask the user how they want to pay.",
    )


def place_food_order(world: World, args: dict) -> tuple[dict, str]:
    cart = world.food_cart
    if not cart or not cart["items"]:
        raise ToolError("Your cart is empty. Add items with update_food_cart first.")
    address = _address(args.get("addressId", ""))
    total = cart["pricing"]["to_pay"]
    if total > world.order_limit_inr:
        raise ToolError(
            f"Orders above ₹{world.order_limit_inr} can't be placed here. "
            "Please use the Swiggy app to place this order; your cart has been saved."
        )
    method = args.get("paymentMethod") or "Cash"
    order = {
        "orderId": world.next_id("FO"),
        "restaurantName": cart["restaurant"]["name"],
        "restaurantAddress": cart["restaurant"]["area"],
        "items": [
            {"name": i["name"], "quantity": i["quantity"], "total": i["total"]}
            for i in cart["items"]
        ],
        "totalAmount": total,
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
        order.update(status="PENDING_PAYMENT", normalizedStatus="pending", payment_checks=0)
        return (
            {
                **{
                    k: order[k]
                    for k in ("orderId", "status", "normalizedStatus", "paymentMethod", "addressId")
                },
                "transactionId": f"txn_{order['orderId']}",
                "paasId": f"paas_{order['orderId']}",
                "upiIntentUrl": f"upi://pay?tr={order['orderId']}",
                "bridgeUrl": f"https://fake.swiggy/pay/{order['orderId']}",
                "isQrFlow": bool(args.get("generateUPIQR")),
                "pollingIntervalInMs": 3000,
                "maxTimeToPollForInMs": 300000,
            },
            "Payment pending. The order is NOT placed until payment succeeds "
            "and confirm_order runs.",
        )

    order.update(status="CONFIRMED", normalizedStatus="success")
    return (
        {
            k: order[k]
            for k in (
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
        },
        f"Order {order['orderId']} placed with {order['restaurantName']}.",
    )


def _food_order(world: World, order_id: str) -> dict:
    for order in world.food_orders:
        if order["orderId"] == order_id:
            return order
    raise ToolError(f"Order {order_id} was not found.")


def check_payment_status(world: World, args: dict) -> tuple[dict, str]:
    order = _food_order(world, args.get("orderId", ""))
    if order["status"] != "PENDING_PAYMENT":
        return {"orderId": order["orderId"], "paymentStatus": "SUCCESS"}, "Payment complete."
    order["payment_checks"] = order.get("payment_checks", 0) + 1
    status = {"succeeds": "SUCCESS", "pending": "PENDING", "fails": "FAILED"}[world.upi]
    if status == "FAILED":
        order.update(status="PAYMENT_FAILED", normalizedStatus="failed")
    order["paymentStatus"] = status
    return {"orderId": order["orderId"], "paymentStatus": status}, f"Payment {status.lower()}."


def confirm_order(world: World, args: dict) -> tuple[dict, str]:
    order = _food_order(world, args.get("orderId", ""))
    if order["status"] == "CONFIRMED":
        return {"orderId": order["orderId"], "status": "CONFIRMED"}, "Already confirmed."
    if order.get("paymentStatus") != "SUCCESS":
        raise ToolError("Payment has not succeeded yet. Check payment status before confirming.")
    order.update(status="CONFIRMED", normalizedStatus="success")
    return (
        {"orderId": order["orderId"], "status": "CONFIRMED", "totalAmount": order["totalAmount"]},
        f"Order {order['orderId']} confirmed.",
    )


def get_food_orders(world: World, args: dict) -> tuple[dict, str]:
    orders = [
        {
            k: o.get(k)
            for k in ("orderId", "status", "restaurantName", "totalAmount", "placedAt", "items")
        }
        for o in reversed(world.food_orders)
    ]
    return {"orders": orders, "count": len(orders)}, f"{len(orders)} recent orders."


def get_food_order_details(world: World, args: dict) -> tuple[dict, str]:
    order = _food_order(world, args.get("orderId", ""))
    return {k: v for k, v in order.items() if k != "payment_checks"}, "Order details."


def track_food_order(world: World, args: dict) -> tuple[dict, str]:
    order = _food_order(world, args.get("orderId", ""))
    if order["status"] != "CONFIRMED":
        return {"orderId": order["orderId"], "status": order["status"]}, "Not confirmed yet."
    minutes = (world.now() - datetime.fromisoformat(order["placedAt"])).total_seconds() / 60
    stage = "PREPARING" if minutes < 15 else "OUT_FOR_DELIVERY" if minutes < 35 else "DELIVERED"
    return {
        "orderId": order["orderId"],
        "status": stage,
    }, f"Order is {stage.replace('_', ' ').lower()}."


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
    total = view["cartTotalAmount"]
    if total > world.order_limit_inr:
        raise ToolError(
            "Checkout is not allowed for this cart value here. Please use the Swiggy "
            "Instamart app; your cart is saved and will sync."
        )
    signature = sorted((i["spinId"], i["quantity"]) for i in view["items"])
    recent = world.now() - timedelta(minutes=15)
    for order in reversed(world.instamart_orders):
        placed = datetime.fromisoformat(order["placedAt"])
        if order["signature"] == signature and placed > recent and not args.get("confirmDuplicate"):
            raise ToolError(
                f"This looks like a duplicate of order {order['orderId']} placed a few minutes "
                "ago. If the user really wants a second order, retry with confirmDuplicate=true."
            )
    method = args.get("paymentMethod") or "Cash"
    order = {
        "orderId": world.next_id("IM"),
        "status": "CONFIRMED",
        "paymentMethod": method,
        "cartTotal": total,
        "addressId": address["id"],
        "deliveryAddress": address["area"],
        "deliveryLabel": address["annotation"],
        "placedAt": world.now().isoformat(),
        "signature": signature,
        "items": [{"itemName": i["itemName"], "quantity": i["quantity"]} for i in view["items"]],
    }
    if method == "UPI":
        order["status"] = "PENDING_PAYMENT"
    world.instamart_orders.append(order)
    world.instamart_cart = []
    data = {
        k: order[k]
        for k in (
            "orderId",
            "status",
            "paymentMethod",
            "cartTotal",
            "addressId",
            "deliveryAddress",
            "deliveryLabel",
        )
    }
    if method == "UPI":
        data.update(
            transactionId=f"txn_{order['orderId']}",
            upiIntentUrl=f"upi://pay?tr={order['orderId']}",
            pollingIntervalInMs=3000,
            maxTimeToPollForInMs=300000,
            isQrFlow=False,
        )
        return data, "Payment pending; the order is not placed until it succeeds."
    return data, f"Order {order['orderId']} placed. Arriving in about 12 minutes."


def _instamart_order(world: World, order_id: str) -> dict:
    for order in world.instamart_orders:
        if order["orderId"] == order_id:
            return order
    raise ToolError(f"Order {order_id} was not found.")


def get_orders(world: World, args: dict) -> tuple[dict, str]:
    orders = [
        {k: o[k] for k in ("orderId", "status", "cartTotal", "placedAt", "items")}
        for o in reversed(world.instamart_orders)
    ]
    return {"orders": orders, "count": len(orders)}, f"{len(orders)} recent orders."


def get_order_details(world: World, args: dict) -> tuple[dict, str]:
    order = _instamart_order(world, args.get("orderId", ""))
    return {k: v for k, v in order.items() if k != "signature"}, "Order details."


def track_order(world: World, args: dict) -> tuple[dict, str]:
    order = _instamart_order(world, args.get("orderId", ""))
    minutes = (world.now() - datetime.fromisoformat(order["placedAt"])).total_seconds() / 60
    stage = "PACKING" if minutes < 5 else "OUT_FOR_DELIVERY" if minutes < 12 else "DELIVERED"
    return {
        "orderId": order["orderId"],
        "status": stage,
    }, f"Order is {stage.replace('_', ' ').lower()}."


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
    _schema({}),
    get_addresses,
)

FOOD: list[Tool] = [
    ADDRESSES_TOOL,
    Tool(
        "search_restaurants",
        "Search restaurants for delivery by name, cuisine or dish.",
        _schema({**_LOCATION, "query": _STR, "offset": _NUM}, ("query",)),
        search_restaurants,
    ),
    Tool(
        "search_menu",
        "Search dishes across restaurants, or within one.",
        _schema(
            {
                **_LOCATION,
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
        _schema({**_LOCATION, "restaurantId": _STR}, ("restaurantId",)),
        get_restaurant_menu,
    ),
    Tool(
        "update_food_cart",
        "Replace the food cart with these items from one restaurant.",
        _schema(
            {
                **_LOCATION,
                "restaurantId": _STR,
                "restaurantName": _STR,
                "cartItems": {"type": "array", "items": {"type": "object"}},
                "cutleryOptIn": _BOOL,
            },
            ("restaurantId", "cartItems"),
        ),
        update_food_cart,
    ),
    Tool("get_food_cart", "Get the current food cart and bill.", _schema({}), get_food_cart),
    Tool("flush_food_cart", "Empty the food cart.", _schema({}), flush_food_cart),
    Tool(
        "get_payment_options",
        "Payment methods for the current cart.",
        _schema({}),
        get_payment_options,
    ),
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
        "Poll a UPI payment.",
        _schema({"orderId": _STR}, ("orderId",)),
        check_payment_status,
    ),
    Tool(
        "confirm_order",
        "Confirm an order after its UPI payment succeeded.",
        _schema({"orderId": _STR}, ("orderId",)),
        confirm_order,
    ),
    Tool("get_food_orders", "Recent food orders.", _schema({}), get_food_orders),
    Tool(
        "get_food_order_details",
        "One food order.",
        _schema({"orderId": _STR}, ("orderId",)),
        get_food_order_details,
    ),
    Tool(
        "track_food_order",
        "Where a food order is.",
        _schema({"orderId": _STR}, ("orderId",)),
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
    Tool("get_orders", "Recent Instamart orders.", _schema({}), get_orders),
    Tool(
        "get_order_details",
        "One Instamart order.",
        _schema({"orderId": _STR}, ("orderId",)),
        get_order_details,
    ),
    Tool(
        "track_order",
        "Where an Instamart order is.",
        _schema({"orderId": _STR}, ("orderId",)),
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
        _schema({"restaurantId": _STR, "latitude": _NUM, "longitude": _NUM}, ("restaurantId",)),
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

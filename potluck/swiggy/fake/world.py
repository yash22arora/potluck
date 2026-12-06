"""The fake Swiggy's state, and the switches that break it on purpose.

One `World` per process, shared by all three surfaces — like the real thing,
where one Swiggy account owns the carts and orders. Everything is seeded and
deterministic: the same calls in the same order give the same answers, so a
test or a prompt experiment can be re-run and compared.

Money is whole rupees here, as Swiggy's own responses use numbers of rupees.
"""

from __future__ import annotations

import itertools
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

FAILURE_KINDS = ("timeout", "timeout_after_success", "server_error", "token_expired")
UPI_MODES = ("succeeds", "pending", "fails")


class FakeTimeout(TimeoutError):
    """Raised to the caller in place of a reply that never came."""


# --- the seeded catalogue --------------------------------------------------

ADDRESSES = [
    {
        "id": "addr_fake_home",
        "annotation": "Home",
        "category": "Home",
        "area": "Koramangala 5th Block",
        "city": "Bengaluru",
        "latitude": 12.9352,
        "longitude": 77.6245,
    },
    {
        "id": "addr_fake_work",
        "annotation": "Work",
        "category": "Work",
        "area": "Bellandur",
        "city": "Bengaluru",
        "latitude": 12.9257,
        "longitude": 77.6766,
    },
    {
        "id": "addr_fake_friend",
        "annotation": "Friend's place",
        "category": "Other",
        "area": "Indiranagar",
        "city": "Bengaluru",
        "latitude": 12.9719,
        "longitude": 77.6412,
    },
]

RESTAURANTS = [
    {
        "id": "r_biryani_bros",
        "name": "Biryani Bros",
        "cuisines": ["Biryani", "Mughlai"],
        "areaName": "Koramangala",
        "avgRating": 4.3,
        "totalRatings": "10K+",
        "deliveryTimeMinutes": 35,
        "costForTwo": "₹500 for two",
        "availabilityStatus": "OPEN",
        "menu": [
            ("m_chicken_biryani", "Chicken Dum Biryani", 320, False, "Biryani"),
            ("m_veg_biryani", "Veg Dum Biryani", 260, True, "Biryani"),
            ("m_family_pack", "Chicken Biryani Family Pack (serves 4)", 899, False, "Biryani"),
            ("m_raita", "Burani Raita", 40, True, "Sides"),
            ("m_double_ka_meetha", "Double Ka Meetha", 120, True, "Desserts"),
        ],
    },
    {
        "id": "r_dosa_corner",
        "name": "Dosa Corner",
        "cuisines": ["South Indian"],
        "areaName": "Koramangala",
        "avgRating": 4.5,
        "totalRatings": "5K+",
        "deliveryTimeMinutes": 25,
        "costForTwo": "₹250 for two",
        "availabilityStatus": "OPEN",
        "menu": [
            ("m_masala_dosa", "Masala Dosa", 110, True, "Dosas"),
            ("m_onion_uttapam", "Onion Uttapam", 120, True, "Dosas"),
            ("m_idli_vada", "Idli Vada Combo", 90, True, "Breakfast"),
            ("m_filter_coffee", "Filter Coffee", 50, True, "Beverages"),
        ],
    },
    {
        "id": "r_green_bowl",
        "name": "Green Bowl",
        "cuisines": ["Salads", "Healthy Food"],
        "areaName": "HSR Layout",
        "avgRating": 4.1,
        "totalRatings": "1K+",
        "deliveryTimeMinutes": 30,
        "costForTwo": "₹600 for two",
        "availabilityStatus": "OPEN",
        "menu": [
            ("m_quinoa_bowl", "Quinoa Power Bowl", 280, True, "Bowls"),
            ("m_paneer_wrap", "Tandoori Paneer Wrap", 220, True, "Wraps"),
            ("m_chicken_salad", "Grilled Chicken Salad", 300, False, "Salads"),
        ],
    },
    {
        "id": "r_midnight_momos",
        "name": "Midnight Momos",
        "cuisines": ["Tibetan", "Chinese"],
        "areaName": "Koramangala",
        "avgRating": 4.2,
        "totalRatings": "2K+",
        "deliveryTimeMinutes": 40,
        "costForTwo": "₹300 for two",
        "availabilityStatus": "CLOSED",
        "nextOpenTime": "Opens at 7 PM",
        "menu": [
            ("m_veg_momos", "Veg Steamed Momos", 140, True, "Momos"),
            ("m_chicken_momos", "Chicken Steamed Momos", 170, False, "Momos"),
        ],
    },
]

# productId → (brand, name, [(variant key, quantity description, mrp, offer price)])
PRODUCTS = {
    "p_milk": (
        "Dairy Fresh",
        "Toned Milk",
        [("milk_500ml", "500 ml", 30, 29), ("milk_1l", "1 L", 58, 56)],
    ),
    "p_eggs": (
        "Farm Basket",
        "Brown Eggs",
        [("eggs_6", "6 pieces", 54, 48), ("eggs_12", "12 pieces", 104, 92)],
    ),
    "p_bread": ("Daily Bake", "Whole Wheat Bread", [("bread_400g", "400 g", 50, 45)]),
    "p_curd": ("Dairy Fresh", "Set Curd", [("curd_400g", "400 g", 38, 35)]),
    "p_paneer": ("Dairy Fresh", "Malai Paneer", [("paneer_200g", "200 g", 99, 90)]),
    "p_onion": ("Fresh", "Onion", [("onion_1kg", "1 kg", 48, 40)]),
    "p_tomato": ("Fresh", "Tomato Hybrid", [("tomato_500g", "500 g", 36, 30)]),
    "p_rice": ("Golden Grain", "Sona Masoori Rice", [("rice_5kg", "5 kg", 480, 420)]),
    "p_toor_dal": ("Golden Grain", "Toor Dal", [("dal_1kg", "1 kg", 199, 180)]),
    "p_noodles": ("Quick Bite", "Masala Instant Noodles", [("noodles_4", "4 x 70 g", 60, 56)]),
}

DINEOUT = [
    {
        "id": "d_terrace_table",
        "name": "The Terrace Table",
        "cuisine": ["North Indian", "Continental"],
        "locality": "Indiranagar",
        "area": "Indiranagar",
        "rating": {"value": "4.4", "count": "2.1K"},
        "costForTwo": "₹1,600 for two",
        "latitude": 12.9719,
        "longitude": 77.6412,
    },
    {
        "id": "d_coastal_curry",
        "name": "Coastal Curry House",
        "cuisine": ["Seafood", "Mangalorean"],
        "locality": "Koramangala",
        "area": "Koramangala",
        "rating": {"value": "4.3", "count": "980"},
        "costForTwo": "₹1,200 for two",
        "latitude": 12.9352,
        "longitude": 77.6245,
    },
    {
        "id": "d_brew_bites",
        "name": "Brew & Bites",
        "cuisine": ["Pub Food", "Asian"],
        "locality": "HSR Layout",
        "area": "HSR Layout",
        "rating": {"value": "4.0", "count": "3.4K"},
        "costForTwo": "₹1,400 for two",
        "latitude": 12.9116,
        "longitude": 77.6389,
    },
]

SLOT_TIMES = ("19:00", "19:30", "20:00", "20:30", "21:00", "21:30")
IST = timedelta(hours=5, minutes=30)


# --- state -----------------------------------------------------------------


@dataclass
class Failure:
    kind: str
    remaining: int | None  # None = every time


@dataclass
class World:
    # Switches.
    upi: str = "succeeds"
    # Swiggy refuses an order "not permitted for this account" with a reason.
    # There is no cart-value ceiling (the docs say so); this is the refusal.
    order_refusal: str | None = None
    out_of_stock_ids: set[str] = field(default_factory=set)
    taken_slots: set[int] = field(default_factory=set)
    failures: dict[str, Failure] = field(default_factory=dict)

    # State.
    food_cart: dict | None = None
    instamart_cart: list[dict] = field(default_factory=list)
    instamart_address: str | None = None
    food_orders: list[dict] = field(default_factory=list)
    instamart_orders: list[dict] = field(default_factory=list)
    bookings: list[dict] = field(default_factory=list)
    calls: list[tuple[str, str, dict]] = field(default_factory=list)  # (surface, tool, args)
    _ids: itertools.count = field(default_factory=lambda: itertools.count(1001))
    clock: datetime | None = None  # pin for tests; None = real time

    # --- the switches ------------------------------------------------------

    def out_of_stock(self, *ids: str) -> World:
        self.out_of_stock_ids.update(ids)
        return self

    def slot_taken(self, *slot_ids: int) -> World:
        self.taken_slots.update(slot_ids)
        return self

    def fail(self, tool: str, kind: str, times: int | None = 1) -> World:
        if kind not in FAILURE_KINDS:
            raise ValueError(f"kind must be one of {FAILURE_KINDS}")
        self.failures[tool] = Failure(kind, times)
        return self

    def refuse_orders(self, reason: str | None) -> World:
        """Make place_food_order and checkout fail with `reason`; None clears it."""
        self.order_refusal = reason
        return self

    def take_failure(self, tool: str) -> str | None:
        """The failure to apply to this call of `tool`, if any, used up as it goes."""
        failure = self.failures.get(tool)
        if failure is None:
            return None
        if failure.remaining is not None:
            failure.remaining -= 1
            if failure.remaining <= 0:
                del self.failures[tool]
        return failure.kind

    def reset(self) -> None:
        fresh = World()
        self.__dict__.update(fresh.__dict__)

    # --- helpers for the tools ---------------------------------------------

    def now(self) -> datetime:
        return self.clock or datetime.now(UTC)

    def next_id(self, prefix: str) -> str:
        return f"{prefix}-{next(self._ids)}"

    def describe(self) -> dict:
        """What /fake-swiggy/state shows: switches and a summary of state."""
        return {
            "upi": self.upi,
            "order_refusal": self.order_refusal,
            "out_of_stock": sorted(self.out_of_stock_ids),
            "taken_slots": sorted(self.taken_slots),
            "failures": {
                tool: {"kind": f.kind, "remaining": f.remaining}
                for tool, f in sorted(self.failures.items())
            },
            "food_cart_items": len((self.food_cart or {}).get("items", [])),
            "instamart_cart_items": len(self.instamart_cart),
            "food_orders": [{k: o[k] for k in ("orderId", "status")} for o in self.food_orders],
            "instamart_orders": [
                {k: o[k] for k in ("orderId", "status")} for o in self.instamart_orders
            ],
            "bookings": [{k: b[k] for k in ("orderId", "status")} for b in self.bookings],
            "calls": len(self.calls),
        }


_world = World()


def world() -> World:
    """The process's fake Swiggy. Tests call `world().reset()` first."""
    return _world

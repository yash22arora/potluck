"""A fake Swiggy you control.

Three real MCP servers — Food, Instamart, Dineout — running in this process
and spoken to over the MCP protocol through an in-memory transport. With
`DRY_RUN=true`, `SwiggyClient` talks to these instead of mcp.swiggy.com, so
every Swiggy call is free, offline, deterministic and cannot spend money.

    world.py      the state: a seeded catalogue, carts, orders, bookings,
                  and the switches that make things go wrong on demand
    tools.py      the tools, with the parameter and response field names
                  from Swiggy's reference docs
    server.py     MCP servers built from tools.py, plus the client session
    snapshot/     real tool schemas recorded from your account by
                  `make probe c="snapshot"`; when present, the fake serves
                  them and tests/test_fake_swiggy.py checks the fake against
                  them

The switches, all on `world()`:

    out_of_stock("m_raita", "sku_milk_1l")   items that can't be bought
    upi = "pending" | "succeeds" | "fails"   how UPI payments behave
    slot_taken(slot_id)                      a Dineout slot that fills up
    fail(tool, kind, times=1)                kind is one of:
        "timeout"                 the call never arrives; nothing happened
        "timeout_after_success"   it worked, but the caller sees a timeout
        "server_error"            Swiggy answers with an error result
        "token_expired"           the session is refused (401)
    refuse_orders(reason)                    place_food_order / checkout refuse
    reset()                                  back to the seeded start

The second timeout is the one that matters most: an order that was placed
but whose confirmation never arrived. Phase 7's deduplication exists for it.
"""

from potluck.swiggy.fake.server import session
from potluck.swiggy.fake.world import FAILURE_KINDS, FakeTimeout, World, world

__all__ = ["FAILURE_KINDS", "FakeTimeout", "World", "session", "world"]

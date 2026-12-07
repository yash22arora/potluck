"""Phase 2's "done when": talk to Swiggy with no agent anywhere in sight.

    uv run python -m potluck.scripts.probe status
    uv run python -m potluck.scripts.probe tools instamart
    uv run python -m potluck.scripts.probe schema instamart search_products
    uv run python -m potluck.scripts.probe addresses
    uv run python -m potluck.scripts.probe search milk
    uv run python -m potluck.scripts.probe snapshot

With DRY_RUN=true (the default) every command except `snapshot` talks to the
fake Swiggy in potluck/swiggy/fake — no token, no network. Set DRY_RUN=false in
.env to probe the real servers.

If there is no usable token it prints the URL to open and stops. That is the
whole shape of this project's auth story: a program cannot fix an expired
token, only a human with a browser can.

On the address: most Instamart tools need an `addressId`, and this script takes
it from SWIGGY_DEV_ADDRESS_ID. That variable is a development convenience and
nothing in the agent reads it — the agent asks a human which address, because
Swiggy's own get_addresses response declines to guess. See "Deferred
requirements" in CLAUDE.md.
"""

import asyncio
import json
import sys

from potluck.config import get_settings
from potluck.db.session import dispose_engine, get_sessionmaker
from potluck.logging import configure_logging
from potluck.swiggy import tokens
from potluck.swiggy.client import SwiggyClient, raw_session
from potluck.swiggy.fake.server import SNAPSHOT_DIR
from potluck.swiggy.servers import Surface, all_urls

USAGE = """usage: python -m potluck.scripts.probe <command> [args]

  status                            token state, no network
  tools [surface]                   list a surface's tools
  schema <surface> <tool>           print a tool's JSON input schema
  addresses                         saved addresses, with ids you can copy
  search <query>                    search_products (needs SWIGGY_DEV_ADDRESS_ID)
  food <query>                      search_restaurants + the first open one's menu,
                                    raw, and what Potluck reads from them (same id)
  snapshot                          record the real tool schemas for the fake
                                    (always live, list-only, needs `make auth`)

  surface is one of: food, instamart, dineout   (default: instamart)
"""


def _authorize_hint(account: str) -> str:
    base = get_settings().swiggy_redirect_uri.rsplit("/auth/", 1)[0]
    return f"{base}/auth/swiggy/start?account={account}"


def _payload(result) -> dict | list | str:
    """Unwrap a CallToolResult into whatever the tool actually returned."""
    structured = getattr(result, "structured_content", None)
    if structured:
        return structured
    for block in getattr(result, "content", []) or []:
        text = getattr(block, "text", None)
        if text is None:
            continue
        try:
            return json.loads(text)
        except (ValueError, TypeError):
            return text
    return "(empty result)"


def _render(result) -> str:
    prefix = "  tool reported an error:\n" if getattr(result, "is_error", False) else ""
    payload = _payload(result)
    if isinstance(payload, str):
        return prefix + payload[:4000]
    return prefix + json.dumps(payload, indent=2, default=str)[:4000]


def _print_addresses(payload) -> None:
    """A copyable table. Address lines are personal data, so only the tag shows."""
    if not isinstance(payload, dict):
        print(payload)
        return

    addresses = payload.get("addresses", [])
    print(f"\n  {len(addresses)} saved address(es):\n")
    for address in addresses:
        tag = address.get("addressTag") or "(untagged)"
        category = address.get("addressCategory") or "-"
        print(f"    {tag:<20} {category:<8} {address.get('id', '')}")

    resolution = payload.get("resolution") or {}
    if resolution.get("needsUserClarification"):
        print(
            "\n  Swiggy says needsUserClarification=true — it will not pick one for you,\n"
            "  and neither should the agent. For the probe, copy an id into .env:\n"
            "\n    SWIGGY_DEV_ADDRESS_ID=<id>\n"
        )


async def run(argv: list[str]) -> int:
    configure_logging()
    if not argv:
        print(USAGE)
        return 2

    command, *rest = argv
    settings = get_settings()

    async with get_sessionmaker()() as db:
        if command == "snapshot":
            return await _snapshot(db)

        if command == "status":
            print(
                "mode:",
                {
                    "fake": "fake: talking to the fake Swiggy",
                    "practice": "practice: real Swiggy, nothing that spends money is sent",
                    "live": "LIVE: real Swiggy, orders are real",
                }[settings.swiggy_mode],
            )
            print(json.dumps(await tokens.status(db), indent=2))
            print("\nsurfaces:", json.dumps(all_urls(), indent=2))
            print("dev address id:", settings.swiggy_dev_address_id or "(unset)")
            return 0

        client = SwiggyClient(db)
        try:
            if command == "tools":
                surface = Surface(rest[0]) if rest else Surface.INSTAMART
                for tool in await client.list_tools(surface):
                    print(f"  {tool['name']:<28} {tool['description'][:70]}")
                return 0

            if command == "schema":
                if len(rest) < 2:
                    print(
                        "schema needs a surface and a tool, e.g. `schema instamart search_products`"
                    )
                    return 2
                surface = Surface(rest[0])
                wanted = rest[1]
                for tool in await client.list_tools(surface, include_schema=True):
                    if tool["name"] == wanted:
                        print(json.dumps(tool["input_schema"], indent=2))
                        return 0
                print(f"no tool named {wanted!r} on {surface.value}")
                return 1

            if command == "addresses":
                result = await client.call_tool(Surface.INSTAMART, "get_addresses", {})
                if getattr(result, "is_error", False):
                    print(_render(result))
                    return 1
                _print_addresses(_payload(result))
                return 0

            if command == "food":
                return await _food(client, rest, settings)

            if command == "search":
                if not rest:
                    print("search needs a query, e.g. `search milk`")
                    return 2
                address_id = (
                    "addr_fake_home"
                    if settings.swiggy_mode == "fake"
                    else settings.swiggy_dev_address_id
                )
                if not address_id:
                    print(
                        "\n  search_products needs an addressId.\n"
                        "  Run `make probe c=addresses`, then put one in .env as\n"
                        "  SWIGGY_DEV_ADDRESS_ID, and restart nothing — this script "
                        "reads it fresh.\n"
                    )
                    return 2
                result = await client.call_tool(
                    Surface.INSTAMART,
                    "search_products",
                    {"query": " ".join(rest), "addressId": address_id},
                )
                print(_render(result))
                return 1 if getattr(result, "is_error", False) else 0

            print(USAGE)
            return 2

        except tokens.NeedsAuthorization as exc:
            print(f"\n  Not authorized: {exc}")
            print("  Open this in a browser, then run the command again:\n")
            print(f"    {_authorize_hint(exc.account_key)}\n")
            return 1


async def _food(client, rest, settings) -> int:
    """What real Swiggy returns for a restaurant search, next to what the graph
    makes of it. When the room says it found nothing, or a card looks wrong,
    this shows whether Swiggy's answer or Potluck's reading of it is the cause."""
    from potluck.graph.food import Food, SwiggyRefused

    if not rest:
        print("food needs a query, e.g. `food biryani`")
        return 2
    address_id = (
        "addr_fake_home" if settings.swiggy_mode == "fake" else settings.swiggy_dev_address_id
    )
    if not address_id:
        print("food needs SWIGGY_DEV_ADDRESS_ID in .env (see `make probe c=addresses`).")
        return 2
    query = " ".join(rest)
    raw = await client.call_tool(
        Surface.FOOD, "search_restaurants", {"query": query, "addressId": address_id}
    )
    print("--- search_restaurants, raw (first 3000 chars)")
    print(_render(raw)[:3000])
    food = Food(client)
    try:
        restaurants = await food.restaurants(query, address_id)
    except SwiggyRefused as exc:
        print(f"\n--- Swiggy said no: {exc}")
        return 1
    print(f"\n--- what Potluck reads: {len(restaurants)} open")
    for r in restaurants[:8]:
        print(f"  {r['id']:<14} {r['name']}  (eta {r['eta']})")
    if not restaurants:
        return 1
    menu = await food.menu(restaurants[0]["id"], address_id, [query])
    print(f"\n--- {restaurants[0]['name']}'s menu as Potluck reads it: {len(menu)} items")
    for m in menu[:15]:
        stock = "" if m["in_stock"] else "  (out of stock)"
        print(f"  {m['id']:<14} {m['name']}  ₹{m['price']}{stock}")
    return 0


async def _snapshot(db) -> int:
    """Record every real tool's name, description and input schema.

    Always live, whatever DRY_RUN says: listing tools is read-only and that is
    all this does. The files contain Swiggy's tool definitions and nothing about
    the account, so they are safe to commit.
    """
    try:
        token = await tokens.get_access_token(db)
    except tokens.NeedsAuthorization as exc:
        print(f"\n  Not authorized: {exc}\n  Open this, then run again:\n")
        print(f"    {_authorize_hint(exc.account_key)}\n")
        return 1
    SNAPSHOT_DIR.mkdir(parents=True, exist_ok=True)
    for surface in Surface:
        async with raw_session(surface, token) as session:
            result = await session.list_tools()
        tools = sorted(
            (
                {
                    "name": t.name,
                    "description": (t.description or "").strip(),
                    "input_schema": t.input_schema,
                }
                for t in result.tools
            ),
            key=lambda t: t["name"],
        )
        path = SNAPSHOT_DIR / f"{surface.value}.json"
        path.write_text(json.dumps({"surface": surface.value, "tools": tools}, indent=2) + "\n")
        print(f"  {surface.value:<10} {len(tools):>3} tools → {path}")
    print("\n  Now run `make test`: the contract test compares the fake with these.")
    return 0


async def _main() -> int:
    try:
        return await run(sys.argv[1:])
    finally:
        await dispose_engine()


def main() -> None:
    try:
        code = asyncio.run(_main())
    except KeyboardInterrupt:
        code = 130
    sys.exit(code)


if __name__ == "__main__":
    main()

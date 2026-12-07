"""The day-plan graph's nodes.

    understand ──► need_address ──► build_cart ──► await_answer ──► place_order ──► record
        ▲               │  ▲                          │   ▲               │
        │               ▼  │                          │   │               ▼
        │          ask_address                        │   │         await_payment ◄─┐
        └──────────── text while a card is open ──────┘   │               │          │
                                                          │               ▼          │
                                                          └───────── check_payment ──┘

Three nodes pause the graph with `interrupt()`: `ask_address`, `await_answer`
and `await_payment`. Whatever the room does next (a message, a tap on a card)
resumes the pause with that event, so the graph is the one place that decides
what an event means right now.

Two rules every node here follows:

- **Nothing before an `interrupt()`.** A node that pauses runs again from its
  first line when it resumes, so a node that pauses only pauses. Cards are
  posted by the node before it.
- **Side effects get their own node.** `place_order` calls Swiggy and nothing
  else, so if the process dies we know exactly what might have happened (see
  `agent.day_plan` for what it does about that).
"""

from __future__ import annotations

from datetime import date, timedelta

from langgraph.graph import END
from langgraph.runtime import Runtime
from langgraph.types import Command, interrupt

from potluck.config import get_settings
from potluck.db.models import Group
from potluck.graph.food import Food, SwiggyRefused, SwiggyShape, bill, cart_items
from potluck.graph.planner import Choice, Situation, Understanding
from potluck.graph.state import Deps, Plan
from potluck.logging import get_logger
from potluck.room import clock, service
from potluck.room.permissions import PAYMENT_METHODS
from potluck.swiggy.client import SwiggyClient
from potluck.swiggy.tokens import NeedsAuthorization

log = get_logger(__name__)

ADDRESS_STALE_AFTER = timedelta(days=30)
MAX_ITEMS = 12  # more lines than this on one card is a mistake, not dinner

Ctx = Runtime[Deps]


# --- small helpers -----------------------------------------------------------


async def _say(runtime: Ctx, text: str, **payload) -> None:
    await runtime.context.room.say(text, payload or None)


def _next_card(state: Plan, prefix: str) -> tuple[str, int]:
    """A card id that's unique in the room for the whole evening. Each Swiggy
    mode has its own plan (and its own counter), so the mode is part of the id;
    without it, practice mode's first card was "a1" again, and the page treated
    it as the fake mode's "a1", answered and closed hours earlier."""
    seq = state.get("seq", 0) + 1
    return f"{prefix}{seq}-{get_settings().swiggy_mode}", seq


def _items_line(items: list[dict]) -> str:
    return ", ".join(f"{i['quantity']} x {i['name']}" for i in items)


def _rupees(amount) -> str:
    return f"₹{amount}" if amount is not None else "the total Swiggy shows"


def _proposal_line(proposal: dict) -> str:
    to_pay = proposal["bill"].get("to_pay")
    return f"{proposal['restaurant']['name']}: {_items_line(proposal['items'])}, {_rupees(to_pay)}"


def _food(session) -> Food:
    return Food(SwiggyClient(db=session))


def _is_answer_to(event: dict, card: dict | None, action: str | None = None) -> bool:
    if event.get("kind") != "answer" or not card:
        return False
    payload = event.get("payload") or {}
    return (
        payload.get("card") == card["id"]
        and payload.get("version") == card["version"]
        and (action is None or event.get("action") == action)
    )


def _describe(message, person) -> str | None:
    name = person.display_name if person else "Potluck"
    if message.kind == "text":
        return f"{name}: {message.body}"
    if message.kind == "action":
        tapped = {"in": "I'm in", "skip": "skipping tonight"}.get(message.action, message.action)
        return f"({name} tapped {tapped})"
    if message.kind == "answer":
        return f"({name}: {message.body})"
    if message.kind == "potluck" and message.body:
        return f"Potluck: {message.body}"
    return None


def _headcount(rows) -> int:
    """Who tapped I'm in (and didn't skip after), or failing that, who talked."""
    latest: dict[int, str] = {}
    talkers: set[int] = set()
    for message, person in rows:
        if person is None:
            continue
        if message.kind == "action" and message.action in ("in", "skip"):
            latest[person.id] = message.action
        elif message.kind == "action" or message.kind == "text":
            talkers.add(person.id)
            latest.setdefault(person.id, "in")
    eating = sum(1 for v in latest.values() if v == "in")
    return max(eating or len(talkers), 1)


# --- understand --------------------------------------------------------------


def _status_reply(state: Plan, address_tag: str | None) -> str:
    """ "What's in the cart?" — answered from state, never by a model."""
    status = state.get("status")
    if status == "proposed" and state.get("proposal"):
        proposal = state["proposal"]
        now = (
            f"On the table: {_proposal_line(proposal)}, to {proposal['address']}. "
            "A flatmate can confirm it on the card, or tell me what to change."
        )
    elif status == "awaiting_payment" and state.get("paying"):
        now = f"Waiting on the UPI payment of {_rupees(state['paying'].get('amount'))}."
    elif status == "choosing_address" and state.get("asking"):
        now = "Waiting for a flatmate to pick where food goes, on the card above."
    else:
        now = "Nothing in the cart yet. Tell me what you'd like, like \"let's order biryani\"."
    parts = [now]
    if state.get("orders"):
        parts.append("Ordered tonight: " + "; ".join(state["orders"]) + ".")
    if address_tag and status != "proposed":
        parts.append(f"Delivering to {address_tag}.")
    return " ".join(parts)


async def understand(state: Plan, runtime: Ctx) -> Command:
    """Ask the planner what the newest message wants."""
    event = state["event"]
    status = state.get("status")
    open_proposal = status == "proposed" and state.get("proposal")
    asking = status == "choosing_address" and state.get("asking")
    back = "ask_address" if asking else "await_answer" if open_proposal else END

    if event.get("kind") == "answer":
        # A tap on a card that nothing is waiting for any more.
        await _say(runtime, "That card isn't open any more.")
        return Command(goto=back)
    if event.get("kind") != "text" or not event.get("body"):
        return Command(goto=back)

    async with runtime.context.sessionmaker() as session:
        room_date = date.fromisoformat(state["room_date"])
        rows = await service.tonight(session, state["group_id"], room_date)
        group = await session.get(Group, state["group_id"])
    current_tag = group.delivery_address_tag if group else None
    earlier = [
        line for m, p in rows if m.id != event.get("message_id") and (line := _describe(m, p))
    ]
    if state.get("orders"):
        earlier.append("(Already ordered tonight: " + "; ".join(state["orders"]) + ")")
    headcount = _headcount(rows)
    situation = Situation(
        transcript="\n".join(earlier[-30:]),
        newest=f"{event['person_name']}: {event['body']}",
        headcount=headcount,
        open_proposal=_proposal_line(state["proposal"]) if open_proposal else None,
        address_tags=state.get("address_tags") or [],
        address=current_tag,
    )

    try:
        understood = await runtime.context.planner.understand(situation)
    except Exception:  # noqa: BLE001 — a model failing must not take the room down
        log.exception("planner_understand_failed")
        await _say(runtime, "I couldn't work that out just now. Could you say it again?")
        return Command(goto=back)

    action = understood.action
    log.info("planner_understood", action=action, status=status)

    if action == "ignore":
        return Command(goto=back)
    if action == "status":
        await _say(runtime, _status_reply(state, current_tag))
        return Command(goto=back)
    if action == "not_supported":
        await _say(
            runtime,
            understood.reply
            or "I can only order in for now. Cooking and eating out are coming soon.",
        )
        return Command(goto=back)
    if action == "cancel":
        cards = [c["id"] for c in (state.get("proposal"), state.get("asking")) if c]
        if not cards:
            return Command(goto=END)
        await _say(runtime, "Okay, dropped it. Tell me what you'd like instead.", closes=cards)
        return Command(
            goto=END,
            update={"status": "idle", "proposal": None, "asking": None, "request": None},
        )

    if action == "change_address":
        wanted = (understood.address_tag or "").strip()
        if wanted and current_tag and wanted.casefold() == current_tag.casefold():
            await _say(runtime, f"Already delivering to {current_tag}.")
            return Command(goto=back)
        if asking:
            await _say(runtime, "Pick it on the card above.")
            return Command(goto=back)
        update = {"reask_address": True, "suggest_address": wanted or None}
        if open_proposal:
            update["request"] = {**state["request"], "action": "revise", "wanted": []}
        else:
            update["request"] = None
        return Command(goto="need_address", update=update)

    if action == "revise" and not open_proposal:
        understood = understood.model_copy(update={"action": "propose"})
    request = understood.model_dump()
    request["headcount"] = understood.headcount or headcount
    if understood.action == "revise":
        before = state.get("request") or {}
        for key in ("search", "restaurant", "veg_only", "note_to_restaurant"):
            if not request.get(key) and before.get(key):
                request[key] = before[key]
        if not understood.headcount:
            request["headcount"] = before.get("headcount") or headcount
    if asking:
        # Remember it; the card above has to be answered first.
        await _say(runtime, "Noted. Pick where food goes on the card above, and I'll find it.")
        return Command(goto="ask_address", update={"request": request})
    return Command(goto="need_address", update={"request": request})


# --- address -----------------------------------------------------------------


async def need_address(state: Plan, runtime: Ctx) -> Command:
    """Use the group's address if a flatmate picked it recently; otherwise ask."""
    after = "build_cart" if state.get("request") else END
    async with runtime.context.sessionmaker() as session:
        group = await session.get(Group, state["group_id"])
        fresh = (
            group.delivery_address_id
            and _fits_mode(group.delivery_address_id)
            and group.delivery_address_confirmed_at
            and clock.now() - group.delivery_address_confirmed_at < ADDRESS_STALE_AFTER
        )
        if fresh and not state.get("reask_address"):
            address = {"id": group.delivery_address_id, "tag": group.delivery_address_tag}
            return Command(goto=after, update={"address": address})
        try:
            options = await _food(session).addresses(runtime.context.location)
        except (SwiggyRefused, NeedsAuthorization, TimeoutError) as exc:
            return await _swiggy_trouble(runtime, exc, goto=END)

    if not options:
        await _say(runtime, "This Swiggy account has no saved addresses. Add one in the app first.")
        return Command(goto=END)
    card_id, seq = _next_card(state, "a")
    wanted = (state.get("suggest_address") or "").casefold()
    suggested = next((o["id"] for o in options if wanted and o["tag"].casefold() == wanted), None)
    card = {
        "type": "address",
        "id": card_id,
        "version": 1,
        "options": options,
        "suggested": suggested,
        # Whose spot ranked it, for the card's footnote (never the spot itself).
        "near": state["event"].get("person_name") if runtime.context.location else None,
    }
    if not state.get("reask_address"):
        question = "Where should food go tonight? A flatmate can pick."
    elif suggested:
        question = "Deliver there instead? A flatmate can tap it to confirm."
    else:
        question = (
            "Where should food go instead? These are the addresses saved in Swiggy; "
            "for somewhere new, add it in the Swiggy app first."
        )
    await _say(runtime, question, card=card)
    return Command(
        goto="ask_address",
        update={
            "asking": card,
            "seq": seq,
            "status": "choosing_address",
            "address_tags": [o["tag"] for o in options],
            "suggest_address": None,
        },
    )


async def _resort_addresses(state: Plan, runtime: Ctx, event: dict) -> Command:
    """ "Nearest to me": ask Swiggy again with the tapper's location, and post the
    card's next version in Swiggy's new order. Swiggy never shares where saved
    addresses are, so the ranking is Swiggy's, given that hint."""
    card = state["asking"]
    if not runtime.context.location:
        await _say(runtime, "I didn't get a location from that phone, so the order stays.")
        return Command(goto="ask_address")
    async with runtime.context.sessionmaker() as session:
        try:
            options = await _food(session).addresses(runtime.context.location)
        except (SwiggyRefused, NeedsAuthorization, TimeoutError) as exc:
            return await _swiggy_trouble(runtime, exc, goto="ask_address")
    resorted = {
        **card,
        "version": card["version"] + 1,
        "options": options,
        "near": event["person_name"],
    }
    await _say(
        runtime,
        f"Reordered with Swiggy's ranking for where {event['person_name']} is. "
        "A flatmate can pick.",
        card=resorted,
    )
    return Command(goto="ask_address", update={"asking": resorted})


def _fits_mode(address_id: str) -> bool:
    """A cached address only counts in the mode it was picked in: the fake's ids
    mean nothing to real Swiggy, and the other way round."""
    fake_id = address_id.startswith("addr_fake_")
    return fake_id == (get_settings().swiggy_mode == "fake")


async def ask_address(state: Plan, runtime: Ctx) -> Command:
    event = interrupt({"waiting_for": "address", "card": state["asking"]["id"]})
    card = state["asking"]
    if event.get("kind") == "text":
        return Command(goto="understand", update={"event": event})
    if _is_answer_to(event, card, "locate"):
        return await _resort_addresses(state, runtime, event)
    if not _is_answer_to(event, card, "address"):
        if event.get("kind") == "answer":
            older = (event.get("payload") or {}).get("card") == card["id"]
            await _say(
                runtime,
                "That's an older card. Use the newest one."
                if older
                else "Pick an address first, on the card above.",
            )
        return Command(goto="ask_address")

    chosen = next(
        (o for o in card["options"] if o["id"] == event["payload"].get("address_id")), None
    )
    if chosen is None:
        await _say(runtime, "That isn't one of the saved addresses. Pick one from the card.")
        return Command(goto="ask_address")

    async with runtime.context.sessionmaker() as session:
        group = await session.get(Group, state["group_id"])
        group.delivery_address_id = chosen["id"]
        group.delivery_address_tag = chosen["tag"]
        group.delivery_address_confirmed_at = clock.now()
        await session.commit()

    await _say(
        runtime,
        f"Delivering to {chosen['tag']}, picked by {event['person_name']}.",
        closes=[card["id"]],
    )
    status = "proposed" if state.get("proposal") else "idle"
    return Command(
        goto="build_cart" if state.get("request") else END,
        update={
            "address": {"id": chosen["id"], "tag": chosen["tag"]},
            "asking": None,
            "reask_address": False,
            "status": status,
        },
    )


# --- the cart ----------------------------------------------------------------


def _nothing_open(query: str) -> str:
    line = f"I couldn't find anywhere open for {query} right now. Try another dish or cuisine?"
    if get_settings().swiggy_mode == "fake":
        from potluck.swiggy.fake.world import RESTAURANTS

        kinds = sorted({c.lower() for r in RESTAURANTS for c in r["cuisines"][:1]})
        line += f" (This is the pretend Swiggy, which only has {', '.join(kinds)}.)"
    return line


def _choose_restaurant(results: list[dict], named: str | None) -> dict | None:
    if named:
        wanted = named.casefold()
        for r in results:
            if wanted in r["name"].casefold() or r["name"].casefold() in wanted:
                return r
    return results[0] if results else None


async def build_cart(state: Plan, runtime: Ctx) -> Command:
    """Find a restaurant, let the planner pick from its real menu, and put that
    in Swiggy's cart. The card shows Swiggy's numbers, not the model's."""
    request = Understanding(**{k: v for k, v in state["request"].items() if k != "headcount"})
    headcount = state["request"].get("headcount") or 1
    address = state["address"]
    open_proposal = state.get("proposal") if state.get("status") == "proposed" else None
    give_up = "await_answer" if open_proposal else END

    async with runtime.context.sessionmaker() as session:
        food = _food(session)
        try:
            if request.action == "revise" and open_proposal:
                restaurant = open_proposal["restaurant"]
            else:
                query = (
                    request.search
                    or request.restaurant
                    or (request.wanted[0].dish if request.wanted else None)
                )
                if not query:
                    await _say(runtime, "What should I look for? A dish, a cuisine or a place.")
                    return Command(goto=give_up)
                restaurant = _choose_restaurant(
                    await food.restaurants(query, address["id"]), request.restaurant
                )
                if restaurant is None:
                    await _say(runtime, _nothing_open(query))
                    return Command(goto=give_up)

            dishes = [w.dish for w in request.wanted] or [request.search or ""]
            menu = await food.menu(restaurant["id"], address["id"], [d for d in dishes if d])
            available = [m for m in menu if m["in_stock"] and m["price"] is not None]
            current = open_proposal["items"] if request.action == "revise" and open_proposal else []

            selection = await runtime.context.planner.select(
                Choice(
                    restaurant=restaurant["name"],
                    menu=available,
                    request=request,
                    headcount=headcount,
                    current=current,
                )
            )
            by_id = {m["id"]: m for m in available}
            picked: dict[str, int] = {}
            for pick in selection.items:
                if pick.menu_item_id in by_id:
                    picked[pick.menu_item_id] = picked.get(pick.menu_item_id, 0) + pick.quantity
            if not picked or len(picked) > MAX_ITEMS:
                await _say(
                    runtime,
                    f"I couldn't put a sensible order together from {restaurant['name']}'s menu "
                    "for that. Try naming a dish?",
                )
                return Command(goto=give_up)

            items = [{"id": i, "quantity": q} for i, q in picked.items()]
            await food.set_cart(restaurant["id"], restaurant["name"], items, address["id"])
            cart = await food.cart(address["id"], restaurant["name"])
        except SwiggyShape as exc:
            await _say(runtime, str(exc))
            return Command(goto=give_up)
        except SwiggyRefused as exc:
            await _say(runtime, f"Swiggy said: {exc}")
            return Command(goto=give_up)
        except (NeedsAuthorization, TimeoutError) as exc:
            return await _swiggy_trouble(runtime, exc, goto=give_up)
        except Exception:  # noqa: BLE001
            log.exception("build_cart_failed")
            await _say(runtime, "Something went wrong putting the order together. Try again?")
            return Command(goto=give_up)

    if open_proposal:
        card_id, version, seq = (
            open_proposal["id"],
            open_proposal["version"] + 1,
            state.get("seq", 0),
        )
    else:
        card_id, seq = _next_card(state, "p")
        version = 1
    proposal = {
        "type": "proposal",
        "id": card_id,
        "version": version,
        "restaurant": {
            "id": restaurant["id"],
            "name": restaurant["name"],
            "eta": restaurant.get("eta"),
        },
        "items": cart_items(cart),
        "bill": bill(cart),
        "address": address["tag"],
        "headcount": headcount,
        "note": request.note_to_restaurant,
        "payments": list(PAYMENT_METHODS),
    }
    second = " This would be a second order tonight." if state.get("orders") else ""
    await _say(
        runtime,
        f"{_proposal_line(proposal)}, to {address['tag']}.{second} "
        "A flatmate can confirm, or tell me what to change.",
        card=proposal,
    )
    return Command(
        goto="await_answer",
        update={
            "proposal": proposal,
            "status": "proposed",
            "seq": seq,
            "request": state["request"],
        },
    )


async def await_answer(state: Plan, runtime: Ctx) -> Command:
    proposal = state["proposal"]
    event = interrupt(
        {"waiting_for": "confirm", "card": proposal["id"], "version": proposal["version"]}
    )

    if event.get("kind") == "text":
        return Command(goto="understand", update={"event": event})
    if event.get("kind") != "answer":
        return Command(goto="await_answer")
    if not _is_answer_to(event, proposal):
        await _say(runtime, "That's an older card. Use the newest one.")
        return Command(goto="await_answer")

    if event["action"] == "not_this":
        await _say(
            runtime,
            f"Okay, dropped it ({event['person_name']}). Tell me what you'd like instead.",
            closes=[proposal["id"]],
        )
        return Command(goto=END, update={"status": "idle", "proposal": None})
    if event["action"] == "confirm":
        return Command(
            goto="place_order",
            update={
                "payment": event["payload"]["payment"],
                "confirmed_by": event["person_name"],
            },
        )
    return Command(goto="await_answer")


# --- money ---------------------------------------------------------------------


async def place_order(state: Plan, runtime: Ctx) -> Command:
    """The only node that spends money. One Swiggy call; no retries, ever.

    A timeout here doesn't mean nothing happened: Swiggy's own guidance is to
    never place again after one. Phase 7 checks Swiggy's order history and the
    ledger before and after; until then, the room is told to check the app.
    """
    proposal, address, payment = state["proposal"], state["address"], state["payment"]
    log.info("placing_order", payment=payment, card=proposal["id"], version=proposal["version"])
    async with runtime.context.sessionmaker() as session:
        food = _food(session)
        try:
            placed = await food.place(address["id"], payment, proposal.get("note"))
        except SwiggyRefused as exc:
            await _say(runtime, f"Swiggy didn't take the order: {exc}", closes=[proposal["id"]])
            return Command(goto=END, update={"status": "failed", "proposal": None})
        except TimeoutError:
            await _say(
                runtime,
                "Swiggy didn't answer, so I can't tell whether the order went through. "
                "Check the Swiggy app before ordering again; I won't retry it.",
                closes=[proposal["id"]],
            )
            return Command(goto=END, update={"status": "unknown", "proposal": None})
        except NeedsAuthorization as exc:
            return await _swiggy_trouble(runtime, exc, goto="await_answer")

    if placed.get("practice") or placed.get("status") == "PRACTICE":
        return Command(goto="record", update={"order": {"practice": True, "payment": payment}})

    order = {
        "id": placed.get("orderId"),
        "status": placed.get("status"),
        "total": placed.get("totalAmount", proposal["bill"].get("to_pay")),
        "payment": payment,
        "paas_id": placed.get("paasId"),
        "eta": placed.get("estimatedDelivery"),
    }
    if order["status"] == "PENDING_PAYMENT":
        card_id, seq = _next_card(state, "u")
        card = {
            "type": "payment",
            "id": card_id,
            "version": 1,
            "order": order["id"],
            "amount": proposal["bill"].get("to_pay"),
            "upi_url": placed.get("upiIntentUrl"),
            "qr": bool(placed.get("isQrFlow")),
        }
        await _say(
            runtime,
            f"Pay {_rupees(card['amount'])} in your UPI app, {state.get('confirmed_by')}. "
            "The order isn't placed until the payment goes through.",
            card=card,
            closes=[proposal["id"]],
        )
        return Command(
            goto="await_payment",
            update={"order": order, "paying": card, "seq": seq, "status": "awaiting_payment"},
        )
    return Command(goto="record", update={"order": order})


async def await_payment(state: Plan, runtime: Ctx) -> Command:
    event = interrupt({"waiting_for": "payment", "card": state["paying"]["id"]})
    if _is_answer_to(event, state["paying"], "paid"):
        return Command(goto="check_payment")
    if event.get("kind") == "answer":
        await _say(runtime, "Finish the UPI payment first, then tap I've paid.")
    return Command(goto="await_payment")


async def check_payment(state: Plan, runtime: Ctx) -> Command:
    order, address, paying = state["order"], state["address"], state["paying"]
    async with runtime.context.sessionmaker() as session:
        food = _food(session)
        try:
            status = await food.payment_status(order["paas_id"], order["id"], address["id"])
        except (SwiggyRefused, TimeoutError, NeedsAuthorization) as exc:
            return await _swiggy_trouble(runtime, exc, goto="await_payment")

    payment = status.get("paymentStatus")
    if payment == "SUCCESS":
        return Command(goto="record", update={"order": {**order, "status": "PLACED"}})
    if payment == "FAILED":
        await _say(
            runtime,
            "The payment failed, so nothing was ordered. Ask me again when you're ready.",
            closes=[paying["id"]],
        )
        return Command(goto=END, update={"status": "failed", "paying": None, "proposal": None})
    await _say(runtime, "The payment's still processing. Tap I've paid again in a minute.")
    return Command(goto="await_payment")


async def record(state: Plan, runtime: Ctx) -> Command:
    proposal, order, address = state["proposal"], state["order"], state["address"]
    if order.get("practice"):
        how = "UPI" if order["payment"] == "UPI" else "cash on delivery"
        await _say(
            runtime,
            f"Practice mode, so nothing was ordered or charged. This would have been "
            f"{proposal['restaurant']['name']}: {_items_line(proposal['items'])}, "
            f"{_rupees(proposal['bill'].get('to_pay'))}, {how}, to {address['tag']}.",
            closes=[proposal["id"]],
            practice=True,
        )
        return Command(goto=END, update={"status": "idle", "proposal": None, "paying": None})
    how = "UPI, paid" if order["payment"] == "UPI" else "cash on delivery"
    eta = f" Arriving in about {order['eta']}." if order.get("eta") else ""
    closes = [c["id"] for c in (state.get("proposal"), state.get("paying")) if c]
    await _say(
        runtime,
        f"Ordered from {proposal['restaurant']['name']}: {_items_line(proposal['items'])}. "
        f"{_rupees(order['total'])}, {how}, to {address['tag']}.{eta} (Order {order['id']})",
        closes=closes,
        placed={"order": order["id"], "total": order["total"]},
    )
    line = f"{proposal['restaurant']['name']} ({_items_line(proposal['items'])}) at {_now_hhmm()}"
    return Command(
        goto=END,
        update={
            "status": "placed",
            "orders": [*state.get("orders", []), line],
            "proposal": None,
            "paying": None,
        },
    )


def _now_hhmm() -> str:
    return clock.local().strftime("%H:%M")


async def _swiggy_trouble(runtime: Ctx, exc: Exception, goto) -> Command:
    if isinstance(exc, NeedsAuthorization):
        await _say(
            runtime,
            "Swiggy needs linking again before I can do that. A flatmate with the Swiggy "
            "account can open /auth/swiggy/start, then ask me again.",
        )
    elif isinstance(exc, TimeoutError):
        await _say(runtime, "Swiggy isn't answering right now. Try again in a minute?")
    elif isinstance(exc, SwiggyShape):
        await _say(runtime, str(exc))
    else:
        await _say(runtime, f"Swiggy said: {exc}")
    return Command(goto=goto)

# Potluck — working context

> This file is the project's memory. Claude Code reads it automatically at the
> start of every session, in any editor. If a decision was made in conversation
> and matters tomorrow, it belongs here, not in a chat log.

## What this is

A dinner room for flatmates, opened from a link in any browser — no app to
install. It reads what the group says and taps, works out whether tonight is
**cook-in**, **order-in** or **eat-out**, and then acts on that over the
[Swiggy MCP](https://mcp.swiggy.com/builders/docs/) — an Instamart basket, a
food order, or a Dineout table. It never spends money without a flatmate tapping
confirm in the room. Confirmed orders feed a pending-splits list.

(Until Dec 6, 2026 the interface was planned as a Telegram bot. It changed
because the group talks on WhatsApp and installing Telegram just for dinner is
the onboarding friction. WhatsApp's own API is out because of its limits.)

It is a learning project first: the goal is production-grade agent engineering
(durable state, human-in-the-loop, memory, evals, idempotent side effects), with
a genuinely useful product as the forcing function.

## Non-negotiables

These are the rules the design exists to serve. Do not quietly relax them.

1. **Nothing spends money without a flatmate's tap.** Every irreversible action
   pauses the graph and asks the room. Guests vote and suggest; only a
   `flatmate` can confirm an order or change the address or payment method.
   `DRY_RUN` defaults to `true`.
2. **The intent classifier runs before the planner.** Every message gets a
   cheap label first; only actionable ones reach the planner. Optimise for
   *recall* on actionable labels, `amendment` above all — an amendment misread
   as a new order is a duplicate, and Swiggy has no cancel tool.
3. **Read before write.** No `place_food_order` / `checkout` / `book_table`
   without first checking the local ledger *and* Swiggy's own order history.
4. **One config source.** Only `potluck/config.py` reads the environment.
   Everything else takes `get_settings()`. This is what makes self-hosting work.
5. **No secrets, group IDs or addresses in the repo.** Ever.
6. **Money arithmetic is code.** Split shares and totals are computed
   deterministically in integer paise, never by a model.

## Architecture

```
web room (browser / PWA) ──► agent API ──► intent classifier ──► day-plan graph ──► order ledger ──► Swiggy MCP
   ▲   live updates (SSE)                                          │  ▲                 │            (Food /
   │                                                               │  └── confirm tap    └─► splits   Instamart /
   └── web push nudge ◄── scheduler (17:30) ───────────────────────┘      (flatmates)                Dineout)
                                                                   │
                                          Postgres: checkpoints · memory · ledger · splits
```

- **Web room** — one room per group per evening, opened from an invite link.
  Members tap their name once; the browser keeps a signed member token, locked
  to the first device that claims the name. Roles: `flatmate`, `regular_guest`,
  `one_time_guest`; guest links expire at the end of the night. "Share to
  WhatsApp" uses the normal share sheet, not an API. The room is just one client
  of the agent API.
- **Intent classifier** — a cheap model over a rolling window of the last few
  messages plus the current plan state. Labels: `vote`, `new_order`,
  `amendment`, `address_change`, `split_settled`, `chatter`.
- **Day-plan graph** — LangGraph `StateGraph`. State is one group's plan for one
  day. `thread_id = "{group_id}:{date}"`. Nodes: `interpret → propose → execute
  → record`. It `interrupt()`s at the proposal, so the process can die during
  the pause and resume at the same node when someone taps Confirm.
- **Ledger** — idempotency keyed on `(group, date, meal, surface)`.
- **Memory** — three deliberately different stores: structured facts (brand
  preferences, diets, cutoff time) with confidence + last-confirmed date; an
  episodic log of what actually happened each night; pgvector *only* for fuzzy
  recall ("the usual"). Patterns are derived in code from Swiggy order history,
  not by asking a model to notice them. Keyed by `(group_id, member_id)`, with a
  member scope and a group scope. One-time guests are thread-only; regular
  guests opt in and are per-group; guests never feed group patterns. Each person
  can see, edit and delete their own facts.
- **Splits** — a ledger, not memory. One split per confirmed order, shares in
  integer paise computed in code, settled by a tap or a "settled" message.

## Phases

Full plan with rationale: `docs/BUILD_PLAN.md`.

| # | Phase | State |
|---|-------|-------|
| 0 | Skeleton that deploys | **done** |
| 1 | Web room, echo out (members, roles, guest links) | **done** |
| 2 | Swiggy MCP client + OAuth, no agent | **done** |
| 3 | Fake Swiggy MCP server + `DRY_RUN` | **done** |
| 4 | Day-plan graph with `interrupt()` (order-in) | **done** |
| 5 | Intent classifier + eval set | next |
| 6 | Memory (member, group, guests) | |
| 7 | Dedup, nudge, first real order | |
| 7.5 | Pending splits | |
| 8 | Observability + self-host packaging | |

Rules of order: 3 strictly before 4. 5 and 6 may swap. 7 cannot move — it must
exist before the first real order. 7.5 follows 7.

## Layout

```
potluck/
  config.py      every env var, single source of truth
  llm.py         get_chat_model("planner"|"classifier") — provider-agnostic
  logging.py     structlog: console locally, JSON in deploy
  main.py        FastAPI: / · /healthz · /readyz, mounts api/ and web/
  worker.py      APScheduler process (same image, different command)
  crypto.py      Fernet encryption for tokens at rest
  api/           swiggy_auth.py — /auth/swiggy/{start,callback,status}
                 room.py — the room's /api (also the agent's whole API)
                 errors.py — one error shape: {"error": {code, message}}
                 fake_swiggy.py — /fake-swiggy/... switches (DRY_RUN, not prod)
  room/          clock · permissions · tokens · broker · service
  agent/         RoomEvent in (submit → background); day_plan.py drives the graph
  graph/         planner (the model's two questions) · food (Swiggy Food calls)
                 state (Plan, Deps) · nodes · build (graph + checkpointer pool)
  web/           the room page: static HTML/CSS/JS, manifest, service worker
  swiggy/        servers · oauth · tokens · client
    fake/        world (state + switches) · tools (handlers + schemas)
                 server (MCP servers, FakeSession) · snapshot/ (real schemas)
  scripts/       probe.py — talk to Swiggy with no agent involved
                 group.py — create the flat, add flatmates, free up a name
                 fake.py — flip the running app's fake Swiggy switches
  db/            base · models · session
alembic/         async migrations, URL comes from config not alembic.ini
docker/          Dockerfile + entrypoint.sh (web | worker | migrate)
tests/
docs/
```

Planned, not yet written: `classifier/`, `memory/`, `splits/`.

## Commands

```bash
make install      # uv sync --all-groups
make env          # .env from .env.example
make up           # docker compose up --build -d   → :8000
make logs
make test
make lint / fmt
make revision m="add messages"   # autogenerate a migration
make migrate                     # apply against the running db

make env                         # safe to re-run: backfills new keys, keeps yours
make auth                        # prints the URL that links a Swiggy account
make probe c="status"            # token state, no network
make probe c="tools instamart"   # list a surface's tools
make probe c="search milk"       # call search_products (the fake, under DRY_RUN)
make probe c="snapshot"          # record Swiggy's real tool schemas (always live)
make probe c="food biryani"      # restaurant search: Swiggy's raw answer + what Potluck reads
DRY_RUN=false make probe c="search milk"   # the real thing

make fake c="state"                              # the fake Swiggy's carts, orders, switches
make fake c="fail checkout timeout_after_success"   # break the next call to a tool
make fake c="out-of-stock m_raita"  /  c="upi pending"  /  c="reset"

# The planner needs PLANNER_MODEL's key in .env: OPENAI_API_KEY by default.
make planner c="let's order biryani"   # one real model call, shows the API's error if any
make group c='create "Flat 4B" Yash Rohan'   # prints the room link
make group c="list"                          # who's in, which names are claimed
make dev                                     # web app on your Wi-Fi, auto-reload
```

## Swiggy MCP: the facts that shape the design

Docs: [authenticate](https://mcp.swiggy.com/builders/docs/start/authenticate/) ·
[build an agent](https://mcp.swiggy.com/builders/docs/start/developer/build-an-agent/)

Surfaces (fixed URLs, streamable HTTP, `Authorization: Bearer <token>`):

| Surface | URL | Tools |
|---|---|---|
| Food | `https://mcp.swiggy.com/food` | 18 |
| Instamart | `https://mcp.swiggy.com/im` | 19 |
| Dineout | `https://mcp.swiggy.com/dineout` | 12 |

**It is `/im`, not `/instamart`.**

Four properties of Swiggy's OAuth that are not negotiable and that the code is
built around:

1. **No client_id in a dashboard.** Dynamic client registration, RFC 7591:
   `POST /auth/register` at runtime returns one. It is bound to an exact
   redirect URI, so local and deployed each register separately. Stored in
   `swiggy_oauth_clients`.
2. **No refresh tokens in v1.** The access token lasts 5 days (`expires_in`
   432000) and then it is gone. Nothing can renew it in the background — a
   human has to open a browser. `SwiggyToken.needs_reauth` is how that
   propagates; phase 7 must surface it in the room, not fail silently.
3. **401 and 419 mean re-authorize, never retry.** 401 = expired or invalid,
   419 = session revoked, 403 = insufficient scope. `SwiggyClient` walks the
   exception chain for these and converts them into `NeedsAuthorization`.
4. **Redirect allowlist is exact-match, no wildcards.** `http://localhost` is
   the one non-HTTPS exception, which is what makes local development work.

Other details: PKCE is S256 over a 32-byte verifier; scopes are `mcp:tools`,
`mcp:resources`, `mcp:prompts`; the authorization code is single-use and lives
120 seconds, so it is exchanged inside the callback handler; access to the three
surfaces is granted per *user*, not per application.

Ordering facts (from the live tool descriptions, `make probe c="snapshot"`,
Dec 6, 2026 — these replaced some earlier readings of the web docs):

- **A payment method is required.** `place_food_order` and `checkout` reject a
  call without one rather than default it. `paymentMethod="Cash"` for cash on
  delivery, or `"UPI"` plus the `intentApp` id from `get_payment_options`.
- **UPI:** the order comes back `PENDING_PAYMENT` with a `paasId` and is *not
  placed*. `check_payment_status(paasId)` settles a final status itself
  (SUCCESS → `PLACED`, FAILED → failed). `confirm_order` is only a fallback,
  and called while payment is still pending it means "the wait ran out": the
  order is failed. Food's `confirm_order` needs the `addressId`; Instamart's
  and Dineout's need the `paasId`.
- **No cart-value limit.** Swiggy says not to gate on the total. An order the
  account isn't allowed to place fails in `place_food_order` with a reason,
  which we relay. (An earlier reading of the docs said large orders go to the
  app; the live descriptions say otherwise.)
- **After a timeout, never place again.** Swiggy's own instruction: call
  `get_food_orders` with `activeOnly=true`; if the order is there, it's placed;
  if it isn't, that doesn't prove it failed, so ask before trying again. This
  is the shape of phase 7.
- **Food tools need a location:** an `addressId`, or `latitude` + `longitude`,
  on search, menu and cart calls; `get_food_cart` and `get_food_orders` need
  the `addressId`. `get_food_orders` covers all addresses regardless.
- **Confirmation steps Swiggy expects:** show the cart and costs, the payment
  method and the delivery address, ask, and wait for a clear yes. This is the
  same as non-negotiable 1.
- **No cancel tool.** Cancellation is via Swiggy customer care. A duplicate
  order cannot be undone, which is why the ledger and the `amendment` label
  matter so much.

### MCP Python SDK 2.x

We are on `mcp>=2.1`. Four differences from the 1.x examples you will find in
most blog posts and in Swiggy's own docs — each one is an import-time or
first-call crash:

| 1.x | 2.x |
|---|---|
| `streamablehttp_client` | `streamable_http_client` |
| `headers=` parameter | pass a configured `http_client` |
| yields 3 streams | yields 2 |
| `httpx` | `httpx2` (a separate package) |

So the shape is:

```python
async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {t}"}) as http:
    async with streamable_http_client(url, http_client=http) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
```

`tests/test_mcp_sdk_contract.py` pins all of this, so the next rename fails in
CI rather than at dinner time.

One consequence worth knowing: for tool calls the SDK turns a non-2xx response
into a JSON-RPC error and **the HTTP status is lost**. That is why
`SwiggyClient` falls back to `_ask_server_about_token` — a plain GET on the
surface URL that reads only the status line — instead of trying to infer 401
from an error message.

### Three Swiggy modes (Dec 6, 2026)

`Settings.swiggy_mode`, from `DRY_RUN` and `SWIGGY_DATA`:

| Mode | Settings | Data | Money |
|---|---|---|---|
| `fake` | `DRY_RUN=true` (default) | the in-process fake | none exists |
| `practice` | `DRY_RUN=true`, `SWIGGY_DATA=live` | real Swiggy | stopped in the client |
| `live` | `DRY_RUN=false` | real Swiggy | real orders |

- **The money guard is in `SwiggyClient.call_tool`**, the one door every
  Swiggy call goes through: in practice mode `SPENDS_MONEY` (place, checkout,
  book, confirm, payment status) is never sent and gets a local answer
  instead (`status: PRACTICE` for placing, an error for settling). The graph
  turns a practice order into "this would have been ...".
- **The graph's thread is per mode** (`group:date:mode`), so a card made in
  one mode can't be confirmed in another. That matters because Swiggy places
  whatever is in the *real* cart, not what an old card shows.
- **The cached address is per mode too**, by id: `addr_fake_*` ids only count
  in fake mode, real ones only outside it.
- The room shows the mode in a note under the header; `/api/me` has `swiggy`.
- `make probe c="food biryani"`: real Swiggy's raw search answer next to what
  `graph/food.py` reads from it. The parsing was written from docs and the
  fake, so this is the first thing to run when practice mode looks wrong.

### The fake Swiggy (phase 3)

`DRY_RUN=true` sends every `SwiggyClient` call to `potluck/swiggy/fake` instead
of the network. The agent can't tell: same client, same tool names, same
`{success, data, message}` envelope, same exceptions. Tests force `DRY_RUN` on
and `tests/conftest.py` fails any test that opens a non-local connection.

- **Two kinds of failure, in two places.** Swiggy saying no (out of stock,
  closed, order refused for the account, slot taken, likely duplicate) is a handler
  returning an error envelope. The connection going wrong (`timeout`,
  `timeout_after_success`, `server_error`, `token_expired`) is injected by
  `FakeSession` on the client side of the wire, which is where it happens for
  real. `timeout_after_success` runs the call and *then* times out: the caller
  sees a failure while the order exists. Phase 7 is built against that.
- **Deterministic.** Ids count up from 1001 and `world().reset()` puts it all
  back, so the same calls give the same answers.
- **Schemas are the docs' until a snapshot exists.** `make probe c="snapshot"`
  writes `potluck/swiggy/fake/snapshot/<surface>.json` from the live servers
  (list-only, nothing called). The fake then advertises Swiggy's own schemas,
  and `test_the_fake_matches_real_swiggy` fails if a faked tool is missing or
  its required parameters differ. The snapshot is committed; re-run it when
  Swiggy changes something, and the test will point at what moved.
- **The SDK wraps errors raised mid-call in an ExceptionGroup** (sessions run in
  a task group). `SwiggyClient._session` unwraps a lone error, for the fake and
  real Swiggy alike, so callers catch `TimeoutError` or `NeedsAuthorization`
  directly.

Tokens are encrypted at rest with Fernet, keyed off `SECRET_KEY`. Changing that
variable invalidates every stored token — the cure is re-authorizing, and
`crypto.decrypt` says so in its error.

## Deferred requirements

Agreed but not built. Do not lose these; do not build them early either.

### Address selection (raised Sep 6, phase 2) — built in phase 4

Built: the graph asks with an address card the first time (a flatmate taps),
caches the choice on `groups` (`delivery_address_*`), re-asks after 30 days,
and "send it to the office" re-asks and reprices the open proposal. Still to
do: move the cache into the phase-6 facts store. The original requirement:

Instamart's `search_products` — and every cart and checkout call after it —
requires an `addressId`. The account has ~10 saved addresses spanning home,
two offices and several friends' places, so there is no safe default.

Swiggy's own `get_addresses` response says as much: it returns
`resolution.needsUserClarification: true` alongside a `candidateAddressIds`
list. The API is declining to guess, and neither should we.

The requirement:

1. **Resolve the delivery address once, at boot**, and cache it. Every
   subsequent Swiggy call reuses it rather than re-resolving.
2. **The user can change it at any time by talking to the bot** — "we're at
   Saksham's tonight", "order to the office" — conversationally, not by
   editing config or restarting anything.

Design notes for whoever builds it (phase 4 or a small phase 3.5):

- This is a **third human-in-the-loop moment**, alongside order confirmation
  and the re-authorization prompt. Same `interrupt()` primitive. On first boot
  with no cached address, the bot asks the group which one and waits.
- Cache it as a **structured fact** in the phase-6 facts store (`address_id`
  plus its tag, with `last_confirmed`), not in a config file — it is exactly
  the kind of thing that store exists for, and it should decay: if the last
  confirmation is weeks old, re-confirm rather than assume.
- Match on the **tag** ("Home", "Work", "Saksham's Home"), because that is what
  a human will say. Keep the id internal; never make anyone type it.
- Address ids and address lines are personal data. They belong in the database,
  never in logs, never in a repo file, and never in an LLM prompt beyond the
  tag and the id.
- A wrong address is a silent, expensive failure — the food arrives somewhere
  real, just not where anyone is. Treat a change of address as needing
  confirmation, the same as spending money.

Until then, `SWIGGY_DEV_ADDRESS_ID` in `.env` is a **development shim only**,
used by the probe script. Nothing in the agent may read it.

### Later, not in the current plan (raised Dec 6)

- **Telegram adapter** on the same agent API, for groups that already use it.
- **A flatmates super-app** (chores, laundry, shared expenses) that delegates
  anything food-related to Potluck. Keeping the agent behind its own API is what
  makes this possible later.

## The day-plan graph (phase 4)

`potluck/graph/nodes.py` has the diagram. What matters:

- **One run per room event.** `agent.submit()` hands the event to a background
  task; the POST returns at once and replies come over the stream.
  `day_plan.handle` looks at tonight's thread: paused → `Command(resume=event)`,
  idle → a fresh run. A lock per thread serialises a room, so two Confirm taps
  at once make one order. Votes don't wake the graph; it reads them for the
  headcount.
- **Three pauses:** `ask_address`, `await_answer` (the proposal) and
  `await_payment` (UPI). A node that calls `interrupt()` does nothing before it,
  because it re-runs from the top on resume. Cards are posted by the node
  before.
- **The model answers two questions, as Pydantic models:** what does the
  newest message want (`Understanding`), and which menu ids go in the cart
  (`Selection`). Code picks the restaurant (Swiggy's ranking, open only),
  checks every id is real and in stock, and takes every number from Swiggy's
  cart. The model sees address tags, never addresses, and no payment details.
- **Cards and answers.** A card is a Potluck message with `payload.card`
  (`proposal` | `address` | `payment`, with an `id` and a `version`). People
  answer with `kind="answer"` messages (`confirm` with a payment method,
  `not_this`, `address`, `paid`); the service checks they're a flatmate, the
  graph checks the card and version are the open ones. Editing the proposal
  bumps its version; an older version's Confirm is refused.
- **Card ids are unique for the evening across modes** (`a1-practice`): the
  page tracks cards by id, and a repeated id inherited an older card's
  "closed" state (practice mode's first address card showed no addresses).
- **Addresses near you.** Swiggy never shares where saved addresses are, but
  `get_addresses` takes the caller's latitude/longitude as a ranking hint. The
  room sends a rough location (rounded to ~100 m) with a message when the
  browser already has permission, and "Nearest to me" on the address card
  asks for it. It travels on the event as `RoomEvent.location` → `Deps`
  (runtime context), never in `as_dict()`, so it's not in messages or
  checkpoints; `test_a_location_is_never_stored` holds that line. The card
  shows Swiggy's top 3, the rest behind "More addresses". Browsers only give
  location on HTTPS or localhost.
- **A run that died midway** (not a pause) is finished on the next event,
  *except* at `place_order` or `check_payment`, which are never re-run: the
  room is told to check the Swiggy app and the plan resets. Timeouts at
  `place_order` are never retried either. Phase 7 replaces "check the app"
  with a look at Swiggy's order history and the ledger.
- **Checkpoints:** `AsyncPostgresSaver` on a small psycopg pool (the
  checkpointer doesn't speak asyncpg), opened lazily on the first event,
  `setup()` creating its own tables. Runs use `durability="sync"`, so the
  checkpoint is written before the next step starts.
- **Not yet true:** non-negotiable 2 (the classifier comes in phase 5, so for
  now every text message costs one planner call) and 3 (the ledger and order
  history check come in phase 7). Both are dry-run safe until then.

## Decisions already made (don't relitigate without reason)

- **LangGraph, not bare LangChain** — the Postgres checkpointer and
  `interrupt()` are the entire reason. Nothing else here needs LangChain.
- **Provider-agnostic models** — `init_chat_model` with `"provider:model"`
  strings. OpenAI by default (Dec 6, 2026: `gpt-6.2-sol` plans, `gpt-6-luna`
  classifies), so `OPENAI_API_KEY` is the only key needed. Keys are passed to
  the SDK from settings, never read from os.environ, and structured output uses
  function calling so a provider switch doesn't change behaviour. OpenAI goes
  through the **Responses API**: the GPT-6 Sol models only call tools there, and
  on Chat Completions every planner call failed (found Dec 6, 2026).
  `make planner c="..."` asks the real model once and prints the API's own
  error if it fails. Planner and classifier are separate roles so phase 5 can put a cheap
  model on the hot path without touching the planner. (`GATE_MODEL` is still
  read as an alias for `CLASSIFIER_MODEL`.)
- **One Postgres for everything** — checkpoints, memory, ledger, embeddings.
  pgvector is enabled in migration `0001`. No separate vector database.
- **One image, three commands** — `docker/entrypoint.sh` switches on
  `web|worker|migrate`. Avoids a second Dockerfile drifting out of sync.
- **`/healthz` never touches the database** — liveness must not fail on a db
  blip or the platform will kill a healthy process. `/readyz` does the real
  checks.
- **Railway** as the deploy target (`railway.json`), chosen for managed
  Postgres and Dockerfile builds.
- **Swiggy tokens encrypted at rest**, not stored plaintext. A token is five
  days of spending authority.
- **`account_key` on the token**, not a hardcoded single user. It is `"default"`
  today and becomes the member id of the flatmate whose Swiggy account pays once
  the group has members.
- **Web room, not Telegram or WhatsApp (Dec 6, 2026).** No install, a link that
  travels through the group's existing WhatsApp chat via the share sheet, and a
  UI we control. The trade-off, accepted: people open a link instead of staying
  in their chat, and on iPhone the evening push only reaches those who added the
  room to their Home Screen.
- **The agent sits behind its own API.** The web room is one client. A Telegram
  adapter or a future flatmates super-app would be others; neither changes the
  agent.
- **Roles are data, not code paths.** `flatmate` / `regular_guest` /
  `one_time_guest` on every person; permissions check the role.
- **Room identity (phase 1).** A member token is an HMAC-signed
  `{person, group, device-hash}`, checked against the database on every
  request, so resetting a name or a guest's night ending locks them out at once.
  Only the SHA-256 of a device id is stored. PINs are PBKDF2.
- **Live updates are SSE with a 2-minute ticket**, not the member token, in the
  URL (EventSource can't send headers; tokens shouldn't land in access logs).
  The client reconnects itself with a fresh ticket and `after=<last id>`; the
  database is the truth and the in-process broker is only the fast path.
- **In-process broker.** One web process per household, so a dict of queues.
  More than one process → Postgres LISTEN/NOTIFY behind the same functions.
- **A night ends at `NIGHT_ENDS_HOUR` (04:00) local**, not midnight, so the
  12:30am argument stays in tonight's room. Guest links expire then.
- **Idempotency is a unique constraint**, `(person_id, client_msg_id)`, with
  `ON CONFLICT DO NOTHING`. A retry returns the original row and never reaches
  the agent twice.
- **The fake lives in-process (Dec 6, 2026).** It's a real MCP server reached
  over the SDK's in-memory transport, not a separate process on a port: no
  network in tests, no second thing to start, and the switches are plain Python
  (`fake.world()`), with `/fake-swiggy/...` and `make fake` for a running app.
  The routes are only mounted with `DRY_RUN` on and `ENV` not `prod`.
- **Order-in first (Dec 6, 2026).** Phase 4 does order-in end to end; cooking
  (Instamart) and eating out (Dineout) reuse the same graph shape later.
- **The agent picks, the room edits.** Potluck proposes a restaurant and dishes
  for everyone who's in; people change it by talking ("add a raita") and a
  flatmate confirms. Not a shortlist people build carts from.
- **Practice mode before live (Dec 6, 2026).** Real data with money calls
  stopped in the client, so the room can be tried for real without the phase
  7 safeguards. `DRY_RUN=false` waits for phase 7.
- **Questions get answers.** "What's in the cart?" is the planner's `status`
  action, answered from graph state by code, never by the model. Saying the
  address it's already going to is not a change; naming a saved one
  highlights it on the card; anything said while the address card is open is
  still understood (questions answered, a new request remembered).
- **Payment is chosen on the card, every time.** UPI or cash on delivery;
  Swiggy rejects an order without a method and so does the card. UPI waits for
  "I've paid" and Swiggy's payment status before saying anything was ordered.
- **Splits are a ledger, not memory.** Exact numbers in a Postgres table with
  an audit log; nothing about them in pgvector, and no model does the maths.
  No Splitwise integration; a "Copy for Splitwise" summary instead.
- **Token exchange sends form-encoded first, JSON on 4xx.** OAuth specifies
  form; Swiggy's docs show JSON. Trying both beats guessing.
- **`tools/bootstrap_env.py` backfills .env** rather than only creating it, so
  keys added to `.env.example` later reach an existing `.env`. `make env` is
  safe to re-run and never overwrites a value you set.
- **Distribution model: one container per household.** Simpler than
  multi-tenant — no shared token vault, no cross-group leakage. Costs nothing
  as long as rules 4 and 5 above hold.

## Open questions

- **Swiggy production access is granted per developer, after a demo video.** If
  every self-hosting user needs their own OAuth client, "clone and run" has a
  gate we don't control. Ask `builders@swiggy.in` during phase 2 whether one
  registered client can serve a distributed self-hosted app. The answer
  reshapes phase 8.
- ~~Swiggy MCP server URLs~~ — resolved, they are fixed and in the table above.
- Production access is still gated on a demo video; localhost is whitelisted for
  development, which is what phase 2 through 7 run against. Record the video at
  the end of phase 4 and apply then.
- Web push on iPhone needs the room added to the Home Screen, and a Home Screen
  web app has storage separate from Safari, so members tap their name once more
  there. Is a one-tap "add to Home Screen" prompt enough, or does the nudge also
  need a non-push fallback beyond the WhatsApp link?

## Conventions

- Python 3.12, `uv` for everything. `ruff` for lint and format, line length 100.
- Async all the way down: async SQLAlchemy, async httpx, no blocking calls in a
  request or graph node.
- Every LLM output is a Pydantic model. Never parse free text.
- Docstrings explain *why*, not what. The code says what.
- Migrations are always reviewed before commit — `--autogenerate` guesses, and
  it guesses wrong about types and server defaults.

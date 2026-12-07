# Build plan

Phases 0 to 8, plus 7.5. Each ends in something runnable you can show someone. Nothing
spends real money before phase 7, and even then only behind `DRY_RUN=false`.

Rules of order: **3 strictly before 4** (the mock is what makes the interesting
phases fast and free). **5 and 6 may swap.** **7 cannot move** — deduplication
has to exist before the first real order. **7.5 follows 7**; it can be built
against the mock's orders earlier.

> **Revised Dec 6, 2026.** The interface is now a web room, not Telegram:
> people already talk in WhatsApp, and installing Telegram just for dinner is
> the friction that kills onboarding. WhatsApp's own API is out because of its
> limits. Phase 1 changed accordingly, phase 5 became an intent classifier,
> phase 6 gained guests and a "what Potluck remembers about me" page, phase 7
> gained the large-cart handoff, and phase 7.5 (pending splits) is new.

---

---

## 0 — A skeleton that already deploys ✅

Do the boring cloud work while there is nothing to break.

- `uv` project, Python 3.12, ruff, pytest
- `potluck/config.py` — the single source of environment truth
- `potluck/llm.py` — `get_chat_model("planner"|"gate")`, provider-agnostic
- FastAPI with `/healthz` (liveness, no dependencies) and `/readyz` (database +
  model config)
- Async SQLAlchemy, Alembic wired to read the URL from config, pgvector enabled
  in migration `0001`
- Multi-stage Dockerfile, `entrypoint.sh` switching `web|worker|migrate`,
  compose with a pgvector Postgres
- GitHub Actions: lint, migrations, tests, image build
- `railway.json`

**Done when** a public URL returns `{"status":"ok"}` and a push to main
redeploys it.

**You learn** that deployment is never the thing blocking you later.

---

## 1 — The web room, echo out ✅

One room per group per evening, opened from a link in any browser. No app to
install, no account to create.

- **Invite link per group.** The first time someone opens it they tap their
  name; the browser keeps a signed member token. The token is locked to the
  first device that claims a name, with an optional PIN.
- **Roles on every person:** `flatmate`, `regular_guest`, `one_time_guest`.
  Guest links expire at the end of the night.
- **Messages and taps** land in a `messages` table with group, member, role and
  timestamp. Live updates to everyone in the room over server-sent events.
- **Mostly buttons, plus a text box.** "I'm in", "skip", "cook / order / go
  out", confirm. Typed text goes to the agent.
- **"Share to WhatsApp"** opens WhatsApp's normal share sheet with tonight's
  link filled in. No WhatsApp API anywhere.
- **PWA manifest and service worker,** so anyone who adds the room to their
  Home Screen can get the evening nudge as a web push. On iPhone, push only
  works for Home Screen web apps.
- **The agent sits behind its own HTTP API.** The room is one client of it; a
  Telegram adapter, or a future flatmates super-app, would be others.

The interesting part is the same lesson Telegram would have taught: clients
retry. Every message carries a client-generated id and the server ignores
repeats, so a flaky connection never double-posts.

Cap the UI at one weekend. It is a means, not the project.

**Done when** two phones in the same room see each other's messages live, a
refresh or retry never duplicates a message, and yesterday's guest link no
longer works.

**You learn** real-time delivery, identity without accounts, and idempotent
writes.

---

## 2 — Talk to Swiggy, with no agent anywhere ✅

No LLM involved. The point is to see the protocol clearly before anything is
reasoning about it.

**The three surfaces** (fixed, streamable HTTP, bearer token):
`https://mcp.swiggy.com/food` · `https://mcp.swiggy.com/im` ·
`https://mcp.swiggy.com/dineout`. It is `/im`, not `/instamart`.

**What the auth actually is.** OAuth 2.1 with PKCE, and three properties that
shaped the code more than the happy path did:

- *No client_id to paste anywhere.* Dynamic client registration (RFC 7591):
  `POST /auth/register` at runtime issues one, bound to an exact redirect URI.
  Local and deployed therefore register separately. Cached in
  `swiggy_oauth_clients` so it happens once.
- *No refresh tokens.* The access token lasts five days and then it is simply
  gone. No amount of cleverness renews it — a human has to open a browser. The
  design consequence is that "needs re-authorization" is a first-class state
  that has to travel all the way up to the group chat, not an exception buried
  in a log.
- *Exact-match redirect allowlist*, with `http://localhost` the one non-HTTPS
  exception. That is what makes local development possible at all.

**What got built:**

- `swiggy/oauth.py` — discovery, registration, PKCE S256, authorize URL, code
  exchange. Pure HTTP, no database, so it tests without Postgres.
- `swiggy/tokens.py` — persistence and the flow. Encrypted storage, state
  validation, expiry with a 10-minute skew so a call never begins with seconds
  of validity left.
- `swiggy/client.py` — the MCP session, and the part that earns its keep:
  401 and 419 are walked out of the exception chain, the account is marked
  `needs_reauth`, and a `NeedsAuthorization` is raised carrying the URL to fix
  it. Retrying a dead token is never right.
- `api/swiggy_auth.py` — `/auth/swiggy/start`, `/callback`, `/status`.
- `crypto.py` — Fernet, keyed off `SECRET_KEY`. A token is five days of
  spending authority; it does not sit in Postgres in plaintext.

**Done when** `make probe c="search milk"` prints real Instamart products.

**You learn** MCP from the client side, and a real OAuth handshake — including
the unglamorous half, which is what a client does when authorization runs out.

## 3 — A fake Swiggy you control ✅

Your own MCP server mirroring the real tool schemas, with switches for
out-of-stock, `PENDING_PAYMENT`, a taken Dineout slot, and a timeout.
`DRY_RUN=true` routes every Swiggy call here.

Unglamorous and load-bearing: you will iterate on prompts and thresholds dozens
of times, and you want that free, offline and deterministic.

**Done when** the whole test suite runs with no network, and you can make any
failure happen on demand.

**You learn** the protocol properly — writing a server teaches it far better
than calling one does.

**What got built (Dec 6, 2026).** `potluck/swiggy/fake/`: an MCP server per
surface (low-level `mcp.server.Server`, reached in-process over the SDK's memory
transport), a `World` that holds the carts, orders, bookings and switches, and
handlers for the tools the agent needs on all three surfaces. Two kinds of
failure, deliberately in different places: Swiggy *saying no* (out of stock,
closed restaurant, order too big, slot gone, likely duplicate) happens inside
the server; the *connection* going wrong (timeout, timeout after success, 503,
expired token) happens in a proxy on the client side, because that's where it
happens for real. `timeout_after_success` is the important one: the caller sees
a failure while Swiggy has the order, which is phase 7's whole problem.

The schemas come from Swiggy's docs, so some are guesses. `make probe
c="snapshot"` records the real ones; once a snapshot exists the fake serves
Swiggy's own schemas and a contract test fails if the fake has drifted.

The first snapshot did its job: 11 failures, all real. Food calls need a
location, payment status is checked by `paasId` and settles the order itself,
a missing payment method is rejected, and there is no cart-value limit (the
"large orders go to the app" reading of the docs was wrong).

---

## 4 — The day-plan graph ✅

The key phase.

A LangGraph `StateGraph` whose state is one group's plan for one day: mode
(undecided / cooking / ordering / going out), the proposed cart, who has weighed
in. Nodes `interpret → propose → execute → record`. `AsyncPostgresSaver` as the
checkpointer, `thread_id = "{group_id}:{date}"`, and `interrupt()` at the
proposal so a Confirm button in the room resumes it. Only a `flatmate` can
press Confirm; guests can vote and suggest.

Address selection (see `CLAUDE.md`, deferred requirements) lands here too: the
same `interrupt()`, asked once and cached.

**Done when** "let's order biryani" produces a proposal card, you restart the
container mid-pause, and tapping Confirm still completes the order against the
mock.

Once this works against the mock, get two or three flatmates using the room for
real (still dry-run), and record the demo video for Swiggy's production-access
application.

**You learn** durable execution and human-in-the-loop — the thing people mean
when they say they have built an agent.

**What got built (Dec 6, 2026).** Order-in only, by choice; cooking and eating
out reuse the shape. `potluck/graph/`: nine nodes, three of them pauses (which
address, Confirm, I've paid). The model answers two structured questions (what
does the room want, which menu ids), and code does the rest: restaurant from
Swiggy's ranking, ids checked against the real menu, every number from
Swiggy's cart. The room got cards (proposal, address, UPI payment) and
flatmate-only answers to them, checked by version so an edited proposal can't
be confirmed from its older copy.

The "done when" is `test_a_restart_mid_pause_still_orders`: the graph's
connections are thrown away while it waits at the card, and Confirm still
places the order from the checkpoint. Its harder sibling,
`test_dying_while_placing_never_places_twice`, kills the run *after* Swiggy
took the order: the next event finds it stuck in `place_order` and, instead of
re-running it, tells the room to check the app.

---

## 5 — The intent classifier

The room is about dinner, so a relevance gate for privacy matters less than it
did in a general group chat. What matters now is knowing *what kind* of message
each one is, before the planner sees it.

A cheap classifier over a rolling window of the last few messages plus the
current plan state. Labels: `vote` (in / out / cook / order / go out),
`new_order`, `amendment`, `address_change`, `split_settled`, `chatter`.

Build the labelled set *first*, then the classifier. Optimise for recall on the
actionable labels, `amendment` above all: an amendment misread as a new order is
a duplicate order, and Swiggy has no cancel tool.

**Done when** recall on every actionable label is above 0.95 on the eval set,
and the per-label scores print in CI.

**You learn** model routing by cost, and eval discipline — a number you can
point at instead of a vibe.

---

## 6 — Memory that earns its name

Three stores, deliberately different:

- **Facts** — rows with a confidence and a last-confirmed date, so March's milk
  brand decays if the last three orders disagree.
- **Episodes** — what actually happened each night.
- **Recall** — pgvector, and *only* for fuzzy lookups: "the usual", "that place
  from last month".

Patterns ("Fridays are order-in") are derived by a scheduled job over
`get_orders` history, in code. Not by asking a model to notice things.

**Two scopes, keyed by `(group_id, member_id)`:**

- **Member** — likes, dislikes, dietary choices, the usual order, how often they
  opt out.
- **Group** — cook / order / go-out patterns by weekday, favourite restaurants,
  typical budget, delivery address, the nightly episodes.

**Guests:**

- A `one_time_guest` shapes tonight's order and is forgotten when the night's
  thread ends.
- A `regular_guest` opts in with "remember me" and gets a member profile inside
  that group only; profiles are never shared across groups. Archived after a
  few months unseen.
- Guests count towards headcount and the cart, never towards group patterns.
  One party on a Friday must not teach Potluck that Fridays are for eight.

**"What Potluck remembers about me"** — a page where each person sees, edits and
deletes their own facts. Allergies are stored only if that person adds them
there; the agent never infers them.

**Done when** it puts your brand of milk in the cart without being told, can say
which store that came from, and a regular guest's preferences come back on
their next visit while a one-time guest's do not.

**You learn** memory architecture, and the more useful half — where RAG is the
wrong tool.

---

## 7 — Dedup, the nudge, and real money

An idempotency key per `(group, date, meal, surface)`. Read-before-write against
both the local ledger and Swiggy's `get_food_orders` / `get_booking_status`.

When someone asks again, a model judges "new order or amendment" — and that
judgement goes to the group as a question, never straight to an action. The
17:30 nudge is the same `interrupt()` built in phase 4, delivered as a web push
to anyone who added the room to their Home Screen, and as tonight's link for
everyone else to share in WhatsApp.

The stakes are higher than they look: Swiggy MCP has **no cancel tool**
(cancellations go through customer care), so a duplicate cannot be undone.

Before `place_food_order`, show the cart, the payment method (UPI, cash on
delivery or Swiggy Money) and the delivery address, and wait for a clear yes —
Swiggy's own guidance, and the same rule as ours. There's no cart-value limit to
plan around; if Swiggy refuses an order for the account, relay its reason.

After a timeout, Swiggy's own rule is the dedup rule: never place again; check
`get_food_orders` with `activeOnly=true`, and if the order isn't there, ask
before retrying rather than assume it failed.

**Done when** two people asking for dinner produces one order and one question,
and a retry storm produces zero duplicates.

**You learn** side-effect safety — the part that decides whether anyone trusts
it with a card.

---

## 7.5 — Pending splits

Every confirmed order creates a split: order, date, total paid, and who paid
(the paying account's flatmate, or whoever paid cash on delivery).

- **Shares are computed in code, never by a model.** Personal items go to their
  owner; shared dishes split among those who opted in that night; delivery,
  packaging, taxes and coupon discounts spread in proportion to each share.
  Integer paise, with any leftover paisa assigned deterministically so the
  shares always sum to the bill.
- **Guests** are covered by the flatmate who invited them unless switched per
  order. **Instamart** shared items split equally among flatmates by default.
- **A pending-splits page** lists unsettled orders with per-person amounts, and
  a "Copy for Splitwise" button produces a ready-to-enter summary. No Splitwise
  integration.
- **Settling:** tap "Added to Splitwise", or type it in the room ("added
  Friday's biryani to Splitwise"); the agent finds the order, asks if more than
  one matches, and marks it settled on confirmation. Flatmates only.
- **Audit log** of every change, with undo. Refunds and partial cancellations are
  adjusted by hand, keeping the original.

Splits are a ledger, not memory: a plain Postgres table with exact numbers, next
to the dedup ledger. Nothing about them goes in pgvector.

**Done when** a week of mock orders produces splits that sum exactly to every
bill, and a natural-language "settled" marks the right order.

**You learn** where an agent should not be doing the work, and how to say so.

---

## 8 — Make it someone else's

Langfuse traces, structured logs, a `.env.example` listing every knob, a README
where setup is `docker compose up` plus one browser visit, and the demo video
Swiggy asks for before granting production access (record it at the end of
phase 4; apply then, not here).

The README carries the numbers: share of proposals accepted, duplicate orders
(target zero), intent-classifier recall per label, cost per day, and splits that
sum exactly.

**Still open:** Swiggy grants production access per developer. If every user
needs their own OAuth client, "clone and run" has a gate in the middle. Worth
emailing `builders@swiggy.in` early.

**Later, not now:** a Telegram adapter on the same agent API, and the flatmates
super-app (chores, laundry, splits) that delegates food to Potluck.

**Done when** someone who is not you runs it against their own group and their
own credentials.

**You learn** observability, and the packaging discipline that separates a repo
from a product.

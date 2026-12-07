# Potluck

A dinner room for flatmates that figures out what's for dinner and orders it.

Each evening the group gets a room, opened from a link in any browser — no app
to install. Potluck reads what people say and tap there, works out whether
tonight is cooking in, ordering in or going out, and then does something about
it over the [Swiggy MCP](https://mcp.swiggy.com/builders/docs/) — a grocery
basket, a food order, or a table booking. It remembers each flatmate's tastes
(and regular guests', if they ask it to), never spends a rupee without a
flatmate tapping confirm, and keeps a list of pending splits per order.

> **Status: phases 0 to 4 done.** Say "let's order biryani" in the room and
> Potluck asks where food goes (once), proposes a restaurant and dishes for
> everyone who's in, takes edits ("add a raita"), and orders when a flatmate
> confirms, by UPI or cash. The plan is a LangGraph checkpointed in Postgres,
> so the server can restart while it waits for a tap. Still dry-run against a
> fake Swiggy; the intent classifier (phase 5) is next.

## Why it exists

Mostly as a way to learn agent engineering properly — durable state,
human-in-the-loop, memory, evals, and the unglamorous work of making a program
that spends money impossible to make spend it twice. A group chat that argues
about dinner every evening turned out to be a good excuse.

## Design, in five rules

1. Nothing spends money without a flatmate's tap. Guests can vote and suggest,
   but not confirm. `DRY_RUN` defaults to `true`.
2. A cheap intent classifier labels every message before the planner sees it,
   tuned so a change to an order is never mistaken for a new one.
3. Every order is checked against a local ledger *and* Swiggy's own order
   history before it is placed.
4. Money maths is code: split shares are computed exactly, never by a model.
5. Every secret comes from the environment, so you can run your own copy.

## Running it

You need Docker and [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/yash22arora/potluck.git
cd potluck
make install          # local venv, for tests and linting
make env              # creates .env — fill in what you have
make up               # postgres + api + worker
curl localhost:8000/healthz
```

Then connect a Swiggy account by opening
<http://localhost:8000/auth/swiggy/start> in a browser, and check it worked:

```bash
make probe c="status"
make probe c="snapshot"                        # records Swiggy's real tool schemas
DRY_RUN=false make probe c="search milk"       # the real Instamart
```

With `DRY_RUN=true` (the default) every Swiggy call goes to a fake Swiggy
instead, with seeded restaurants, groceries and tables. Set `SWIGGY_DATA=live`
as well for **practice mode**: your real Swiggy addresses, search, menus and
prices, with ordering stopped before it reaches Swiggy (Confirm says what it
would have ordered). The fake can be broken on purpose while the app runs:

```bash
make fake c="state"
make fake c="out-of-stock m_raita"
make fake c="upi pending"
make fake c="fail checkout timeout_after_success"
make fake c="reset"
```

Swiggy tokens last five days and there are no refresh tokens, so that browser
visit comes round again — Potluck will ask in the room when it does.

Then create your flat and open the room:

```bash
make group c='create "Flat 4B" Yash Rohan Meera'
# prints http://localhost:8000/r/<invite> — open it, tap your name
```

To try it on phones on the same Wi-Fi, set `PUBLIC_BASE_URL=http://<your-laptop's-ip>:8000`
in `.env` before creating the group, so the links it prints point at your laptop.
Adding the room to a Home Screen needs HTTPS — a tunnel such as `ngrok http 8000`
does it.

`/readyz` will tell you what's still missing (database, API keys). Model
provider is configurable — `PLANNER_MODEL` and `CLASSIFIER_MODEL` take
`provider:model` strings. The defaults are OpenAI (`gpt-6.2-sol` plans,
`gpt-6-luna` classifies), so `OPENAI_API_KEY` is the only key you need; another
provider works by setting its model string and its key.

## Layout

```
potluck/    config · llm · logging · main (FastAPI) · worker (scheduler) · db
            room (people, tokens, live updates) · api · web (the room page) · agent
            swiggy (client, OAuth, and fake/ — the stand-in used under DRY_RUN)
            graph (the day-plan LangGraph: planner, Swiggy Food, nodes)
alembic/    async migrations
docker/     Dockerfile + entrypoint (web | worker | migrate)
docs/       the build plan
```

`CLAUDE.md` carries the working context — architecture, decisions, conventions.

## Roadmap

| # | | |
|---|---|---|
| 0 | Skeleton that deploys | ✅ |
| 1 | Web room: invite link, members, guests | ✅ |
| 2 | Swiggy MCP client + OAuth | ✅ |
| 3 | Fake Swiggy MCP server, dry-run everything | ✅ |
| 4 | The day-plan graph, with pause-and-confirm (order-in) | ✅ |
| 5 | Intent classifier + eval set | |
| 6 | Memory: per member and per group, "the usual" | |
| 7 | Deduplication, the evening nudge, first real order | |
| 7.5 | Pending splits, "Copy for Splitwise" | |
| 8 | Traces, docs, one-command self-host | |

Details and reasoning in [`docs/BUILD_PLAN.md`](docs/BUILD_PLAN.md).

## License

MIT.

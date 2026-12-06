# Real Swiggy tool schemas

`food.json`, `instamart.json` and `dineout.json` are recorded from the live
Swiggy MCP servers by:

```bash
make probe c="snapshot"
```

It needs a linked Swiggy account (`make auth`) and only lists tools — it never
calls one. Each file holds the tool names, descriptions and input schemas,
nothing about your account.

When a file is here, the fake serves Swiggy's own descriptions and schemas for
the tools it implements, and `tests/test_fake_swiggy.py` checks that every faked
tool exists on the real server with the same parameters. Re-run it when Swiggy
changes something and let the test tell you what moved.

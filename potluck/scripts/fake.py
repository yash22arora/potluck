"""Break the running app's fake Swiggy on purpose.

    make fake c="state"
    make fake c="fail checkout timeout_after_success"     # once
    make fake c="fail place_food_order server_error 3"    # three times
    make fake c="clear"                                   # drop all failures
    make fake c="out-of-stock m_raita sku_milk_1l"
    make fake c="upi pending"                             # or succeeds / fails
    make fake c="slot-taken 1120621930"
    make fake c="refuse Not permitted for this account"   # orders fail with that
    make fake c="refuse"                                  # ...and back to normal
    make fake c="reset"

Talks to the app at PUBLIC_BASE_URL (or http://localhost:8000), which must be
running with DRY_RUN=true. Failure kinds: timeout, timeout_after_success,
server_error, token_expired.
"""

import json
import sys

import httpx

from potluck.config import get_settings


def _request(argv: list[str]) -> tuple[str, str, dict | None] | None:
    if not argv:
        return None
    command, args = argv[0], argv[1:]
    if command == "state":
        return "GET", "/state", None
    if command == "reset":
        return "POST", "/reset", None
    if command == "clear":
        return "POST", "/clear-failures", None
    if command == "fail" and len(args) in (2, 3):
        times = int(args[2]) if len(args) == 3 else 1
        return "POST", "/fail", {"tool": args[0], "kind": args[1], "times": times}
    if command == "out-of-stock" and args:
        return "POST", "/out-of-stock", {"ids": args}
    if command == "upi" and len(args) == 1:
        return "POST", "/upi", {"mode": args[0]}
    if command == "slot-taken" and args:
        return "POST", "/slot-taken", {"slot_ids": [int(a) for a in args]}
    if command == "refuse":
        return "POST", "/refuse", {"reason": " ".join(args) or None}
    return None


def main() -> None:
    request = _request(sys.argv[1:])
    if request is None:
        print(__doc__)
        sys.exit(2)
    method, path, body = request
    base = (get_settings().public_base_url or "http://localhost:8000").rstrip("/")
    try:
        response = httpx.request(method, f"{base}/fake-swiggy{path}", json=body, timeout=10)
    except httpx.HTTPError as exc:
        print(f"Couldn't reach the app at {base}: {exc}. Is it running?", file=sys.stderr)
        sys.exit(1)
    if response.status_code == 404:
        print("The app has no fake Swiggy routes: it needs DRY_RUN=true and ENV other than prod.")
        sys.exit(1)
    print(json.dumps(response.json(), indent=2, ensure_ascii=False))
    sys.exit(0 if response.is_success else 1)


if __name__ == "__main__":
    main()

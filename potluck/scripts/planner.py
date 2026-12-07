"""Ask the real planner model one question, with no room, graph or Swiggy.

    make planner c="let's order biryani"

The probe for the model, the way `make probe` is the probe for Swiggy: if the
room says "I couldn't work that out", this shows the error the model's API
actually returned (status, type and message), not a friendly sentence.
Spends one or two small model calls.
"""

import asyncio
import sys

from potluck.config import get_settings
from potluck.graph.planner import Choice, LLMPlanner, Situation
from potluck.llm import missing_key_for
from potluck.swiggy.fake.world import RESTAURANTS

SAMPLE_MENU = [
    {"id": item[0], "name": item[1], "price": item[2], "veg": item[3], "category": item[4]}
    for item in RESTAURANTS[0]["menu"]
]


def _explain(exc: Exception) -> str:
    parts = [type(exc).__name__]
    for attr in ("status_code", "code", "type", "param"):
        value = getattr(exc, attr, None)
        if value:
            parts.append(f"{attr}={value}")
    body = getattr(exc, "body", None)
    message = body.get("message") if isinstance(body, dict) else None
    return f"{' '.join(parts)}\n  {message or exc}"


async def main(text: str) -> int:
    settings = get_settings()
    print(f"PLANNER_MODEL={settings.planner_model}")
    missing = missing_key_for("planner")
    if missing:
        print(f"Missing {missing} in .env.")
        return 1
    try:
        planner = LLMPlanner()
        understood = await planner.understand(
            Situation(transcript="", newest=f"Yash: {text}", headcount=2, open_proposal=None)
        )
    except Exception as exc:  # noqa: BLE001 — showing it is the point
        print(f"understand failed: {_explain(exc)}")
        return 1
    print(f"understand: {understood.model_dump(exclude_defaults=True)}")
    if understood.action != "propose":
        return 0
    try:
        selection = await planner.select(
            Choice(restaurant="Biryani Bros", menu=SAMPLE_MENU, request=understood, headcount=2)
        )
    except Exception as exc:  # noqa: BLE001
        print(f"select failed: {_explain(exc)}")
        return 1
    print(f"select: {[(p.menu_item_id, p.quantity) for p in selection.items]}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main(" ".join(sys.argv[1:]) or "let's order biryani")))

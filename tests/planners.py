"""A planner for tests: keyword rules instead of a model.

The graph only ever asks a planner two things, so a script can stand in for
the model and every test is fast, free and the same every time. Evals of the
real model are a separate thing (phase 5).
"""

from __future__ import annotations

from potluck.graph.planner import Choice, Pick, Selection, Situation, Understanding, Wanted


class ScriptedPlanner:
    def __init__(self):
        self.rules: list[tuple[str, Understanding]] = []
        self.seen: list[Situation] = []
        self.choices: list[Choice] = []
        self.fail_next = False

    def when(self, words: str, action: str = "propose", **fields) -> ScriptedPlanner:
        """If the newest message contains `words`, answer with this."""
        wanted = [w if isinstance(w, Wanted) else Wanted(dish=w) for w in fields.pop("wanted", [])]
        self.rules.append((words.casefold(), Understanding(action=action, wanted=wanted, **fields)))
        return self

    async def understand(self, situation: Situation) -> Understanding:
        self.seen.append(situation)
        if self.fail_next:
            self.fail_next = False
            raise RuntimeError("the model fell over")
        text = situation.newest.split(": ", 1)[-1].casefold()
        for words, understanding in self.rules:
            if words in text:
                return understanding
        return Understanding(action="ignore")

    async def select(self, choice: Choice) -> Selection:
        """One of each dish asked for per person (or the number asked for),
        added to the current cart when revising."""
        self.choices.append(choice)
        cart: dict[str, int] = {c["id"]: c["quantity"] for c in choice.current}
        for wanted in choice.request.wanted:
            words = wanted.dish.casefold().split()
            match = next(
                (m for m in choice.menu if all(w in m["name"].casefold() for w in words)), None
            )
            if match:
                quantity = wanted.quantity or (1 if choice.current else choice.headcount)
                cart[match["id"]] = cart.get(match["id"], 0) + quantity
        return Selection(items=[Pick(menu_item_id=i, quantity=q) for i, q in cart.items()])

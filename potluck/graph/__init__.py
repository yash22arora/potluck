"""The day-plan graph: one group's dinner for one evening, as a LangGraph.

The state is checkpointed in Postgres after every step, under the thread
`"{group_id}:{date}"`. When it needs a person (which address, Confirm, I've
paid) it pauses with `interrupt()`, and the process is free to die: the next
event in the room resumes it exactly where it stopped.

    planner.py  the two questions a model answers (what's wanted, what to cart)
    food.py     Swiggy Food calls, with Swiggy's "no" as an exception
    state.py    Plan (checkpointed) and Deps (runtime context, never stored)
    nodes.py    the nodes, and the diagram
    build.py    assembling the graph; the checkpointer's connection pool

Only order-in exists so far. Cooking (an Instamart basket) and eating out (a
Dineout table) follow the same shape.
"""

from potluck.graph.build import close_graph, get_graph


def thread_id(group_id: int, room_date) -> str:
    """One group's evening, per Swiggy mode. Switching between the fake,
    practice and live Swiggy starts a fresh plan, so a card made against one
    can never be confirmed against another: Swiggy places whatever is in the
    real cart, not what an old card shows."""
    from potluck.config import get_settings

    return f"{group_id}:{room_date.isoformat()}:{get_settings().swiggy_mode}"


__all__ = ["close_graph", "get_graph", "thread_id"]

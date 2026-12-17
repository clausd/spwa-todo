"""Today's List: the user's todo list for today, at most 5 items.

When today is full, new items go to the candidates: a pile waiting to be
planned into tomorrow. Anything can go there on purpose too (add with later).
The user sees how many are waiting in the evening email; right after it, the
oldest settle into tomorrow's list while it has room. The evening email also
closes today: todos can still be checked done, but new ones go to tomorrow.
Dates are in the user's own timezone.
"""
from __future__ import annotations

from spwa import mcp

from spwa_todo import models


def _todo(t: dict) -> dict:
    return {"id": t["id"], "title": t["title"], "done": bool(t["done"])}


@mcp.tool(scope="read")
def get_today(db, user) -> dict:
    """Today's list: each todo's id, title and whether it is done, how many
    slots are free, and how many candidates are waiting for tomorrow."""
    today = models.today_for(db, user["id"])
    lst = models.get_or_create_list(db, user["id"], today)
    todos = models.list_todos(db, lst["id"])
    return {
        "date": today.isoformat(),
        "todos": [_todo(t) for t in todos],
        "free_slots": models.MAX_TODOS_PER_DAY - len(todos),
        "candidates_waiting": models.count_candidates(db, user["id"]),
    }


@mcp.tool(scope="read")
def list_candidates(db, user) -> dict:
    """Items that didn't fit in a full day, oldest first, waiting to be planned into tomorrow."""
    return {"candidates": [{"id": c["id"], "title": c["title"]}
                           for c in models.list_candidates(db, user["id"])]}


@mcp.tool(scope="write")
def set_done(db, user, todo_id: int, done: bool = True) -> dict:
    """Mark a todo done (done=true) or not done (done=false). Use the id from get_today."""
    todo = models.set_done_for_user(db, todo_id, user["id"], done)
    if todo is None:
        raise mcp.ToolError(f"No todo with id {todo_id}")
    return _todo(todo)


@mcp.tool(scope="write")
def add(db, user, title: str, later: bool = False) -> dict:
    """Add something to do. It goes on today's list if there is a free slot;
    otherwise it becomes a candidate for tomorrow. later=true skips today.
    After the evening email today is closed: it goes onto tomorrow's list if
    there is room. The result says which."""
    title = title.strip()
    if not title:
        raise mcp.ToolError("The title is empty")
    where, item = models.add_for_user(db, user["id"], title, later)
    if where in ("today", "tomorrow"):
        return {"added_to": where, "todo": _todo(item)}
    return {"added_to": "candidates", "candidate": {"id": item["id"], "title": item["title"]},
            "candidates_waiting": models.count_candidates(db, user["id"])}

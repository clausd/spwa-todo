"""Data access for daily lists — thin SQL helpers on top of spwa.db."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import text
from sqlalchemy.engine import Connection


MAX_TODOS_PER_DAY = 5


# ── user preferences (timezone, morning/evening hours) ───────────────────────

def get_prefs(conn: Connection, user_id: int) -> dict[str, Any]:
    row = conn.execute(
        text("SELECT user_id, timezone, morning_hour, evening_hour FROM user_prefs WHERE user_id = :u"),
        {"u": user_id},
    ).mappings().first()
    if row:
        return dict(row)
    # default row (not persisted until first update)
    return {"user_id": user_id, "timezone": "UTC", "morning_hour": 7, "evening_hour": 20}


def set_timezone(conn: Connection, user_id: int, tz: str) -> None:
    conn.execute(text("""
        INSERT INTO user_prefs (user_id, timezone)
        VALUES (:u, :tz)
        ON CONFLICT (user_id) DO UPDATE SET timezone = EXCLUDED.timezone, updated_at = CURRENT_TIMESTAMP
    """), {"u": user_id, "tz": tz})


def today_in_tz(tz_name: str) -> date:
    try:
        tz = ZoneInfo(tz_name)
    except ZoneInfoNotFoundError:
        tz = ZoneInfo("UTC")
    return datetime.now(tz).date()


def today_for(conn: Connection, user_id: int) -> date:
    """Today's date in the user's own timezone."""
    return today_in_tz(get_prefs(conn, user_id)["timezone"])


# ── daily list ───────────────────────────────────────────────────────────────

def get_or_create_list(conn: Connection, user_id: int, d: date) -> dict[str, Any]:
    row = conn.execute(
        text("SELECT * FROM daily_lists WHERE user_id = :u AND list_date = :d"),
        {"u": user_id, "d": d},
    ).mappings().first()
    if row:
        return dict(row)
    new_id = conn.execute(text("""
        INSERT INTO daily_lists (user_id, list_date) VALUES (:u, :d) RETURNING id
    """), {"u": user_id, "d": d}).scalar()
    row = conn.execute(
        text("SELECT * FROM daily_lists WHERE id = :i"), {"i": new_id},
    ).mappings().first()
    return dict(row)


def get_list_by_id(conn: Connection, list_id: int, user_id: int) -> dict[str, Any] | None:
    row = conn.execute(
        text("SELECT * FROM daily_lists WHERE id = :i AND user_id = :u"),
        {"i": list_id, "u": user_id},
    ).mappings().first()
    return dict(row) if row else None


def list_todos(conn: Connection, list_id: int) -> list[dict[str, Any]]:
    rows = conn.execute(
        text("SELECT * FROM daily_todos WHERE daily_list_id = :l ORDER BY position"),
        {"l": list_id},
    ).mappings().all()
    return [dict(r) for r in rows]


def add_todo(conn: Connection, list_id: int, title: str) -> dict[str, Any]:
    closed = conn.execute(text("SELECT evening_sent_at FROM daily_lists WHERE id = :l"),
                          {"l": list_id}).scalar()
    if closed is not None:
        raise ValueError("this day is closed: add it for tomorrow")
    used = [t["position"] for t in list_todos(conn, list_id)]
    if len(used) >= MAX_TODOS_PER_DAY:
        raise ValueError(f"max {MAX_TODOS_PER_DAY} todos per day")
    next_pos = next(p for p in range(1, MAX_TODOS_PER_DAY + 1) if p not in used)
    new_id = conn.execute(text("""
        INSERT INTO daily_todos (daily_list_id, position, title)
        VALUES (:l, :p, :t) RETURNING id
    """), {"l": list_id, "p": next_pos, "t": title.strip()}).scalar()
    row = conn.execute(
        text("SELECT * FROM daily_todos WHERE id = :i"), {"i": new_id},
    ).mappings().first()
    return dict(row)


def update_todo(conn: Connection, todo_id: int, list_id: int, *,
                title: str | None = None, done: bool | None = None) -> dict[str, Any] | None:
    row = conn.execute(
        text("SELECT * FROM daily_todos WHERE id = :i AND daily_list_id = :l"),
        {"i": todo_id, "l": list_id},
    ).mappings().first()
    if not row:
        return None

    sets, params = [], {"i": todo_id}
    if title is not None:
        sets.append("title = :t"); params["t"] = title.strip()
    if done is not None:
        sets.append("done = :d"); params["d"] = 1 if done else 0
        sets.append("completed_at = " + ("CURRENT_TIMESTAMP" if done else "NULL"))
    if sets:
        conn.execute(text(f"UPDATE daily_todos SET {', '.join(sets)} WHERE id = :i"), params)
    row = conn.execute(
        text("SELECT * FROM daily_todos WHERE id = :i"), {"i": todo_id},
    ).mappings().first()
    return dict(row)


def delete_todo(conn: Connection, todo_id: int, list_id: int) -> bool:
    result = conn.execute(
        text("DELETE FROM daily_todos WHERE id = :i AND daily_list_id = :l"),
        {"i": todo_id, "l": list_id},
    )
    return result.rowcount > 0


def set_done_for_user(conn: Connection, todo_id: int, user_id: int, done: bool) -> dict[str, Any] | None:
    """Mark any of the user's todos done or not done, whichever day it is on."""
    row = conn.execute(text("""
        SELECT t.daily_list_id FROM daily_todos t
        JOIN daily_lists l ON l.id = t.daily_list_id
        WHERE t.id = :i AND l.user_id = :u
    """), {"i": todo_id, "u": user_id}).mappings().first()
    if not row:
        return None
    return update_todo(conn, todo_id, row["daily_list_id"], done=done)


def set_reflection(conn: Connection, list_id: int, user_id: int, reflection: str) -> bool:
    result = conn.execute(text("""
        UPDATE daily_lists SET reflection = :r
        WHERE id = :i AND user_id = :u
    """), {"r": reflection, "i": list_id, "u": user_id})
    return result.rowcount > 0


def history(conn: Connection, user_id: int, *,
            limit: int = 30, before: date | None = None) -> list[dict[str, Any]]:
    """Return up to `limit` daily lists ordered newest-first, each with its todos."""
    params: dict[str, Any] = {"u": user_id, "lim": limit}
    where = "user_id = :u"
    if before is not None:
        where += " AND list_date < :b"
        params["b"] = before
    lists = conn.execute(text(f"""
        SELECT * FROM daily_lists WHERE {where}
        ORDER BY list_date DESC LIMIT :lim
    """), params).mappings().all()
    out = []
    for lst in lists:
        d = dict(lst)
        d["todos"] = list_todos(conn, d["id"])
        out.append(d)
    return out


# ── candidates (overflow from full days) ─────────────────────────────────────

def list_candidates(conn: Connection, user_id: int) -> list[dict[str, Any]]:
    rows = conn.execute(text("""
        SELECT id, title, created_at FROM candidates
        WHERE user_id = :u ORDER BY created_at, id
    """), {"u": user_id}).mappings().all()
    return [dict(r) for r in rows]


def count_candidates(conn: Connection, user_id: int) -> int:
    return conn.execute(text("SELECT count(*) FROM candidates WHERE user_id = :u"),
                        {"u": user_id}).scalar()


def add_candidate(conn: Connection, user_id: int, title: str) -> dict[str, Any]:
    row = conn.execute(text("""
        INSERT INTO candidates (user_id, title) VALUES (:u, :t)
        RETURNING id, title, created_at
    """), {"u": user_id, "t": title.strip()}).mappings().first()
    return dict(row)


def delete_candidate(conn: Connection, candidate_id: int, user_id: int) -> bool:
    result = conn.execute(text("DELETE FROM candidates WHERE id = :i AND user_id = :u"),
                          {"i": candidate_id, "u": user_id})
    return result.rowcount > 0


def move_candidate(conn: Connection, candidate_id: int, user_id: int,
                   list_id: int) -> dict[str, Any] | None:
    """Move a candidate into a day's list. None if it isn't the user's;
    ValueError (from add_todo) if the day is full, leaving the candidate in place."""
    row = conn.execute(text("SELECT title FROM candidates WHERE id = :i AND user_id = :u"),
                       {"i": candidate_id, "u": user_id}).mappings().first()
    if not row:
        return None
    todo = add_todo(conn, list_id, row["title"])
    delete_candidate(conn, candidate_id, user_id)
    return todo


def add_for_user(conn: Connection, user_id: int, title: str, later: bool = False) -> tuple[str, dict[str, Any]]:
    """Add to today's list if there's a free slot, otherwise to the candidates.
    later skips today. Once the evening email has closed today, it's tomorrow's
    turn: onto its list if there's room. Returns ("today" | "tomorrow", todo)
    or ("candidates", candidate)."""
    today = today_for(conn, user_id)
    lst = get_or_create_list(conn, user_id, today)
    if lst["evening_sent_at"] is not None:
        lst = get_or_create_list(conn, user_id, today + timedelta(days=1))
        if len(list_todos(conn, lst["id"])) < MAX_TODOS_PER_DAY:
            return "tomorrow", add_todo(conn, lst["id"], title)
    elif not later and len(list_todos(conn, lst["id"])) < MAX_TODOS_PER_DAY:
        return "today", add_todo(conn, lst["id"], title)
    return "candidates", add_candidate(conn, user_id, title)


def settle_candidates(conn: Connection, user_id: int, d: date) -> list[dict[str, Any]]:
    """Move candidates, oldest first, into d's list while it has room. Returns the new todos."""
    lst = get_or_create_list(conn, user_id, d)
    free = MAX_TODOS_PER_DAY - len(list_todos(conn, lst["id"]))
    return [move_candidate(conn, c["id"], user_id, lst["id"]) for c in list_candidates(conn, user_id)[:max(free, 0)]]


# ── cron support ─────────────────────────────────────────────────────────────

@dataclass
class UserTz:
    user_id: int
    username: str
    email: str
    timezone: str
    morning_hour: int
    evening_hour: int


def all_users_with_tz(conn: Connection) -> list[UserTz]:
    rows = conn.execute(text("""
        SELECT u.id, u.username, u.email,
               COALESCE(p.timezone, 'UTC')    AS timezone,
               COALESCE(p.morning_hour, 7)    AS morning_hour,
               COALESCE(p.evening_hour, 20)   AS evening_hour
        FROM   _auth u
        LEFT JOIN user_prefs p ON p.user_id = u.id
        WHERE  u.email IS NOT NULL AND u.email_verified = 1
    """)).mappings().all()
    return [UserTz(user_id=r["id"], username=r["username"], email=r["email"],
                   timezone=r["timezone"], morning_hour=r["morning_hour"],
                   evening_hour=r["evening_hour"]) for r in rows]


def mark_morning_sent(conn: Connection, list_id: int) -> None:
    conn.execute(text(
        "UPDATE daily_lists SET morning_sent_at = CURRENT_TIMESTAMP WHERE id = :i"
    ), {"i": list_id})


def mark_evening_sent(conn: Connection, list_id: int) -> None:
    conn.execute(text(
        "UPDATE daily_lists SET evening_sent_at = CURRENT_TIMESTAMP WHERE id = :i"
    ), {"i": list_id})

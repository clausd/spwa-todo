"""Data access for daily lists — thin SQL helpers on top of spwa.db."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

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

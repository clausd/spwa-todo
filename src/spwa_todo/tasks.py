"""Scheduled tasks for spwa-todo.

Cron runs `send_hourly_prompts` every hour. It walks all verified users,
inspects their timezone + morning/evening hours, and sends whichever emails
are due for that user's local hour (and haven't been sent yet today).
After the evening email, the candidates settle into tomorrow's list where
there's room.

All email content lives under `email_templates/*.txt` — see the app README
for the variable reference and the local-dev testing loop.
"""
from __future__ import annotations

import os
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from spwa import db, mail

from spwa_todo import models


BASE_DIR = Path(__file__).resolve().parent.parent.parent
EMAIL_DIR = BASE_DIR / "email_templates"


def _app_url() -> str:
    """Public URL for the app — used in email links."""
    domain = os.environ.get("SPWA_APP_DOMAIN", "")
    if domain:
        return f"https://{domain}"
    return os.environ.get("SPWA_APP_URL", "http://localhost:3001")


def _app_name() -> str:
    return os.environ.get("SPWA_APP_NAME", "Today's List")


def _user_now(tz_name: str) -> datetime:
    try:
        tz = ZoneInfo(tz_name)
    except ZoneInfoNotFoundError:
        tz = ZoneInfo("UTC")
    return datetime.now(tz)


def send_hourly_prompts() -> None:
    """Called hourly by cron; dispatches morning/evening emails to whoever is due."""
    engine, _ = db.make_engine()
    with engine.begin() as conn:
        for u in models.all_users_with_tz(conn):
            local = _user_now(u.timezone)
            today = local.date()
            lst = models.get_or_create_list(conn, u.user_id, today)
            todos = models.list_todos(conn, lst["id"])

            if local.hour == u.morning_hour and lst["morning_sent_at"] is None:
                _send_morning(u, todos, local)
                models.mark_morning_sent(conn, lst["id"])

            if local.hour == u.evening_hour and lst["evening_sent_at"] is None:
                _send_evening(u, todos, models.list_candidates(conn, u.user_id))
                models.mark_evening_sent(conn, lst["id"])
                models.settle_candidates(conn, u.user_id, today + timedelta(days=1))


def _render_todo_list(todos: list[dict]) -> str:
    """Format the todo list as plaintext for email bodies."""
    if not todos:
        return "  (no todos yet — plan your day!)"
    return "\n".join(
        f"  {'☑' if t['done'] else '☐'} {t['title']}"
        for t in todos
    )


def _send_morning(u: models.UserTz, todos: list[dict], local_now: datetime) -> None:
    mail.send_template(
        to=u.email,
        template_path=EMAIL_DIR / "morning.txt",
        vars={
            "app_name": _app_name(),
            "username": u.username,
            "date": local_now.strftime("%A, %b %-d"),
            "todo_list": _render_todo_list(todos),
            "app_url": _app_url(),
        },
    )


def _render_candidates(candidates: list[dict]) -> str:
    if not candidates:
        return "No candidates waiting."
    lines = "\n".join(f"  · {c['title']}" for c in candidates)
    return f"Waiting as candidates for tomorrow:\n{lines}"


def _send_evening(u: models.UserTz, todos: list[dict], candidates: list[dict]) -> None:
    done = sum(1 for t in todos if t["done"])
    total = len(todos)
    mail.send_template(
        to=u.email,
        template_path=EMAIL_DIR / "evening.txt",
        vars={
            "app_name": _app_name(),
            "username": u.username,
            "done_count": done,
            "total_count": total,
            "candidate_count": len(candidates),
            "candidate_list": _render_candidates(candidates),
            "app_url": _app_url(),
            "tomorrow_url": f"{_app_url()}/#/tomorrow",
        },
    )

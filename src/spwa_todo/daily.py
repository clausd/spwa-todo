"""HTTP routes for the daily-list app."""
from __future__ import annotations

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.engine import Connection

from spwa_todo import models


def _today_in_tz(tz_name: str) -> date:
    try:
        tz = ZoneInfo(tz_name)
    except ZoneInfoNotFoundError:
        tz = ZoneInfo("UTC")
    return datetime.now(tz).date()


def _err(msg: str, status: int = 400) -> JSONResponse:
    return JSONResponse({"error": msg}, status_code=status)


def _parse_date(s: str) -> date:
    try:
        return date.fromisoformat(s)
    except ValueError:
        raise HTTPException(400, "expected YYYY-MM-DD")


def router(get_db, get_current_user) -> APIRouter:
    r = APIRouter(tags=["daily"])

    # ── user prefs ───────────────────────────────────────────────────────────

    @r.get("/me")
    async def me(user=Depends(get_current_user), db: Connection = Depends(get_db)):
        prefs = models.get_prefs(db, user["id"])
        return {"username": user["username"], "email": user["email"], **prefs}

    @r.post("/me/timezone")
    async def set_tz(request: Request,
                     user=Depends(get_current_user),
                     db: Connection = Depends(get_db)):
        body = await request.json()
        tz = (body.get("timezone") or "").strip()
        try:
            ZoneInfo(tz)
        except (ZoneInfoNotFoundError, ValueError):
            return _err("unknown IANA timezone", 400)
        models.set_timezone(db, user["id"], tz)
        return {"ok": 1, "timezone": tz}

    # ── day view (today / tomorrow / arbitrary date) ─────────────────────────

    def _lookup_day(db: Connection, user, day_spec: str) -> dict:
        prefs = models.get_prefs(db, user["id"])
        today = _today_in_tz(prefs["timezone"])
        if day_spec == "today":
            d = today
        elif day_spec == "tomorrow":
            d = today + timedelta(days=1)
        else:
            d = _parse_date(day_spec)
        lst = models.get_or_create_list(db, user["id"], d)
        lst["todos"] = models.list_todos(db, lst["id"])
        return lst

    @r.get("/day/{day_spec}")
    async def get_day(day_spec: str,
                      user=Depends(get_current_user),
                      db: Connection = Depends(get_db)):
        return _lookup_day(db, user, day_spec)

    @r.post("/day/{day_spec}/todos")
    async def add_day_todo(day_spec: str, request: Request,
                           user=Depends(get_current_user),
                           db: Connection = Depends(get_db)):
        body = await request.json()
        title = (body.get("title") or "").strip()
        if not title:
            return _err("title required", 400)
        lst = _lookup_day(db, user, day_spec)
        try:
            todo = models.add_todo(db, lst["id"], title)
        except ValueError as e:
            return _err(str(e), 409)
        return JSONResponse(jsonable_encoder(todo), status_code=201)

    @r.put("/day/{day_spec}/todos/{todo_id}")
    async def update_day_todo(day_spec: str, todo_id: int, request: Request,
                              user=Depends(get_current_user),
                              db: Connection = Depends(get_db)):
        body = await request.json()
        lst = _lookup_day(db, user, day_spec)
        updated = models.update_todo(db, todo_id, lst["id"],
                                     title=body.get("title"),
                                     done=body.get("done") if "done" in body else None)
        return updated or _err("not found", 404)

    @r.delete("/day/{day_spec}/todos/{todo_id}")
    async def delete_day_todo(day_spec: str, todo_id: int,
                              user=Depends(get_current_user),
                              db: Connection = Depends(get_db)):
        lst = _lookup_day(db, user, day_spec)
        ok = models.delete_todo(db, todo_id, lst["id"])
        return {"deleted": todo_id} if ok else _err("not found", 404)

    @r.post("/day/{day_spec}/reflection")
    async def save_reflection(day_spec: str, request: Request,
                              user=Depends(get_current_user),
                              db: Connection = Depends(get_db)):
        body = await request.json()
        reflection = body.get("reflection", "")
        lst = _lookup_day(db, user, day_spec)
        models.set_reflection(db, lst["id"], user["id"], reflection)
        return {"ok": 1}

    @r.post("/day/{day_spec}/promote/{source_todo_id}")
    async def promote(day_spec: str, source_todo_id: int,
                      user=Depends(get_current_user),
                      db: Connection = Depends(get_db)):
        """Copy an existing todo (past or future) into this day's list."""
        src = db.execute(text("""
            SELECT t.title FROM daily_todos t
            JOIN daily_lists l ON l.id = t.daily_list_id
            WHERE t.id = :i AND l.user_id = :u
        """), {"i": source_todo_id, "u": user["id"]}).mappings().first()
        if not src:
            return _err("source todo not found", 404)
        lst = _lookup_day(db, user, day_spec)
        try:
            todo = models.add_todo(db, lst["id"], src["title"])
        except ValueError as e:
            return _err(str(e), 409)
        return JSONResponse(jsonable_encoder(todo), status_code=201)

    # ── history ──────────────────────────────────────────────────────────────

    @r.get("/history")
    async def get_history(limit: int = 30, before: str | None = None,
                          user=Depends(get_current_user),
                          db: Connection = Depends(get_db)):
        limit = max(1, min(limit, 90))
        b = _parse_date(before) if before else None
        return {"data": models.history(db, user["id"], limit=limit, before=b)}

    return r

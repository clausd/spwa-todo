"""HTTP routes for the daily-list app.

Routes are plain `def`: their db work runs in FastAPI's thread pool instead of
blocking the event loop.
"""
from __future__ import annotations

from datetime import date, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Depends, HTTPException
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.engine import Connection

from spwa.web import json_body

from spwa_todo import models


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
    def me(user=Depends(get_current_user), db: Connection = Depends(get_db)):
        prefs = models.get_prefs(db, user["id"])
        return {"username": user["username"], "email": user["email"], **prefs}

    @r.post("/me/timezone")
    def set_tz(body: dict | None = Depends(json_body),
                     user=Depends(get_current_user),
                     db: Connection = Depends(get_db)):
        if body is None:
            return _err("JSON body required", 400)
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
        today = models.today_in_tz(prefs["timezone"])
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
    def get_day(day_spec: str,
                      user=Depends(get_current_user),
                      db: Connection = Depends(get_db)):
        return _lookup_day(db, user, day_spec)

    @r.post("/day/{day_spec}/todos")
    def add_day_todo(day_spec: str, body: dict | None = Depends(json_body),
                           user=Depends(get_current_user),
                           db: Connection = Depends(get_db)):
        if body is None:
            return _err("JSON body required", 400)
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
    def update_day_todo(day_spec: str, todo_id: int, body: dict | None = Depends(json_body),
                              user=Depends(get_current_user),
                              db: Connection = Depends(get_db)):
        if body is None:
            return _err("JSON body required", 400)
        lst = _lookup_day(db, user, day_spec)
        updated = models.update_todo(db, todo_id, lst["id"],
                                     title=body.get("title"),
                                     done=body.get("done") if "done" in body else None)
        return updated or _err("not found", 404)

    @r.delete("/day/{day_spec}/todos/{todo_id}")
    def delete_day_todo(day_spec: str, todo_id: int,
                              user=Depends(get_current_user),
                              db: Connection = Depends(get_db)):
        lst = _lookup_day(db, user, day_spec)
        ok = models.delete_todo(db, todo_id, lst["id"])
        return {"deleted": todo_id} if ok else _err("not found", 404)

    @r.post("/day/{day_spec}/reflection")
    def save_reflection(day_spec: str, body: dict | None = Depends(json_body),
                              user=Depends(get_current_user),
                              db: Connection = Depends(get_db)):
        if body is None:
            return _err("JSON body required", 400)
        reflection = body.get("reflection", "")
        lst = _lookup_day(db, user, day_spec)
        models.set_reflection(db, lst["id"], user["id"], reflection)
        return {"ok": 1}

    @r.post("/day/{day_spec}/promote/{source_todo_id}")
    def promote(day_spec: str, source_todo_id: int,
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

    # ── candidates ───────────────────────────────────────────────────────────

    @r.get("/candidates")
    def get_candidates(user=Depends(get_current_user), db: Connection = Depends(get_db)):
        return {"data": models.list_candidates(db, user["id"])}

    @r.post("/candidates", status_code=201)
    def add_candidate(body: dict | None = Depends(json_body),
                      user=Depends(get_current_user),
                      db: Connection = Depends(get_db)):
        title = ((body or {}).get("title") or "").strip()
        if not title:
            return _err("title required", 400)
        return JSONResponse(jsonable_encoder(models.add_candidate(db, user["id"], title)),
                            status_code=201)

    @r.delete("/candidates/{candidate_id}")
    def delete_candidate(candidate_id: int,
                         user=Depends(get_current_user),
                         db: Connection = Depends(get_db)):
        ok = models.delete_candidate(db, candidate_id, user["id"])
        return {"deleted": candidate_id} if ok else _err("not found", 404)

    @r.post("/day/{day_spec}/candidates/{candidate_id}")
    def move_candidate(day_spec: str, candidate_id: int,
                       user=Depends(get_current_user),
                       db: Connection = Depends(get_db)):
        """Move a candidate into this day's list (409 if the day is full)."""
        lst = _lookup_day(db, user, day_spec)
        try:
            todo = models.move_candidate(db, candidate_id, user["id"], lst["id"])
        except ValueError as e:
            return _err(str(e), 409)
        if todo is None:
            return _err("not found", 404)
        return JSONResponse(jsonable_encoder(todo), status_code=201)

    # ── history ──────────────────────────────────────────────────────────────

    @r.get("/history")
    def get_history(limit: int = 30, before: str | None = None,
                          user=Depends(get_current_user),
                          db: Connection = Depends(get_db)):
        limit = max(1, min(limit, 90))
        b = _parse_date(before) if before else None
        return {"data": models.history(db, user["id"], limit=limit, before=b)}

    return r

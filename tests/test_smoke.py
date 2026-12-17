"""End-to-end smoke test for spwa-todo.

Spins the app up in-process against a throwaway postgres database, walks a
user through every documented endpoint, and asserts each returns the shape
we expect. Also cross-checks every literal path the frontend fetches against
the backend's openapi schema — the exact class of regression that shipped as
the `/log → 404` bug (`replace_all` clobbered `api('/history')` → `api('/log')`
and the failure was invisible because the log view swallowed the 404).

Requires: local postgres reachable via peer auth (`createdb`/`dropdb`/`psql`
against the current unix user). The test creates `spwa_todo_smoke` and drops
it at teardown.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest


BASE_DIR = Path(__file__).resolve().parent.parent
SPWA_SRC = Path(os.environ.get("SPWA_SOURCE", BASE_DIR.parent / "spwa"))
DB_NAME = "spwa_todo_smoke"


def _run(*args: str) -> None:
    r = subprocess.run(args, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"{args[0]} failed: {r.stderr.strip() or r.stdout.strip()}")


def _load_schema() -> None:
    subprocess.run(["dropdb", "--if-exists", DB_NAME], check=False, capture_output=True)
    _run("createdb", DB_NAME)
    fw = SPWA_SRC / "src" / "spwa" / "sql" / "framework-postgres.sql"
    _run("psql", DB_NAME, "-v", "ON_ERROR_STOP=1", "-f", str(fw))
    for m in sorted((BASE_DIR / "migrations").glob("*.sql")):
        _run("psql", DB_NAME, "-v", "ON_ERROR_STOP=1", "-f", str(m))


@pytest.fixture(scope="session")
def client():
    _load_schema()
    mail_log = tempfile.NamedTemporaryFile(suffix=".log", delete=False)
    mail_log.close()
    Path(mail_log.name).unlink(missing_ok=True)  # start empty; touched on first send

    os.environ["DATABASE_URL"] = f"postgresql:///{DB_NAME}"
    os.environ["SPWA_IDENTITY_REQUIRE_VERIFICATION"] = "0"
    os.environ["SPWA_MAIL_LOG"] = mail_log.name
    os.environ["SPWA_APP_NAME"] = "Today's List"
    os.environ["SPWA_APP_DOMAIN"] = "smoke.local"

    # Import AFTER env setup — main.py reads env at module load.
    sys.path.insert(0, str(BASE_DIR / "src"))
    from spwa_todo.main import app
    from starlette.testclient import TestClient
    tc = TestClient(app)
    tc.mail_log = mail_log.name        # type: ignore[attr-defined]
    yield tc
    subprocess.run(["dropdb", "--if-exists", DB_NAME], check=False, capture_output=True)
    Path(mail_log.name).unlink(missing_ok=True)


def test_full_daily_flow(client):
    """Walk a user through the whole daily-list flow. Every step asserted."""
    # Register — with SPWA_IDENTITY_REQUIRE_VERIFICATION=0 the account is usable immediately.
    r = client.post("/register", json={
        "username": "smoke", "email": "smoke@test.local", "password": "letsdothis",
    })
    assert r.status_code == 201, r.text

    # Verification email captured in the log — proves the mail pipeline fires.
    log_content = Path(client.mail_log).read_text()
    assert "Subject: Verify your Today's List account" in log_content
    assert "smoke@test.local" in log_content

    # Log in
    r = client.post("/login", json={"username": "smoke", "password": "letsdothis"})
    assert r.status_code == 200, r.text
    H = {"Authorization": f"Bearer {r.json()['token']}"}

    # /me + timezone
    r = client.get("/me", headers=H)
    assert r.status_code == 200
    assert r.json()["username"] == "smoke"

    r = client.post("/me/timezone", json={"timezone": "Europe/Rome"}, headers=H)
    assert r.status_code == 200 and r.json()["timezone"] == "Europe/Rome"

    # /day/today (auto-creates the daily_list row)
    r = client.get("/day/today", headers=H)
    assert r.status_code == 200
    assert r.json()["todos"] == []

    # Add a todo
    r = client.post("/day/today/todos", json={"title": "smoke todo"}, headers=H)
    assert r.status_code == 201
    tid = r.json()["id"]

    # Toggle done
    r = client.put(f"/day/today/todos/{tid}", json={"done": True}, headers=H)
    assert r.status_code == 200 and r.json()["done"] == 1

    # Reflection
    r = client.post("/day/today/reflection", json={"reflection": "solid"}, headers=H)
    assert r.status_code == 200

    # Tomorrow (auto-creates too)
    assert client.get("/day/tomorrow", headers=H).status_code == 200

    # /history — the endpoint the /log→404 regression missed
    r = client.get("/history", headers=H)
    assert r.status_code == 200
    assert len(r.json()["data"]) >= 1

    # Delete
    assert client.delete(f"/day/today/todos/{tid}", headers=H).status_code == 200

    # Max-5 enforcement
    for i in range(5):
        r = client.post("/day/today/todos", json={"title": f"t{i}"}, headers=H)
        assert r.status_code == 201, f"todo #{i + 1} failed: {r.text}"
    r = client.post("/day/today/todos", json={"title": "sixth"}, headers=H)
    assert r.status_code == 409, "6th todo should be rejected"

    # Logout
    assert client.post("/logout", headers=H).status_code == 200


def test_all_frontend_api_paths_exist_on_backend(client):
    """Every literal path the JS uses in api('/…') must resolve to some
    documented backend endpoint. This is the guard that would have caught the
    /log→404 regression at test time instead of in a user's browser."""
    html = (BASE_DIR / "static" / "index.html").read_text()
    literals = set(re.findall(r"api\(['\"](/[a-zA-Z0-9_\-/{}]+)", html))
    assert literals, "no api('/...') calls found — did the frontend loader change?"

    schema = client.get("/openapi.json").json()
    documented = set(schema["paths"].keys())

    def matches(path: str) -> bool:
        # Either an exact-path route, or a route whose path continues past ours
        # at a '/' boundary (so '/log' doesn't spuriously match '/login').
        for doc in documented:
            if doc == path:
                return True
            if doc.startswith(path.rstrip("/") + "/"):
                return True
        return False

    unmatched = sorted(p for p in literals if not matches(p))
    assert not unmatched, (
        f"frontend calls api(...) with paths that don't match any backend endpoint: "
        f"{unmatched}\ndocumented: {sorted(documented)}"
    )


def _rpc(client, token, method, params=None):
    r = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}},
                    headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200, r.text
    return r.json()


def _tool(client, token, name, **arguments):
    res = _rpc(client, token, "tools/call", {"name": name, "arguments": arguments})["result"]
    assert res["isError"] is False, res
    return res["structuredContent"]


def test_agent_tools_and_candidates(client):
    """The MCP tools an agent uses: list today, add (overflow → candidates), set done.
    Then the candidates in the UI routes, and the count in the evening email."""
    from datetime import datetime, timezone
    from sqlalchemy import text
    from spwa_todo import main, tasks

    client.post("/register", json={"username": "agent", "email": "agent@test.local",
                                   "password": "letsdothis"})
    H = {"Authorization": f"Bearer {client.post('/login', json={'username': 'agent', 'password': 'letsdothis'}).json()['token']}"}
    token = client.post("/api-tokens", json={"name": "claude"}, headers=H).json()["token"]
    read_token = client.post("/api-tokens", json={"name": "peek", "scope": "read"}, headers=H).json()["token"]

    tools = {t["name"] for t in _rpc(client, token, "tools/list")["result"]["tools"]}
    assert tools == {"get_today", "list_candidates", "set_done", "add"}
    assert {t["name"] for t in _rpc(client, read_token, "tools/list")["result"]["tools"]} == {
        "get_today", "list_candidates"}

    today = _tool(client, token, "get_today")
    assert today["todos"] == [] and today["free_slots"] == 5 and today["candidates_waiting"] == 0

    for i in range(5):
        assert _tool(client, token, "add", title=f"job {i}")["added_to"] == "today"
    over = _tool(client, token, "add", title="overflow one")
    assert over["added_to"] == "candidates" and over["candidates_waiting"] == 1
    _tool(client, token, "add", title="overflow two")

    today = _tool(client, token, "get_today")
    assert today["free_slots"] == 0 and today["candidates_waiting"] == 2
    first = today["todos"][0]["id"]
    assert _tool(client, token, "set_done", todo_id=first)["done"] is True
    assert _tool(client, token, "set_done", todo_id=first, done=False)["done"] is False
    _tool(client, token, "set_done", todo_id=first)
    res = _rpc(client, token, "tools/call", {"name": "set_done", "arguments": {"todo_id": 999999}})
    assert res["result"]["isError"] is True

    assert [c["title"] for c in _tool(client, token, "list_candidates")["candidates"]] == [
        "overflow one", "overflow two"]

    # UI routes: today is full, so moving a candidate there is refused; tomorrow takes it.
    cands = client.get("/candidates", headers=H).json()["data"]
    assert client.post(f"/day/today/candidates/{cands[0]['id']}", headers=H).status_code == 409
    r = client.post(f"/day/tomorrow/candidates/{cands[0]['id']}", headers=H)
    assert r.status_code == 201 and r.json()["title"] == "overflow one"
    assert client.post("/candidates", json={"title": "by hand"}, headers=H).status_code == 201
    assert len(client.get("/candidates", headers=H).json()["data"]) == 2
    later = _tool(client, token, "add", title="later one", later=True)
    assert later["added_to"] == "candidates" and later["candidates_waiting"] == 3

    # Evening email: due now, so the hourly task sends it with the count in the subject.
    hour = datetime.now(timezone.utc).hour
    with main.engine.begin() as c:
        uid = c.execute(text("SELECT id FROM _auth WHERE username = 'agent'")).scalar()
        c.execute(text("UPDATE _auth SET email_verified = 1 WHERE id = :u"), {"u": uid})  # only verified users get mail
        c.execute(text("""INSERT INTO user_prefs (user_id, timezone, morning_hour, evening_hour)
                          VALUES (:u, 'UTC', :m, :e)"""), {"u": uid, "m": (hour + 12) % 24, "e": hour})
    tasks.send_hourly_prompts()
    sent = Path(client.mail_log).read_text().split("=====")
    evening = next(m for m in sent if "To:      agent@test.local" in m and "how did today go" in m)
    assert "Subject: 3 waiting for tomorrow — how did today go?" in evening
    assert "You finished 1 of 5 today." in evening
    assert "  · overflow two\n  · by hand\n  · later one" in evening

    # Right after it, the candidates settle into tomorrow, oldest first, while there's room.
    tomorrow = client.get("/day/tomorrow", headers=H).json()
    assert [t["title"] for t in tomorrow["todos"]] == ["overflow one", "overflow two", "by hand", "later one"]
    assert client.get("/candidates", headers=H).json()["data"] == []

    # The email closed today: still checkable, but new todos go onto tomorrow, then to the pile when full.
    assert client.get("/day/today", headers=H).json()["evening_sent_at"] is not None
    assert _tool(client, token, "set_done", todo_id=first, done=False)["done"] is False
    with main.engine.begin() as c:  # a free slot today, to show it stays shut
        c.execute(text("DELETE FROM daily_todos WHERE id = :i"), {"i": first})
    r = client.post("/day/today/todos", json={"title": "too late"}, headers=H)
    assert r.status_code == 409 and "closed" in r.json()["error"]
    after = _tool(client, token, "add", title="after hours")
    assert after["added_to"] == "tomorrow" and after["todo"]["title"] == "after hours"
    assert _tool(client, token, "add", title="no room", later=True)["added_to"] == "candidates"


def test_forgotten_password_via_magic_link(client):
    """Lost password: request an email link, sign in with it, set a new password."""
    client.post("/register", json={"username": "forgetful", "email": "forgetful@test.local",
                                   "password": "long-forgotten"})
    r = client.post("/magic/request", json={"email": "forgetful@test.local"})
    assert r.status_code == 202

    mail = Path(client.mail_log).read_text()
    assert "Subject: Your Today's List sign-in link" in mail
    token = re.findall(r"https://smoke\.local/\?magic=(\w+)", mail)[-1]

    r = client.post("/magic/consume", json={"token": token})
    assert r.status_code == 200 and r.json()["via"] == "magic"
    H = {"Authorization": f"Bearer {r.json()['token']}"}
    assert client.get("/me", headers=H).json()["username"] == "forgetful"

    assert client.post("/password", json={"password": "remembered-now"}, headers=H).json() == {"ok": 1}
    assert client.post("/login", json={"username": "forgetful",
                                       "password": "remembered-now"}).status_code == 200

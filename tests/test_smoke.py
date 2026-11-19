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

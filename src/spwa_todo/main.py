"""spwa-todo — daily list app (max 5 todos per day, tz-aware morning/evening prompts)."""
import os
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from spwa import db, identity, mcp, pwa, tokens, web

from spwa_todo import agent
from spwa_todo.daily import router as daily_router


BASE_DIR = Path(__file__).resolve().parent.parent.parent
STATIC_DIR = BASE_DIR / "static"
EMAIL_TEMPLATE = BASE_DIR / "email_templates" / "verify_email.txt"
MAGIC_TEMPLATE = BASE_DIR / "email_templates" / "magic_link.txt"


engine, dialect = db.make_engine()
get_db = db.get_db_dependency(engine)
get_current_user = identity.get_current_user(get_db)

REQUIRE_VERIFICATION = os.environ.get("SPWA_IDENTITY_REQUIRE_VERIFICATION", "1") != "0"
APP_DISPLAY_NAME = os.environ.get("SPWA_APP_NAME", "Today's List")
APP_URL = os.environ.get("SPWA_APP_DOMAIN") and f"https://{os.environ['SPWA_APP_DOMAIN']}"

app = FastAPI(title=APP_DISPLAY_NAME)

app.include_router(identity.router(
    get_db, dialect,
    app_name=APP_DISPLAY_NAME,
    app_url=APP_URL or "",
    email_template=EMAIL_TEMPLATE if EMAIL_TEMPLATE.exists() else None,
    # Mounts /magic/request + /magic/consume: sign in by email, which is also
    # how a forgotten password gets reset (then POST /password).
    magic_template=MAGIC_TEMPLATE,
    require_verification=REQUIRE_VERIFICATION,
))
app.include_router(daily_router(get_db, get_current_user))
app.include_router(tokens.router(get_db, dialect))
app.include_router(mcp.router(get_db, agent, name="todo"))
app.include_router(pwa.router(APP_DISPLAY_NAME, short_name="Today",
                              theme_color="#faf8f4", background_color="#faf8f4"))

app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/", include_in_schema=False)
async def index():
    return FileResponse(str(STATIC_DIR / "index.html"))


web.warn_async_db_routes(app, get_db)

# spwa-todo

Reference app that exercises all four spwa capabilities:

- **identity** — email-loop signup + login (`spwa.identity`).
- **db** — PostgreSQL, ordered `migrations/*.sql`.
- **mail** — verification email + morning/evening prompts via SMTP (`spwa.mail`).
- **cron** — hourly `send_hourly_prompts` dispatches per-user (`spwa.cron`).

Plus an MCP endpoint for agents at `/mcp` (`spwa.mcp`), auth with a personal API
token from the API tab. Its tools live in `src/spwa_todo/agent.py`: `get_today`,
`list_candidates`, `set_done`, and `add`, which fills today's list and puts the
overflow into the candidates for tomorrow.

Structure worth copying:

- `src/spwa_todo/main.py` — how to wire identity + your app routes on one FastAPI instance.
- `src/spwa_todo/tasks.py` + `crontab` — how the cron capability finds your scheduled callables.
- `migrations/001-daily-list.sql` — how to author app schema on top of the framework tables.
- `email_templates/*.txt` — every outbound email lives here (see below).

## Emails

All outbound email content lives in `email_templates/`. Each file is a plain-text template with `{{variable}}` substitution. The first line is the subject; everything after the first blank line is the body.

| Template | Sent when | Variables |
|---|---|---|
| `verify_email.txt` | Registration | `app_name`, `username`, `verify_url` |
| `morning.txt`      | Cron; user's `morning_hour` local time (default 7) | `app_name`, `username`, `date`, `todo_list`, `app_url` |
| `evening.txt`      | Cron; user's `evening_hour` local time (default 20) | `app_name`, `username`, `done_count`, `total_count`, `candidate_count`, `candidate_list`, `app_url`, `tomorrow_url` |

Adding a new email: create `email_templates/foo.txt`, call `mail.send_template(to, EMAIL_DIR / "foo.txt", {...})` from wherever it should fire.

### Testing emails locally without hitting SMTP

Set `SPWA_MAIL_LOG` — every `mail.send()` writes to that file instead of talking to SMTP. Nothing goes over the wire, so iterating on wording is safe.

```bash
export SPWA_MAIL_LOG=/tmp/spwa-mail.log
export DATABASE_URL=postgresql:///spwa_todo_dev

# Trigger the register flow (verify_email.txt):
curl -sS -X POST http://127.0.0.1:3001/register \
     -H 'content-type: application/json' \
     -d '{"username":"me","email":"me@example.com","password":"letsdothis"}'

# Trigger the hourly cron dispatcher (morning.txt / evening.txt):
.venv/bin/python -m spwa.cron _run spwa_todo send_hourly_prompts

# Read what would have been sent:
tail -f /tmp/spwa-mail.log
```

Each block in the log looks like:

```
===== 2026-07-21T09:00:12Z =====
From:    today@classy.dk
To:      me@example.com
Subject: Your list for Tuesday, Jul 21

Good morning, me.

Today:
  ☐ Ship the migration
  ☐ Call Nadia

Open the app: http://localhost:3001
```

That "Open the app: http://localhost:3001" is your reminder to set `SPWA_APP_DOMAIN=<your domain>` locally too if you want to verify how links will look in production.

### Priority order for `_app_url()`

`SPWA_APP_DOMAIN` → `SPWA_APP_URL` → `http://localhost:3001`. On deployed stacks, `SPWA_APP_DOMAIN` is set automatically by `spwa deploy` from `[app].domain` in `spwa.toml`. For local dev, either set it manually or accept the localhost fallback (which is fine for the log-file loop, since nothing actually gets clicked).

## Tests

```bash
pip install -e '.[test]' -e ../spwa
pytest -v
```

Two things get exercised:

- **`test_full_daily_flow`** — spins the app up in-process against a throwaway postgres (`spwa_todo_smoke`, created/dropped per session), walks through register → login → today → add/toggle/delete todos → reflection → tomorrow → history → logout. Asserts every response shape. Also checks the verification email landed in `SPWA_MAIL_LOG`.
- **`test_all_frontend_api_paths_exist_on_backend`** — reads `static/index.html`, extracts every literal path used in `api('/…')` calls, cross-checks against the backend's `/openapi.json`. Guards against the exact regression that shipped as `/log → 404`: a stale frontend URL that no longer matches a backend route. Runs in <1s.

Requires local postgres reachable via peer auth (`createdb`, `dropdb`, `psql` as the current unix user).

## Deploy

```bash
spwa configure <stack> mail
spwa configure <stack> db
spwa configure <stack> identity
spwa configure <stack> cron
spwa deploy
```

## License

[MPL-2.0](LICENSE).

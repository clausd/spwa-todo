-- spwa-todo: daily list schema
-- Each user gets one list per calendar day (in their local tz), max 5 todos.

CREATE TABLE IF NOT EXISTS user_prefs (
    user_id       INTEGER PRIMARY KEY REFERENCES _auth(id) ON DELETE CASCADE,
    timezone      TEXT NOT NULL DEFAULT 'UTC',
    morning_hour  INTEGER NOT NULL DEFAULT 7,     -- local hour for morning email
    evening_hour  INTEGER NOT NULL DEFAULT 20,    -- local hour for evening prompt
    updated_at    TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS daily_lists (
    id                SERIAL PRIMARY KEY,
    user_id           INTEGER NOT NULL REFERENCES _auth(id) ON DELETE CASCADE,
    list_date         DATE NOT NULL,             -- date in user's local tz
    reflection        TEXT,
    morning_sent_at   TIMESTAMP,
    evening_sent_at   TIMESTAMP,
    created_at        TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (user_id, list_date)
);
CREATE INDEX IF NOT EXISTS idx_daily_lists_user_date
    ON daily_lists (user_id, list_date DESC);

CREATE TABLE IF NOT EXISTS daily_todos (
    id            SERIAL PRIMARY KEY,
    daily_list_id INTEGER NOT NULL REFERENCES daily_lists(id) ON DELETE CASCADE,
    position      INTEGER NOT NULL CHECK (position BETWEEN 1 AND 5),
    title         TEXT NOT NULL,
    done          INTEGER NOT NULL DEFAULT 0,
    completed_at  TIMESTAMP,
    created_at    TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (daily_list_id, position)
);
CREATE INDEX IF NOT EXISTS idx_daily_todos_list
    ON daily_todos (daily_list_id, position);

-- spwa-todo: candidates — todos that didn't fit in a full day.
-- Not tied to a date: they wait here until moved into a day's list or deleted.
-- The evening email counts them, so tomorrow's planning starts from this pile.

CREATE TABLE IF NOT EXISTS candidates (
    id          SERIAL PRIMARY KEY,
    user_id     INTEGER NOT NULL REFERENCES _auth(id) ON DELETE CASCADE,
    title       TEXT NOT NULL,
    created_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_candidates_user
    ON candidates (user_id, created_at);

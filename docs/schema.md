# Database schema

SQLite. The source of truth is [`app/schema.sql`](../app/schema.sql), reproduced below.

```mermaid
erDiagram
    accounts ||--o{ posts : "publishes"
    posts ||--o{ post_events : "history"
```

`settings` holds the encrypted LinkedIn app credentials and `worker_heartbeat` lets the UI
warn when the worker is not running.

```sql
-- All timestamps are Unix epoch seconds in UTC.

CREATE TABLE IF NOT EXISTS settings (
    key        TEXT PRIMARY KEY,
    value_enc  TEXT NOT NULL                -- encrypted
);

CREATE TABLE IF NOT EXISTS accounts (
    id                  INTEGER PRIMARY KEY,
    member_urn          TEXT NOT NULL UNIQUE,   -- urn:li:person:...
    name                TEXT NOT NULL,
    access_token_enc    TEXT NOT NULL,          -- encrypted
    refresh_token_enc   TEXT,                   -- encrypted, only if LinkedIn issues one
    access_expires_at   INTEGER NOT NULL,
    refresh_expires_at  INTEGER,
    needs_reconnect     INTEGER NOT NULL DEFAULT 0,
    created_at          INTEGER NOT NULL,
    updated_at          INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS posts (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id          INTEGER NOT NULL REFERENCES accounts(id),
    content             TEXT NOT NULL,
    content_hash        TEXT NOT NULL,
    idempotency_key     TEXT NOT NULL UNIQUE,   -- one per rendered form
    scheduled_at        INTEGER NOT NULL,
    status              TEXT NOT NULL DEFAULT 'scheduled'
                        CHECK (status IN ('scheduled','processing','published','failed')),
    attempts            INTEGER NOT NULL DEFAULT 0,
    send_count          INTEGER NOT NULL DEFAULT 0,  -- requests actually sent to LinkedIn
    max_attempts        INTEGER NOT NULL,
    next_attempt_at     INTEGER NOT NULL,
    claim_token         TEXT,                   -- which worker run owns the row
    lease_expires_at    INTEGER,
    request_started_at  INTEGER,                -- set just before calling LinkedIn
    needs_review        INTEGER NOT NULL DEFAULT 0,  -- outcome unknown, a human must check
    linkedin_post_urn   TEXT UNIQUE,
    last_error          TEXT,
    published_at        INTEGER,
    created_at          INTEGER NOT NULL,
    updated_at          INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_posts_due ON posts (status, next_attempt_at);

-- The same text cannot be queued or published twice for one member.
-- A failed post stops counting, unless it might actually be on LinkedIn.
CREATE UNIQUE INDEX IF NOT EXISTS idx_posts_no_duplicate
    ON posts (account_id, content_hash)
    WHERE status <> 'failed' OR needs_review = 1;

CREATE TABLE IF NOT EXISTS post_events (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    post_id     INTEGER NOT NULL REFERENCES posts(id) ON DELETE CASCADE,
    event       TEXT NOT NULL,
    detail      TEXT,
    created_at  INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS worker_heartbeat (
    id         INTEGER PRIMARY KEY CHECK (id = 1),
    last_seen  INTEGER NOT NULL
);
```

# LinkedIn Post Scheduler

Schedules a LinkedIn text post and publishes it from a background worker, with OAuth,
encrypted token storage, retries with increasing delays and duplicate-post protection.

Python, Flask, SQLite. No message broker: the database is the job queue.

## Try it without a LinkedIn app (demo mode)

```bash
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python demo.py
```

Open http://localhost:5000 (password `demo`), click **Connect LinkedIn**, then schedule a
post for the current minute. It "publishes" to a fake LinkedIn at http://localhost:5001,
where you can also inject 429, 503, 401 and lost-reply failures and watch how each is handled.

## Run against real LinkedIn

1. At https://developer.linkedin.com create an app (LinkedIn asks you to link it to a LinkedIn Page).
2. On the **Products** tab add **Share on LinkedIn** and **Sign In with LinkedIn using OpenID Connect**.
3. On the **Auth** tab add the redirect URL `http://localhost:5000/oauth/callback`,
   and copy the Client ID and Client Secret.
4. Create your configuration (prints your app password):
   ```bash
   python scripts/setup_env.py
   ```
5. Start the two processes in two terminals:
   ```bash
   python run_web.py
   python run_worker.py
   ```
6. Open http://localhost:5000 (use `localhost`, not `127.0.0.1`, so the OAuth session matches),
   sign in, save the Client ID and Secret, connect LinkedIn and schedule a post.

Posts are **public**. LinkedIn retires old API versions, so update `LINKEDIN_VERSION` in
`.env` if publishing starts failing with a version error.

With Docker: run steps 1 to 4, then `docker compose up --build`.

## Architecture

```mermaid
flowchart LR
    U([User's browser])
    W["Web app (Flask)<br/>login, OAuth, schedule form, status"]
    DB[("SQLite<br/>posts, events, encrypted tokens")]
    K["Background worker<br/>claim due post, publish, retry"]
    LI["LinkedIn<br/>OAuth + Posts API"]

    U -->|"1. connect and schedule"| W
    W -->|"2. authorization code flow"| LI
    W -->|"3. store post and tokens"| DB
    K -->|"4. atomically claim due post"| DB
    K -->|"5. POST /rest/posts"| LI
    K -->|"6. published, retry or failed"| DB
    W -->|"7. read status"| DB
```

### Post status

```mermaid
stateDiagram-v2
    [*] --> scheduled
    scheduled --> processing: due, claimed by one worker
    processing --> published: 201 with post ID
    processing --> scheduled: temporary error, wait longer each time
    processing --> failed: permanent error or attempts used up
    processing --> failed: outcome unknown (needs review)
    failed --> scheduled: user retries
    failed --> published: user confirms it is on LinkedIn
    published --> [*]
```

## Error handling and retries

| What happened | Is the post on LinkedIn? | Action |
|---|---|---|
| 201 with post ID | Yes | `published` |
| Could not connect | No, nothing was sent | Retry |
| 409, 429, 500, 503 | LinkedIn reported a temporary error | Retry |
| 401 | No | `failed`, ask the user to reconnect |
| Other 4xx | No | `failed` |
| Read timeout, dropped connection, 408, 502, 504, success without an ID | **Unknown** | `failed` + needs review |

Retry delays are 30 s, 60 s, 120 s, 240 s (doubling, capped at 1 hour) with up to 20% jitter,
never shorter than a `Retry-After` header. After `MAX_ATTEMPTS` (default 5) the post is `failed`.

## Duplicate-post protection

1. **Double submit:** each rendered form carries a unique `idempotency_key` (unique column).
2. **Same text twice:** a partial unique index on member + content hash.
3. **Two workers:** a post is claimed inside a `BEGIN IMMEDIATE` transaction, and results are
   only written by the worker holding the claim token.
4. **Crash mid-publish:** `request_started_at` is committed *before* calling LinkedIn. A stale
   row without it is safe to retry; with it, the post is flagged for review.
5. **Lost reply:** never resent automatically.
6. **Backstop:** if LinkedIn rejects a resend as duplicate content and names the post, it is
   recorded as `published`.

**Limits, stated plainly.** The design prefers a post that needs a human check over a possible
duplicate. It cannot guarantee exactly-once delivery: the Posts API offers no idempotency key,
and reading a member's posts back needs a restricted permission. A 500 is retried because
LinkedIn documents it as retryable, which carries a small risk if the post was in fact created.
The duplicate rejection in point 6 is behaviour seen from LinkedIn, not a documented guarantee.

## Security

- Access tokens, refresh tokens and the client secret are encrypted with Fernet; the key is in
  `.env`, outside the database and Git.
- OAuth `state` is random and single use; all forms have CSRF tokens; the UI needs a password.
- The web server binds to `127.0.0.1` by default. Secrets and tokens are not logged.
- LinkedIn access tokens expire (about 60 days). Refresh tokens are used only if LinkedIn
  issues one to your app; otherwise the UI asks you to reconnect.

## Logging

Console and `logs/web.log`, `logs/worker.log` (rotating). Each post also has a history table
in the database, shown in the UI.

## Tests

```bash
python -m pytest -q
```

The tests run over real HTTP against the fake LinkedIn: retries and backoff, lost replies,
crash recovery, four concurrent workers, duplicate blocking, token encryption, OAuth state and CSRF.
They do not call the real LinkedIn API.

## Database schema

See [docs/schema.md](docs/schema.md).

## Screenshot (demo mode)

![App](docs/screenshot-app.png)

## Scope and production notes

Single user, text posts only. For production: serve behind HTTPS with a production WSGI server,
move to PostgreSQL (`SELECT ... FOR UPDATE SKIP LOCKED`), keep the encryption key in a secrets
manager, and add login rate limiting.

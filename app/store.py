"""Accounts, settings and scheduling rules shared by the web app and worker."""
import hashlib
import sqlite3
import time
import unicodedata

from .db import transaction

MAX_LENGTH = 3000


class UserError(Exception):
    """A problem with a clear message that is safe to show in the UI."""


def add_event(conn, post_id, event, detail=None):
    conn.execute("INSERT INTO post_events (post_id, event, detail, created_at) VALUES (?,?,?,?)",
                 (post_id, event, detail, int(time.time())))


def normalise(content):
    return unicodedata.normalize("NFC", content.replace("\r\n", "\n")).strip()


def content_hash(content):
    return hashlib.sha256(" ".join(content.split()).encode()).hexdigest()


# ----- LinkedIn app credentials -----

def save_credentials(conn, cipher, client_id, client_secret):
    with transaction(conn):
        for key, value in (("client_id", client_id), ("client_secret", client_secret)):
            conn.execute("INSERT INTO settings (key, value_enc) VALUES (?, ?) "
                         "ON CONFLICT(key) DO UPDATE SET value_enc = excluded.value_enc",
                         (key, cipher.encrypt(value)))


def get_credentials(conn, cipher, config):
    """Values saved in the UI win over environment variables."""
    saved = {row["key"]: cipher.decrypt(row["value_enc"])
             for row in conn.execute("SELECT key, value_enc FROM settings")}
    return (saved.get("client_id") or config.client_id,
            saved.get("client_secret") or config.client_secret)


# ----- Accounts -----

def save_account(conn, cipher, member_urn, name, token):
    now = int(time.time())
    refresh = token.get("refresh_token")
    refresh_ttl = token.get("refresh_token_expires_in")
    with transaction(conn):
        conn.execute(
            """INSERT INTO accounts (member_urn, name, access_token_enc, refresh_token_enc,
                   access_expires_at, refresh_expires_at, needs_reconnect, created_at, updated_at)
               VALUES (?,?,?,?,?,?,0,?,?)
               ON CONFLICT(member_urn) DO UPDATE SET
                   name = excluded.name,
                   access_token_enc = excluded.access_token_enc,
                   refresh_token_enc = excluded.refresh_token_enc,
                   access_expires_at = excluded.access_expires_at,
                   refresh_expires_at = excluded.refresh_expires_at,
                   needs_reconnect = 0,
                   updated_at = excluded.updated_at""",
            (member_urn, name, cipher.encrypt(token["access_token"]),
             cipher.encrypt(refresh) if refresh else None,
             now + int(token.get("expires_in", 0)),
             now + int(refresh_ttl) if refresh_ttl else None,
             now, now))


def current_account(conn):
    """The most recently connected member."""
    return conn.execute("SELECT * FROM accounts ORDER BY updated_at DESC, id DESC LIMIT 1").fetchone()


# ----- Posts -----

def schedule_post(conn, account_id, content, scheduled_at, idempotency_key, max_attempts):
    content = normalise(content)
    now = int(time.time())
    if not content:
        raise UserError("Post content is empty.")
    # LinkedIn's limit; emoji count as two, as in JavaScript string length.
    if len(content.encode("utf-16-le")) // 2 > MAX_LENGTH:
        raise UserError(f"Post is longer than {MAX_LENGTH} characters.")
    if scheduled_at < now - 60:
        raise UserError("The scheduled time is in the past.")
    try:
        with transaction(conn):
            cur = conn.execute(
                """INSERT INTO posts (account_id, content, content_hash, idempotency_key,
                       scheduled_at, max_attempts, next_attempt_at, created_at, updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?)""",
                (account_id, content, content_hash(content), idempotency_key,
                 scheduled_at, max_attempts, scheduled_at, now, now))
            add_event(conn, cur.lastrowid, "scheduled")
    except sqlite3.IntegrityError:
        raise UserError("Duplicate blocked: this post is already scheduled or published.") from None
    return cur.lastrowid


def retry_failed(conn, post_id):
    now = int(time.time())
    try:
        with transaction(conn):
            cur = conn.execute(
                """UPDATE posts SET status='scheduled', attempts=0, needs_review=0,
                       next_attempt_at=?, last_error=NULL, updated_at=?
                   WHERE id=? AND status='failed'""", (now, now, post_id))
            if not cur.rowcount:
                raise UserError("Only failed posts can be retried.")
            add_event(conn, post_id, "manual retry")
    except sqlite3.IntegrityError:
        raise UserError("The same content is already scheduled or published.") from None


def confirm_published(conn, post_id):
    """The user checked LinkedIn and found a post whose outcome was unknown."""
    now = int(time.time())
    with transaction(conn):
        cur = conn.execute(
            """UPDATE posts SET status='published', needs_review=0, last_error=NULL,
                   published_at=?, updated_at=?
               WHERE id=? AND status='failed' AND needs_review=1""", (now, now, post_id))
        if not cur.rowcount:
            raise UserError("This post is not waiting for review.")
        add_event(conn, post_id, "published", "confirmed by user")


def delete_post(conn, post_id):
    with transaction(conn):
        cur = conn.execute("DELETE FROM posts WHERE id=? AND status='scheduled'", (post_id,))
        if not cur.rowcount:
            raise UserError("Only posts that are still scheduled can be deleted.")

"""Background worker: claims due posts from the database and publishes them."""
import logging
import random
import time
import uuid

from cryptography.fernet import InvalidToken

from .db import transaction
from .linkedin import Kind, OAuthError, Outcome
from .store import add_event, get_credentials

log = logging.getLogger("worker")


class Worker:
    def __init__(self, conn, config, cipher, client, clock=time.time):
        self.conn = conn
        self.config = config
        self.cipher = cipher
        self.client = client
        self.clock = clock

    def now(self):
        return int(self.clock())

    def run_forever(self):
        log.info("Worker started (poll every %ss)", self.config.poll_seconds)
        while True:
            try:
                self.run_once()
            except Exception:
                log.exception("Worker loop error; will try again")
            time.sleep(self.config.poll_seconds)

    def run_once(self):
        """Recover stale rows, then publish every post that is due."""
        self.heartbeat()
        self.recover_stale()
        handled = 0
        while (post := self.claim()) is not None:
            self.process(post)
            handled += 1
            self.heartbeat()
        return handled

    def heartbeat(self):
        self.conn.execute("INSERT INTO worker_heartbeat (id, last_seen) VALUES (1, ?) "
                          "ON CONFLICT(id) DO UPDATE SET last_seen = excluded.last_seen",
                          (self.now(),))

    def claim(self):
        """Atomically move one due post from 'scheduled' to 'processing'."""
        now, token = self.now(), uuid.uuid4().hex
        with transaction(self.conn):
            row = self.conn.execute(
                "SELECT id FROM posts WHERE status='scheduled' AND next_attempt_at<=? "
                "ORDER BY next_attempt_at, id LIMIT 1", (now,)).fetchone()
            if row is None:
                return None
            self.conn.execute(
                """UPDATE posts SET status='processing', claim_token=?, lease_expires_at=?,
                       request_started_at=NULL, attempts=attempts+1, updated_at=?
                   WHERE id=? AND status='scheduled'""",
                (token, now + self.config.lease_seconds, now, row["id"]))
            add_event(self.conn, row["id"], "processing")
        return self.conn.execute("SELECT * FROM posts WHERE id=?", (row["id"],)).fetchone()

    def recover_stale(self):
        """Handle posts left in 'processing' by a worker that crashed or hung."""
        rows = self.conn.execute(
            "SELECT * FROM posts WHERE status='processing' AND lease_expires_at<?",
            (self.now(),)).fetchall()
        for post in rows:
            if post["request_started_at"] is None:
                self.apply(post, Outcome(Kind.RETRY, "Worker stopped before sending"))
            else:
                self.apply(post, Outcome(Kind.UNKNOWN, "Worker stopped while waiting for LinkedIn"))

    def process(self, post):
        try:
            token = self.access_token(post["account_id"])
        except OAuthError as exc:
            kind = Kind.RETRY if exc.temporary else Kind.PERMANENT
            return self.apply(post, Outcome(kind, str(exc), reauth=not exc.temporary))
        except InvalidToken:
            return self.apply(post, Outcome(
                Kind.PERMANENT, "Stored token cannot be decrypted (was the key changed?)",
                reauth=True))
        except Exception as exc:
            log.exception("post=%s failed before sending", post["id"])
            return self.apply(post, Outcome(Kind.RETRY, f"Internal error ({type(exc).__name__})"))

        author = self.conn.execute("SELECT member_urn FROM accounts WHERE id=?",
                                   (post["account_id"],)).fetchone()["member_urn"]

        # Commit "about to send" BEFORE sending. If we die after this line,
        # recovery knows the post may exist and will not send it again.
        cur = self.conn.execute(
            """UPDATE posts SET request_started_at=?, send_count=send_count+1
               WHERE id=? AND claim_token=? AND status='processing'""",
            (self.now(), post["id"], post["claim_token"]))
        if not cur.rowcount:
            log.warning("post=%s claim lost; not sending", post["id"])
            return

        try:
            outcome = self.client.publish(token, author, post["content"])
        except Exception as exc:
            log.exception("post=%s unexpected error while publishing", post["id"])
            outcome = Outcome(Kind.UNKNOWN, f"Unexpected error ({type(exc).__name__})")
        self.apply(post, outcome)

    def access_token(self, account_id):
        account = self.conn.execute("SELECT * FROM accounts WHERE id=?", (account_id,)).fetchone()
        now = self.now()
        if not account["needs_reconnect"] and account["access_expires_at"] > now + 60:
            return self.cipher.decrypt(account["access_token_enc"])

        # LinkedIn only issues refresh tokens to some apps.
        if account["refresh_token_enc"] and (account["refresh_expires_at"] or now + 61) > now + 60:
            client_id, secret = get_credentials(self.conn, self.cipher, self.config)
            old_refresh = self.cipher.decrypt(account["refresh_token_enc"])
            body = self.client.refresh(old_refresh, client_id, secret)
            self.conn.execute(
                """UPDATE accounts SET access_token_enc=?, refresh_token_enc=?,
                       access_expires_at=?, needs_reconnect=0 WHERE id=?""",
                (self.cipher.encrypt(body["access_token"]),
                 self.cipher.encrypt(body.get("refresh_token", old_refresh)),
                 now + int(body.get("expires_in", 0)), account_id))
            return body["access_token"]
        raise OAuthError("LinkedIn access has expired. Reconnect your account, then retry.")

    def backoff(self, attempts, retry_after=None):
        """30s, 60s, 120s, 240s ... plus jitter, never less than Retry-After."""
        delay = min(self.config.retry_base_seconds * 2 ** (attempts - 1),
                    self.config.retry_max_seconds)
        delay += random.uniform(0, delay * 0.2)
        return int(max(delay, retry_after or 0))

    def apply(self, post, outcome):
        """Record the result, but only if this worker still owns the row."""
        now = self.now()
        fields = {"claim_token": None, "lease_expires_at": None, "updated_at": now}
        message = outcome.message

        # A duplicate reply after we had already sent this post means the
        # earlier request succeeded.
        earlier_send = post["send_count"] > 0
        if outcome.kind is Kind.PUBLISHED or (
                outcome.kind is Kind.DUPLICATE and outcome.urn and earlier_send):
            fields.update(status="published", published_at=now, last_error=None,
                          linkedin_post_urn=outcome.urn)
            event, detail = "published", outcome.urn
        elif outcome.kind is Kind.RETRY and post["attempts"] < post["max_attempts"]:
            delay = self.backoff(post["attempts"], outcome.retry_after)
            fields.update(status="scheduled", next_attempt_at=now + delay, last_error=message)
            event = "retry planned"
            detail = f"attempt {post['attempts']} failed; next in {delay}s. {message}"
        else:
            if outcome.kind is Kind.UNKNOWN or (outcome.kind is Kind.DUPLICATE and earlier_send):
                message += ". Check your LinkedIn profile before retrying."
                fields["needs_review"] = 1
            elif outcome.kind is Kind.RETRY:
                message = f"Gave up after {post['attempts']} attempts. {message}"
            fields.update(status="failed", last_error=message)
            event, detail = "failed", message

        assignments = ", ".join(f"{name}=?" for name in fields)
        with transaction(self.conn):
            cur = self.conn.execute(
                f"UPDATE posts SET {assignments} WHERE id=? AND claim_token=? AND status='processing'",
                (*fields.values(), post["id"], post["claim_token"]))
            if not cur.rowcount:
                log.warning("post=%s claim lost; result %s not recorded", post["id"], event)
                return
            add_event(self.conn, post["id"], event, detail)
            if outcome.reauth:
                self.conn.execute("UPDATE accounts SET needs_reconnect=1 WHERE id=?",
                                  (post["account_id"],))
        level = logging.INFO if event == "published" else logging.WARNING
        log.log(level, "post=%s attempt=%s %s: %s", post["id"], post["attempts"], event, detail)

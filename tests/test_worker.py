import threading

import pytest

from app import store
from app.db import connect
from app.linkedin import Kind, LinkedInClient, to_little_text
from app.worker import Worker


def test_publishes_only_when_due(env):
    pid = env.schedule(delay=60)
    assert env.worker.run_once() == 0
    env.clock.t += 61
    assert env.worker.run_once() == 1
    post = env.post(pid)
    assert post["status"] == "published" and post["linkedin_post_urn"].startswith("urn:li:share:")
    assert len(env.fake.posts) == 1


def test_temporary_errors_retry_with_increasing_delays(env):
    env.fake.queued.extend(["503", "429", "503"])
    pid = env.schedule()
    delays = []
    for _ in range(3):
        env.worker.run_once()
        post = env.post(pid)
        assert post["status"] == "scheduled"
        delays.append(post["next_attempt_at"] - int(env.clock.t))
        assert env.worker.run_once() == 0          # not before the delay has passed
        env.clock.t = post["next_attempt_at"]
    env.worker.run_once()
    assert env.post(pid)["status"] == "published"
    assert 30 <= delays[0] < delays[1] < delays[2]
    assert len(env.fake.posts) == 1


def test_gives_up_after_max_attempts(env):
    env.fake.queued.extend(["503"] * 10)
    pid = env.schedule()
    for _ in range(10):
        env.worker.run_once()
        env.clock.t += 4000
    post = env.post(pid)
    assert post["status"] == "failed" and post["attempts"] == env.config.max_attempts
    assert not post["needs_review"] and env.fake.posts == []


def test_rejected_token_fails_without_retry_then_manual_retry_works(env):
    env.fake.queued.append("401")
    pid = env.schedule()
    env.worker.run_once()
    assert env.post(pid)["status"] == "failed" and env.post(pid)["attempts"] == 1
    assert store.current_account(env.conn)["needs_reconnect"]
    env.conn.execute("UPDATE accounts SET needs_reconnect=0")     # user reconnected
    store.retry_failed(env.conn, pid)
    env.clock.t += 1
    env.worker.run_once()
    assert env.post(pid)["status"] == "published"


def test_lost_reply_is_never_resent_automatically(env):
    env.fake.queued.append("hang")
    pid = env.schedule()
    env.worker.run_once()
    post = env.post(pid)
    assert post["status"] == "failed" and post["needs_review"]
    env.clock.t += 100_000
    assert env.worker.run_once() == 0
    assert len(env.fake.posts) == 1
    with pytest.raises(store.UserError):          # same text stays blocked
        env.schedule()


def test_resend_after_lost_reply_is_recognised_as_already_published(env):
    env.fake.queued.append("hang")
    pid = env.schedule()
    env.worker.run_once()
    store.retry_failed(env.conn, pid)             # user wrongly says "not there"
    env.clock.t += 1
    env.worker.run_once()
    assert env.post(pid)["status"] == "published"
    assert len(env.fake.posts) == 1


def test_crash_before_sending_is_retried(env):
    pid = env.schedule()
    env.worker.claim()                            # then the worker "dies"
    env.clock.t += env.config.lease_seconds + 1
    env.worker.run_once()
    assert env.post(pid)["status"] == "scheduled"
    env.clock.t += 100
    env.worker.run_once()
    assert env.post(pid)["status"] == "published"


def test_crash_after_sending_needs_review(env):
    pid = env.schedule()
    env.worker.claim()
    env.conn.execute("UPDATE posts SET request_started_at=1, send_count=1 WHERE id=?", (pid,))
    env.clock.t += env.config.lease_seconds + 1
    env.worker.run_once()
    post = env.post(pid)
    assert post["status"] == "failed" and post["needs_review"] and env.fake.posts == []


def test_two_workers_publish_each_post_once(env):
    for i in range(20):
        env.schedule(f"post number {i}")

    def run():
        conn = connect(env.config.database_path)
        Worker(conn, env.config, env.cipher, LinkedInClient(env.config), clock=env.clock).run_once()
        conn.close()

    threads = [threading.Thread(target=run) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(env.fake.posts) == 20
    done = env.conn.execute("SELECT COUNT(*) FROM posts WHERE status='published'").fetchone()[0]
    assert done == 20


def test_duplicate_scheduling_is_blocked(env):
    env.schedule("Same text", key="form-1")
    with pytest.raises(store.UserError):
        env.schedule("Same text", key="form-2")
    with pytest.raises(store.UserError):
        env.schedule("  Same   text ", key="form-3")
    with pytest.raises(store.UserError):
        env.schedule("Different", key="form-1")


@pytest.mark.parametrize("content,when", [("   ", 0), ("x" * 3001, 0), ("late", -3600)])
def test_invalid_posts_rejected(env, content, when):
    with pytest.raises(store.UserError):
        env.schedule(content, delay=when)


def test_unreachable_linkedin_is_safe_to_retry(env):
    env.config.api_base = "http://127.0.0.1:1"
    assert env.worker.client.publish("t", "urn:li:person:1", "x").kind is Kind.RETRY


def test_expired_token_fails_clearly(env):
    pid = env.schedule()
    env.conn.execute("UPDATE accounts SET access_expires_at=0")
    env.worker.run_once()
    post = env.post(pid)
    assert post["status"] == "failed" and "Reconnect" in post["last_error"]
    assert post["send_count"] == 0


def test_tokens_are_encrypted_at_rest(env):
    stored = env.conn.execute("SELECT access_token_enc FROM accounts").fetchone()[0]
    assert env.token not in stored and env.cipher.decrypt(stored) == env.token


def test_little_text_escaping():
    assert to_little_text("Up (40%) *now*") == "Up \\(40%\\) \\*now\\*"
    assert to_little_text("Hi #AI_ml!") == "Hi {hashtag|\\#|AI\\_ml}!"
    assert to_little_text("C# rocks") == "C\\# rocks"

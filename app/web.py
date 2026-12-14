"""Flask web UI: login, LinkedIn connection, scheduling and post history."""
import functools
import hmac
import logging
import secrets
import time
from datetime import datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError, available_timezones

from flask import Flask, abort, flash, g, redirect, render_template, request, session, url_for

from . import store
from .config import load_config
from .crypto import Cipher
from .db import connect, init_db
from .linkedin import LinkedInClient, OAuthError

log = logging.getLogger("web")


def create_app(config=None):
    config = config or load_config()
    init_db(config.database_path)
    cipher = Cipher(config.encryption_key)
    client = LinkedInClient(config)

    app = Flask(__name__)
    app.config.update(
        SECRET_KEY=config.secret_key,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",  # Lax so the OAuth redirect keeps the session
        SESSION_COOKIE_SECURE=config.base_url.startswith("https://"),
        MAX_CONTENT_LENGTH=64 * 1024,
    )

    def db():
        if "db" not in g:
            g.db = connect(config.database_path)
        return g.db

    @app.teardown_appcontext
    def close_db(_exc):
        if "db" in g:
            g.pop("db").close()

    def login_required(view):
        @functools.wraps(view)
        def wrapped(*args, **kwargs):
            if not session.get("user"):
                return redirect(url_for("login"))
            return view(*args, **kwargs)
        return wrapped

    def csrf_token():
        return session.setdefault("csrf", secrets.token_urlsafe(32))

    @app.before_request
    def check_csrf():
        if request.method == "POST":
            sent = request.form.get("csrf", "")
            if not sent or not hmac.compare_digest(sent.encode(), session.get("csrf", "").encode()):
                abort(400, "Form expired. Reload the page and try again.")

    @app.after_request
    def security_headers(response):
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.context_processor
    def inject():
        return {"csrf_token": csrf_token, "demo": config.is_demo}

    @app.template_filter("localtime")
    def localtime(epoch):
        if not epoch:
            return ""
        zone = ZoneInfo(session.get("tz", config.timezone))
        return datetime.fromtimestamp(epoch, zone).strftime("%d %b %Y, %H:%M:%S %Z")

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if request.method == "POST":
            if hmac.compare_digest(request.form.get("password", "").encode(),
                                   config.app_password.encode()):
                session.clear()
                session["user"] = True
                return redirect(url_for("index"))
            time.sleep(1)  # slow down guessing
            log.warning("Failed login from %s", request.remote_addr)
            flash("Wrong password.", "error")
        return render_template("login.html")

    @app.post("/logout")
    def logout():
        session.clear()
        return redirect(url_for("login"))

    @app.get("/")
    @login_required
    def index():
        conn = db()
        client_id, secret = store.get_credentials(conn, cipher, config)
        account = store.current_account(conn)
        posts = conn.execute("SELECT * FROM posts ORDER BY id DESC LIMIT 100").fetchall()
        events = {}
        for post in posts:
            events[post["id"]] = conn.execute(
                "SELECT * FROM post_events WHERE post_id=? ORDER BY id", (post["id"],)).fetchall()
        beat = conn.execute("SELECT last_seen FROM worker_heartbeat WHERE id=1").fetchone()
        stale_after = max(60, config.poll_seconds * 3)
        return render_template(
            "index.html", account=account, posts=posts, events=events,
            has_credentials=bool(client_id and secret), client_id=client_id,
            redirect_uri=config.redirect_uri, now=int(time.time()),
            worker_alive=bool(beat and time.time() - beat["last_seen"] < stale_after),
            form_key=secrets.token_urlsafe(24), timezones=sorted(available_timezones()),
            tz=session.get("tz", config.timezone), draft=session.pop("draft", ""),
            busy=any(p["status"] in ("scheduled", "processing") for p in posts))

    @app.post("/credentials")
    @login_required
    def credentials():
        client_id = request.form.get("client_id", "").strip()
        secret = request.form.get("client_secret", "").strip()
        if client_id and secret:
            store.save_credentials(db(), cipher, client_id, secret)
            flash("LinkedIn app credentials saved.", "ok")
        else:
            flash("Enter both the Client ID and the Client Secret.", "error")
        return redirect(url_for("index"))

    @app.post("/oauth/start")
    @login_required
    def oauth_start():
        client_id, secret = store.get_credentials(db(), cipher, config)
        if not (client_id and secret):
            flash("Save your LinkedIn app credentials first.", "error")
            return redirect(url_for("index"))
        session["oauth_state"] = secrets.token_urlsafe(32)
        return redirect(client.authorization_url(client_id, session["oauth_state"]))

    @app.get("/oauth/callback")
    @login_required
    def oauth_callback():
        expected = session.pop("oauth_state", None)  # single use
        got = request.args.get("state", "")
        if not expected or not hmac.compare_digest(got.encode(), expected.encode()):
            abort(400, "OAuth state mismatch. Start the connection again.")
        if "error" in request.args:
            flash(f"LinkedIn connection cancelled ({request.args['error']}).", "error")
            return redirect(url_for("index"))
        try:
            client_id, secret = store.get_credentials(db(), cipher, config)
            token = client.exchange_code(request.args.get("code", ""), client_id, secret)
            urn, name = client.userinfo(token["access_token"])
            store.save_account(db(), cipher, urn, name, token)
            log.info("Connected LinkedIn member %s", urn)
            flash(f"Connected as {name}.", "ok")
        except OAuthError as exc:
            log.warning("OAuth failed: %s", exc)
            flash(str(exc), "error")
        return redirect(url_for("index"))

    @app.post("/posts")
    @login_required
    def create_post():
        content = request.form.get("content", "")
        try:
            account = store.current_account(db())
            if not account:
                raise store.UserError("Connect LinkedIn first.")
            tz_name = request.form.get("timezone") or config.timezone
            try:
                zone = ZoneInfo(tz_name)
                local = datetime.fromisoformat(request.form.get("scheduled_at", ""))
            except (ValueError, ZoneInfoNotFoundError):
                raise store.UserError("Enter a valid date, time and timezone.") from None
            session["tz"] = tz_name
            when = int(local.replace(tzinfo=zone).timestamp())
            post_id = store.schedule_post(
                db(), account["id"], content, when,
                request.form.get("form_key") or secrets.token_urlsafe(24), config.max_attempts)
            log.info("post=%s scheduled for epoch %s", post_id, when)
            flash("Post scheduled.", "ok")
            if account["access_expires_at"] < when and not account["refresh_token_enc"]:
                flash("Your LinkedIn access expires before this time. "
                      "Reconnect closer to the date or it will fail.", "error")
        except store.UserError as exc:
            session["draft"] = content[:2500]
            flash(str(exc), "error")
        return redirect(url_for("index"))

    actions = {"retry": store.retry_failed, "confirm": store.confirm_published,
               "delete": store.delete_post}

    @app.post("/posts/<int:post_id>/<action>")
    @login_required
    def post_action(post_id, action):
        if action not in actions:
            abort(404)
        try:
            actions[action](db(), post_id)
            log.info("post=%s action=%s", post_id, action)
        except store.UserError as exc:
            flash(str(exc), "error")
        return redirect(url_for("index"))

    return app

"""A small stand-in for LinkedIn, for demos and tests. Not part of the product.

Open http://localhost:5001 to see "published" posts and to inject failures.
"""
import itertools
import re
import secrets
import time

from flask import Flask, jsonify, redirect, render_template_string, request

FAULTS = {
    "429": "429 rate limited (retried)",
    "503": "503 unavailable (retried)",
    "401": "401 token rejected (fails, reconnect)",
    "hang": "post is created but the reply is lost (needs review)",
}

PAGE = """<!doctype html><meta charset=utf-8><title>Fake LinkedIn</title>
<style>body{font:16px system-ui;max-width:640px;margin:30px auto;padding:0 16px}
pre{white-space:pre-wrap;background:#f3f2ef;padding:12px;border-radius:8px}</style>
<h1>Fake LinkedIn feed</h1>
<form method=post action=/_fault>Make the next
<select name=fault>{% for k, v in faults.items() %}<option value="{{k}}">{{v}}</option>{% endfor %}</select>
happen <input name=times type=number value=2 min=1 max=10 style=width:4em> time(s)
<button>Queue</button></form>
<p>Queued failures: {{ queued|join(', ') or 'none' }}</p>
{% for p in posts %}<p><code>{{p.urn}}</code></p><pre>{{p.commentary}}</pre>{% else %}<p>No posts yet.</p>{% endfor %}"""


def create_fake(hang_seconds=40):
    app = Flask("fake_linkedin")
    posts, queued, codes, tokens = [], [], set(), set()
    ids = itertools.count(int(time.time()) * 1000)
    app.posts, app.queued = posts, queued

    def readable(post):
        text = re.sub(r"\{hashtag\|\\#\|(.*?)\}", r"#\1", post["commentary"])
        return dict(post, commentary=re.sub(r"\\(.)", r"\1", text))

    @app.get("/")
    def feed():
        return render_template_string(PAGE, posts=[readable(p) for p in posts[::-1]], queued=queued, faults=FAULTS)

    @app.post("/_fault")
    def add_fault():
        fault = request.form["fault"]
        if fault in FAULTS:
            queued.extend([fault] * int(request.form.get("times", 1)))
        return redirect("/")

    @app.get("/oauth/v2/authorization")
    def authorize():
        return render_template_string(
            "<h1>Fake LinkedIn</h1><p>Allow the scheduler to post as Demo User?</p>"
            "<form method=post action=/oauth/allow><input type=hidden name=to value='{{to}}'>"
            "<input type=hidden name=state value='{{state}}'><button>Allow</button></form>",
            to=request.args["redirect_uri"], state=request.args["state"])

    @app.post("/oauth/allow")
    def allow():
        code = secrets.token_urlsafe(8)
        codes.add(code)
        return redirect(f"{request.form['to']}?code={code}&state={request.form['state']}")

    @app.post("/oauth/v2/accessToken")
    def token():
        if request.form.get("code") not in codes:
            return jsonify(error="invalid_grant"), 400
        codes.discard(request.form["code"])
        value = "demo-" + secrets.token_urlsafe(16)
        tokens.add(value)
        return jsonify(access_token=value, expires_in=5184000)

    def authorised():
        return request.headers.get("Authorization", "").removeprefix("Bearer ") in tokens

    @app.get("/v2/userinfo")
    def userinfo():
        if not authorised():
            return jsonify(message="bad token"), 401
        return jsonify(sub="demoUser123", name="Demo User")

    @app.post("/rest/posts")
    def create_post():
        fault = queued.pop(0) if queued else None
        if fault in ("429", "503", "401"):
            return jsonify(message=f"Injected {fault}"), int(fault)
        if not authorised():
            return jsonify(message="bad token"), 401
        if not request.headers.get("Linkedin-Version"):
            return jsonify(message="Linkedin-Version header is required"), 400
        body = request.get_json()
        for post in posts:
            if (post["author"], post["commentary"]) == (body["author"], body["commentary"]):
                return jsonify(code="DUPLICATE_POST",
                               message=f"Content is a duplicate of {post['urn']}"), 422
        urn = f"urn:li:share:{next(ids)}"
        posts.append({"urn": urn, "author": body["author"], "commentary": body["commentary"]})
        if fault == "hang":
            time.sleep(hang_seconds)
        return "", 201, {"x-restli-id": urn}

    return app


if __name__ == "__main__":
    create_fake().run(port=5001, threaded=True)

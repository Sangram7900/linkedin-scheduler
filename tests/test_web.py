import re
from datetime import datetime, timedelta
from urllib.parse import parse_qs, urlparse
from zoneinfo import ZoneInfo

import pytest
import requests

from app.web import create_app


def csrf(client, path="/"):
    return re.search(r'name="csrf" value="([^"]+)"', client.get(path).text).group(1)


@pytest.fixture
def client(config, fake):
    return create_app(config).test_client()


def login(client):
    client.post("/login", data={"password": "pw", "csrf": csrf(client, "/login")})


def test_pages_require_login_and_csrf(client):
    assert client.get("/").headers["Location"] == "/login"
    assert client.post("/login", data={"password": "pw"}).status_code == 400


def test_oauth_rejects_wrong_state(client):
    login(client)
    client.post("/oauth/start", data={"csrf": csrf(client)})
    assert client.get("/oauth/callback?code=x&state=forged").status_code == 400


def test_connect_then_schedule(client, config, fake):
    login(client)
    token = csrf(client)
    url = client.post("/oauth/start", data={"csrf": token}).headers["Location"]
    state = parse_qs(urlparse(url).query)["state"][0]
    back = requests.post(f"{config.auth_base}/oauth/allow",
                         data={"to": config.redirect_uri, "state": state},
                         allow_redirects=False).headers["Location"]
    client.get(back.replace(config.base_url, ""))
    assert "Connected as <strong>Demo User" in client.get("/").text

    when = datetime.now(ZoneInfo("Asia/Kolkata")) + timedelta(hours=1)
    form = {"csrf": token, "form_key": "k1", "content": "<script>alert(1)</script>",
            "scheduled_at": when.strftime("%Y-%m-%dT%H:%M"), "timezone": "Asia/Kolkata"}
    client.post("/posts", data=form)
    page = client.post("/posts", data=form, follow_redirects=True).text   # double submit
    assert "Duplicate blocked" in page
    assert page.count('class="status scheduled"') == 1
    assert "<script>alert(1)</script>" not in page          # output is escaped

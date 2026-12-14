import sys
import threading
from pathlib import Path

import pytest
from cryptography.fernet import Fernet
from werkzeug.serving import make_server

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import store                      # noqa: E402
from app.config import Config              # noqa: E402
from app.crypto import Cipher              # noqa: E402
from app.db import connect, init_db        # noqa: E402
from app.linkedin import LinkedInClient    # noqa: E402
from app.worker import Worker              # noqa: E402
from fake_linkedin import create_fake      # noqa: E402


@pytest.fixture
def config(tmp_path):
    return Config(app_password="pw", secret_key="s",
                  encryption_key=Fernet.generate_key().decode(),
                  database_path=str(tmp_path / "t.db"), client_id="id", client_secret="secret")


@pytest.fixture
def fake(config):
    """The fake LinkedIn on a real local port, so tests exercise real HTTP."""
    app = create_fake(hang_seconds=1.5)
    server = make_server("127.0.0.1", 0, app, threaded=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    config.auth_base = config.api_base = f"http://127.0.0.1:{server.server_port}"
    config.read_timeout = 0.5
    yield app
    server.shutdown()


class Clock:
    def __init__(self):
        import time
        self.t = time.time()

    def __call__(self):
        return self.t


@pytest.fixture
def env(config, fake):
    """A connected account, a worker with a controllable clock, and helpers."""
    init_db(config.database_path)
    conn, cipher, clock = connect(config.database_path), Cipher(config.encryption_key), Clock()

    # Get a real token from the fake through its OAuth endpoints.
    import requests
    r = requests.post(f"{config.auth_base}/oauth/allow",
                      data={"to": "http://x/cb", "state": "s"}, allow_redirects=False)
    code = r.headers["Location"].split("code=")[1].split("&")[0]
    client = LinkedInClient(config)
    token = client.exchange_code(code, "id", "secret")
    urn, name = client.userinfo(token["access_token"])
    store.save_account(conn, cipher, urn, name, token)

    class Env:
        pass

    e = Env()
    e.conn, e.cipher, e.clock, e.config, e.fake = conn, cipher, clock, config, fake
    e.token = token["access_token"]
    e.worker = Worker(conn, config, cipher, client, clock=clock)
    e.account = store.current_account(conn)

    def schedule(content="Hello LinkedIn", key=None, delay=0):
        import uuid
        return store.schedule_post(conn, e.account["id"], content, int(clock.t) + delay,
                                   key or uuid.uuid4().hex, config.max_attempts)

    e.schedule = schedule
    e.post = lambda i: conn.execute("SELECT * FROM posts WHERE id=?", (i,)).fetchone()
    yield e
    conn.close()

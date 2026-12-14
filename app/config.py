"""Settings read from environment variables (and .env)."""
import os
from dataclasses import dataclass, field

from dotenv import load_dotenv

REAL_AUTH_BASE = "https://www.linkedin.com"
REAL_API_BASE = "https://api.linkedin.com"


@dataclass
class Config:
    app_password: str
    secret_key: str
    encryption_key: str
    base_url: str = "http://localhost:5000"
    timezone: str = "Asia/Kolkata"
    database_path: str = "data/scheduler.db"
    client_id: str = ""
    client_secret: str = field(default="", repr=False)
    linkedin_version: str = "202611"
    auth_base: str = REAL_AUTH_BASE
    api_base: str = REAL_API_BASE
    max_attempts: int = 5
    retry_base_seconds: int = 30
    retry_max_seconds: int = 3600
    poll_seconds: float = 5
    connect_timeout: float = 10
    read_timeout: float = 30
    lease_seconds: int = 180

    @property
    def redirect_uri(self):
        return self.base_url.rstrip("/") + "/oauth/callback"

    @property
    def is_demo(self):
        return (self.auth_base, self.api_base) != (REAL_AUTH_BASE, REAL_API_BASE)


def load_config():
    load_dotenv()
    env = os.environ.get
    missing = [n for n in ("APP_PASSWORD", "APP_SECRET_KEY", "APP_ENCRYPTION_KEY") if not env(n)]
    if missing:
        raise SystemExit(
            f"Missing settings: {', '.join(missing)}. Run: python scripts/setup_env.py"
        )
    return Config(
        app_password=env("APP_PASSWORD"),
        secret_key=env("APP_SECRET_KEY"),
        encryption_key=env("APP_ENCRYPTION_KEY"),
        base_url=env("APP_BASE_URL") or "http://localhost:5000",
        timezone=env("APP_TIMEZONE") or "Asia/Kolkata",
        database_path=env("DATABASE_PATH") or "data/scheduler.db",
        client_id=env("LINKEDIN_CLIENT_ID", ""),
        client_secret=env("LINKEDIN_CLIENT_SECRET", ""),
        linkedin_version=env("LINKEDIN_VERSION") or "202611",
        auth_base=env("LINKEDIN_AUTH_BASE") or REAL_AUTH_BASE,
        api_base=env("LINKEDIN_API_BASE") or REAL_API_BASE,
        max_attempts=int(env("MAX_ATTEMPTS") or 5),
        retry_base_seconds=int(env("RETRY_BASE_SECONDS") or 30),
        retry_max_seconds=int(env("RETRY_MAX_SECONDS") or 3600),
        poll_seconds=float(env("WORKER_POLL_SECONDS") or 5),
    )

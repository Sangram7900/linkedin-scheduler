"""LinkedIn OAuth and Posts API client.

publish() never raises for API or network problems. It returns an Outcome that
says what is *known* about whether the post was created, which is what decides
whether a retry is safe.
"""
import logging
import re
from dataclasses import dataclass
from enum import Enum
from urllib.parse import urlencode

import requests
from urllib3.exceptions import NewConnectionError

log = logging.getLogger("linkedin")

SCOPES = "openid profile w_member_social"

# LinkedIn answered with a temporary error: retry with backoff.
RETRY_STATUSES = {409, 429, 500, 503}
# A gateway gave up waiting: LinkedIn may still have created the post.
UNKNOWN_STATUSES = {408, 502, 504}


class Kind(Enum):
    PUBLISHED = "published"
    RETRY = "retry"          # temporary, safe to send again
    PERMANENT = "permanent"  # sending again will not help
    DUPLICATE = "duplicate"  # LinkedIn says this content already exists
    UNKNOWN = "unknown"      # may or may not have been created


@dataclass
class Outcome:
    kind: Kind
    message: str = ""
    urn: str | None = None
    retry_after: int | None = None
    reauth: bool = False


class OAuthError(Exception):
    def __init__(self, message, temporary=False):
        super().__init__(message)
        self.temporary = temporary


_RESERVED = re.compile(r"[\\|{}@\[\]()<>#*_~]")
_HASHTAG = re.compile(r"(?<![\w&#])#(\w+)")


def to_little_text(text):
    """Escape text for LinkedIn's 'little' format, keeping #hashtags clickable.

    Unescaped characters such as ( ) can silently cut a post off.
    """
    def escape(part):
        return _RESERVED.sub(lambda m: "\\" + m.group(0), part)

    pieces = _HASHTAG.split(text)  # [text, tag, text, tag, ..., text]
    out = []
    for i, piece in enumerate(pieces):
        out.append("{hashtag|\\#|%s}" % escape(piece) if i % 2 else escape(piece))
    return "".join(out)


def _never_sent(exc):
    """True only when no connection was made, so LinkedIn cannot have seen the request."""
    if isinstance(exc, requests.exceptions.ConnectTimeout):
        return True
    cause = exc.args[0] if exc.args else None
    return isinstance(getattr(cause, "reason", None), NewConnectionError)


class LinkedInClient:
    def __init__(self, config):
        self.config = config
        self.timeout = (config.connect_timeout, config.read_timeout)

    # ----- OAuth 2.0 authorization code flow -----

    def authorization_url(self, client_id, state):
        query = urlencode({
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": self.config.redirect_uri,
            "state": state,
            "scope": SCOPES,
        })
        return f"{self.config.auth_base}/oauth/v2/authorization?{query}"

    def exchange_code(self, code, client_id, client_secret):
        return self._token_request({
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": self.config.redirect_uri,
            "client_id": client_id,
            "client_secret": client_secret,
        })

    def refresh(self, refresh_token, client_id, client_secret):
        return self._token_request({
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
            "client_id": client_id,
            "client_secret": client_secret,
        })

    def _token_request(self, data):
        try:
            r = requests.post(f"{self.config.auth_base}/oauth/v2/accessToken",
                              data=data, timeout=self.timeout)
        except requests.RequestException as exc:
            raise OAuthError(f"Could not reach LinkedIn ({type(exc).__name__})", True) from None
        if r.status_code != 200:
            raise OAuthError(f"LinkedIn refused the token request (HTTP {r.status_code})",
                             r.status_code == 429 or r.status_code >= 500)
        body = r.json()
        if "access_token" not in body:
            raise OAuthError("LinkedIn's token response had no access token")
        return body

    def userinfo(self, access_token):
        try:
            r = requests.get(f"{self.config.api_base}/v2/userinfo",
                             headers={"Authorization": f"Bearer {access_token}"},
                             timeout=self.timeout)
            r.raise_for_status()
            body = r.json()
            return f"urn:li:person:{body['sub']}", body.get("name") or "LinkedIn member"
        except (requests.RequestException, ValueError, KeyError) as exc:
            raise OAuthError(f"Could not read your LinkedIn profile ({type(exc).__name__})") from None

    # ----- Posting -----

    def publish(self, access_token, author_urn, content):
        payload = {
            "author": author_urn,
            "commentary": to_little_text(content),
            "visibility": "PUBLIC",
            "distribution": {
                "feedDistribution": "MAIN_FEED",
                "targetEntities": [],
                "thirdPartyDistributionChannels": [],
            },
            "lifecycleState": "PUBLISHED",
            "isReshareDisabledByAuthor": False,
        }
        headers = {
            "Authorization": f"Bearer {access_token}",
            "Linkedin-Version": self.config.linkedin_version,
            "X-Restli-Protocol-Version": "2.0.0",
        }
        try:
            r = requests.post(f"{self.config.api_base}/rest/posts", json=payload,
                              headers=headers, timeout=self.timeout, allow_redirects=False)
        except requests.RequestException as exc:
            name = type(exc).__name__
            if _never_sent(exc):
                return Outcome(Kind.RETRY, f"Could not connect to LinkedIn ({name})")
            return Outcome(Kind.UNKNOWN, f"No response from LinkedIn after sending ({name})")
        return self._classify(r)

    def _classify(self, r):
        status = r.status_code
        if status == 201:
            urn = r.headers.get("x-restli-id")
            if urn:
                return Outcome(Kind.PUBLISHED, urn=urn)
            return Outcome(Kind.UNKNOWN, "LinkedIn accepted the request but sent no post ID")

        detail = f"HTTP {status}: {r.text[:300]}"
        if status == 422 and "duplicate" in r.text.lower():
            found = re.search(r"urn:li:(?:share|ugcPost):\d+", r.text)
            return Outcome(Kind.DUPLICATE, detail, urn=found.group(0) if found else None)
        if status in RETRY_STATUSES:
            header = r.headers.get("Retry-After", "")
            return Outcome(Kind.RETRY, detail,
                           retry_after=int(header) if header.isdigit() else None)
        if status in UNKNOWN_STATUSES or 200 <= status < 300:
            return Outcome(Kind.UNKNOWN, detail)
        return Outcome(Kind.PERMANENT, detail, reauth=status == 401)

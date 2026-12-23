"""Google sign-in. One sign-in both identifies the user and gives access to their tracker file."""

import base64
import hashlib
import json
import os
import zlib

from cryptography.fernet import Fernet, InvalidToken
from google.auth.transport.requests import Request
from google.oauth2 import id_token
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import Flow

# drive.file only gives access to files this app created, not to the rest of the Drive.
DRIVE_SCOPE = "https://www.googleapis.com/auth/drive.file"
SCOPES = ["openid", "https://www.googleapis.com/auth/userinfo.email", DRIVE_SCOPE]
TOKEN_URI = "https://oauth2.googleapis.com/token"

SESSION_SECONDS = 30 * 24 * 3600
LOGIN_SECONDS = 600

# Google may return the scopes in another form. finish() checks the one that matters itself.
os.environ.setdefault("OAUTHLIB_RELAX_TOKEN_SCOPE", "1")


class LoginError(Exception):
    """str(error) is a code that the page turns into a message."""


class Sealer:
    """Encrypts data that the browser keeps for us. The server itself stores nothing."""

    def __init__(self, secret: str):
        key = hashlib.sha256(secret.encode()).digest()
        self.fernet = Fernet(base64.urlsafe_b64encode(key))

    def seal(self, kind: str, data) -> str:
        return self.fernet.encrypt(zlib.compress(json.dumps([kind, data]).encode())).decode()

    def unseal(self, kind: str, text: str | None, max_age: int):
        """Returns None if the text is missing, altered, too old or of another kind."""
        try:
            raw = self.fernet.decrypt((text or "").encode(), ttl=max_age)
        except InvalidToken:
            return None
        found, data = json.loads(zlib.decompress(raw))
        return data if found == kind else None


class GoogleAuth:
    def __init__(self, client_id: str, client_secret: str, public_url: str, emails: str,
                 sealer: Sealer):
        self.client_id, self.client_secret = client_id, client_secret
        self.redirect_uri = f"{public_url}/auth/callback"
        self.allowed = {e.strip().casefold() for e in emails.split(",") if e.strip()}
        self.sealer = sealer

    def _flow(self, **kwargs) -> Flow:
        config = {"web": {
            "client_id": self.client_id, "client_secret": self.client_secret,
            "auth_uri": "https://accounts.google.com/o/oauth2/v2/auth", "token_uri": TOKEN_URI,
        }}
        return Flow.from_client_config(config, SCOPES, redirect_uri=self.redirect_uri, **kwargs)

    def start(self) -> tuple[str, str]:
        """Returns the Google URL to visit and the login cookie."""
        flow = self._flow()
        # Google only returns a refresh token when it shows the consent screen.
        url, state = flow.authorization_url(prompt="consent")
        return url, self.sealer.seal("login", {"state": state, "verifier": flow.code_verifier})

    def finish(self, code: str, state: str, login_cookie: str | None) -> str:
        """Returns the session cookie."""
        login = self.sealer.unseal("login", login_cookie, LOGIN_SECONDS)
        if not code or not login or login["state"] != state:
            raise LoginError("expired")
        flow = self._flow(code_verifier=login["verifier"])
        try:
            token = flow.fetch_token(code=code)
            identity = id_token.verify_oauth2_token(
                token["id_token"], Request(), self.client_id, clock_skew_in_seconds=10
            )
        except Exception as e:  # oauthlib, requests and google-auth each raise their own types
            raise LoginError("google") from e
        email = identity.get("email", "").casefold()
        if not identity.get("email_verified") or email not in self.allowed:
            raise LoginError("not_allowed")
        scopes = token.get("scope", "")
        if DRIVE_SCOPE not in (scopes.split() if isinstance(scopes, str) else scopes):
            raise LoginError("no_drive")
        if not token.get("refresh_token"):
            raise LoginError("google")
        return self.sealer.seal(
            "session", {"email": email, "refresh_token": token["refresh_token"]}
        )

    def session(self, cookie: str | None) -> dict | None:
        data = self.sealer.unseal("session", cookie, SESSION_SECONDS)
        return data if data and data["email"] in self.allowed else None

    def credentials(self, session: dict) -> Credentials:
        return Credentials(
            None, refresh_token=session["refresh_token"], token_uri=TOKEN_URI,
            client_id=self.client_id, client_secret=self.client_secret,
        )

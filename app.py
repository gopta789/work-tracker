"""Entry point: Vercel loads `app` from here. On your own PC, run: python app.py"""

import os
import secrets
from pathlib import Path

import anthropic
from fastapi import FastAPI
from fastapi.responses import PlainTextResponse

from auth import GoogleAuth, Sealer
from storage import FILE_NAME, DriveStorage, LocalStorage
from web import create_app

PORT = 8321
LOCAL_URL = f"http://localhost:{PORT}"
LOCAL_FILE = Path(__file__).parent / FILE_NAME  # used until Google is set up


def problem(text: str) -> FastAPI:
    """Shows a setup problem in the browser instead of a blank crash page."""
    print(text)
    web = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @web.get("/{path:path}")
    def show(path: str):
        return PlainTextResponse(f"Setup is not finished.\n\n{text}", 503)

    return web


def from_environment() -> FastAPI:
    def setting(name: str) -> str:
        return os.environ.get(name, "").strip()

    url = setting("PUBLIC_URL").rstrip("/")
    if not url:
        host = setting("VERCEL_PROJECT_PRODUCTION_URL")
        url = f"https://{host}" if host else LOCAL_URL
    if "VERCEL" in os.environ and url == LOCAL_URL:
        return problem("Set PUBLIC_URL to this site's address, such as https://my-tracker.vercel.app")

    google = ("GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET", "ALLOWED_EMAILS")
    needed = ["ANTHROPIC_API_KEY", "SESSION_SECRET", *google]
    if url == LOCAL_URL:
        # On your own PC the app runs without keys: each service starts working once it is set up.
        needed = google if any(map(setting, google)) else ()
    missing = [name for name in needed if not setting(name)]
    if missing:
        return problem(f"Missing settings: {', '.join(missing)}. See README.md.")
    secret = setting("SESSION_SECRET") or secrets.token_hex(32)
    if len(secret) < 32:
        return problem("SESSION_SECRET must be at least 32 random characters.")

    key = setting("ANTHROPIC_API_KEY")
    client = anthropic.Anthropic(api_key=key) if key else None
    sealer = Sealer(secret)
    if not setting("GOOGLE_CLIENT_ID"):
        return create_app(client, url, sealer, None, lambda _: LocalStorage(LOCAL_FILE))
    auth = GoogleAuth(
        setting("GOOGLE_CLIENT_ID"), setting("GOOGLE_CLIENT_SECRET"), url,
        setting("ALLOWED_EMAILS"), sealer,
    )
    return create_app(client, url, sealer, auth, lambda s: DriveStorage(auth.credentials(s)))


app = from_environment()

if __name__ == "__main__":
    import uvicorn

    print(f"Open {LOCAL_URL}")
    # No access log: the sign-in callback URL contains a one-time code.
    uvicorn.run(app, host="127.0.0.1", port=PORT, access_log=False)

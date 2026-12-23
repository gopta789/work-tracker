"""Checks the Claude and Google settings with real requests. Run: python check_setup.py

Uses environment variables when they are set and asks for the rest. Nothing you enter is saved.
"""

import os
import secrets
import sys
import time
import webbrowser
from getpass import getpass
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlsplit

import anthropic
from googleapiclient.discovery import build

from assistant import MODEL
from auth import GoogleAuth, LoginError, Sealer
from storage import DriveStorage, SignInError, _media
from tracker import TrackerError, new_workbook

LOCAL_URL = "http://localhost:8321"
WAIT_SECONDS = 180


class CheckFailed(Exception):
    pass


def ask(name: str, hidden: bool = True) -> str:
    value = os.environ.get(name, "").strip()
    if value:
        print(f"  {name}: taken from the environment")
        return value
    value = (getpass if hidden else input)(f"  {name}{' (hidden while you paste)' if hidden else ''}: ")
    if not value.strip():
        raise CheckFailed(f"{name} is empty.")
    return value.strip()


def check_claude():
    client = anthropic.Anthropic(api_key=ask("ANTHROPIC_API_KEY"))
    try:
        # A real message, because listing models works even when the account has no credit.
        response = client.beta.messages.create(
            model=MODEL, max_tokens=2000, output_config={"effort": "low"},
            messages=[{"role": "user", "content": "Reply with the word OK."}],
            betas=["server-side-fallback-2026-07-01"], fallbacks="default",
        )
    except anthropic.AuthenticationError:
        raise CheckFailed("The key is not valid. Copy it again from platform.claude.com.") from None
    except anthropic.APIStatusError as e:
        raise CheckFailed(f"Claude answered with error {e.status_code}: {e.message}") from None
    except anthropic.APIConnectionError:
        raise CheckFailed("Could not reach Claude. Check your internet connection.") from None
    if response.stop_reason != "end_turn":
        raise CheckFailed(f"Claude stopped unexpectedly: {response.stop_reason}")
    print(f"  Claude answered, using {response.model}.")


def wait_for_google(url: str) -> dict:
    """Opens the sign-in page and returns the parameters Google sends back."""
    answer = {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            address = urlsplit(self.path)
            found = address.path == "/auth/callback"
            if found:
                answer.update({k: v[0] for k, v in parse_qs(address.query).items()})
            self.send_response(200 if found else 404)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"Done. Go back to the terminal to see the result.")

        def log_message(self, *args):
            pass  # the address contains a one-time code

    try:
        server = HTTPServer(("localhost", urlsplit(LOCAL_URL).port), Handler)
    except OSError:
        raise CheckFailed("Port 8321 is in use. Close the program using it and retry.") from None
    with server:
        server.timeout = 1
        print(f"  Opening Google sign-in. If no page opens, visit:\n  {url}")
        webbrowser.open(url)
        deadline = time.monotonic() + WAIT_SECONDS
        while not answer and time.monotonic() < deadline:
            server.handle_request()
    if not answer:
        raise CheckFailed(
            "Google never came back. If its page showed 'redirect_uri_mismatch', add this under\n"
            f"  Authorized redirect URIs: {LOCAL_URL}/auth/callback\n"
            "  If it showed 'invalid_client', the client ID is wrong."
        )
    return answer


def check_google():
    print(f"  Your Google client needs this redirect URI: {LOCAL_URL}/auth/callback")
    auth = GoogleAuth(
        ask("GOOGLE_CLIENT_ID", hidden=False), ask("GOOGLE_CLIENT_SECRET"), LOCAL_URL,
        ask("ALLOWED_EMAILS", hidden=False), Sealer(secrets.token_hex(32)),
    )
    url, login = auth.start()
    answer = wait_for_google(url)
    if "error" in answer:
        raise CheckFailed(f"Google sign-in was not completed: {answer['error']}")
    try:
        session = auth.session(auth.finish(answer.get("code", ""), answer.get("state", ""), login))
    except LoginError as e:
        raise CheckFailed({
            "google": f"Google refused the sign-in: {e.__cause__ or 'no refresh token was returned'}\n"
                      "  'invalid_client' means the client ID or client secret is wrong.",
            "not_allowed": "The account you signed in with is not in ALLOWED_EMAILS.",
            "no_drive": "The Drive permission was not given. Run this again and tick its box.",
        }.get(str(e), "The sign-in could not be verified. Run this again.")) from None
    print(f"  Signed in as {session['email']}.")

    try:
        files = build("drive", "v3", credentials=auth.credentials(session)).files()
        test_file = DriveStorage._run(files.create(
            body={"name": "Tracker setup check (safe to delete).xlsx"},
            media_body=_media(new_workbook()), fields="id",
        ))
        DriveStorage._run(files.delete(fileId=test_file["id"]))
    except (TrackerError, SignInError) as e:
        raise CheckFailed(str(e)) from None
    print("  Created and deleted a test Excel file on Google Drive.")


def main() -> int:
    results = {}
    for name, check in (("Claude API", check_claude), ("Google sign-in and Drive", check_google)):
        print(f"\n{name}")
        try:
            check()
            results[name] = "OK"
        except CheckFailed as e:
            print(f"  {e}")
            results[name] = "FAILED"
    print("\nResult")
    for name, result in results.items():
        print(f"  {result:7} {name}")
    return 0 if set(results.values()) == {"OK"} else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (KeyboardInterrupt, EOFError):
        sys.exit("\nStopped.")

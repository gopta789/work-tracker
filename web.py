"""The web server. It keeps no state, so it can run on Vercel."""

import logging
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from assistant import AssistantError, Conversation
from auth import LOGIN_SECONDS, SESSION_SECONDS, GoogleAuth, LoginError, Sealer
from storage import SignInError
from tracker import Tracker, TrackerError

PAGE = Path(__file__).parent / "static" / "index.html"
MAX_HISTORY = 3_000_000  # Vercel refuses requests over 4.5 MB
log = logging.getLogger("uvicorn.error")


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=20_000)
    today: date  # the user's date: the server may be in another time zone
    history: str = ""  # sealed by us, kept by the browser


def create_app(client, public_url: str, sealer: Sealer, auth: GoogleAuth | None,
               open_storage) -> FastAPI:
    """auth=None turns sign-in off, for local testing. open_storage(session) opens the file."""
    app = FastAPI(title="Daily Work Tracker", docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=[urlsplit(public_url).hostname])
    secure = public_url.startswith("https://")

    def set_cookie(response: Response, name: str, value: str, max_age: int):
        response.set_cookie(
            name, value, max_age=max_age, httponly=True, secure=secure, samesite="lax"
        )

    def signed_in(request: Request) -> dict:
        session = auth.session(request.cookies.get("session")) if auth else {"email": "local"}
        if session is None:
            raise HTTPException(401, "Please sign in.")
        return session

    def explain(error: Exception) -> tuple[int, str]:
        if isinstance(error, SignInError):
            return 401, str(error)
        if isinstance(error, (AssistantError, TrackerError)):
            return 502, str(error)
        log.error("Request failed", exc_info=error)
        return 500, "Something went wrong. Please try again."

    @app.middleware("http")
    async def headers(request: Request, call_next):
        response = await call_next(request)
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.get("/")
    def page():
        return FileResponse(PAGE)

    @app.get("/api/entries")
    def entries(request: Request):
        session = signed_in(request)
        try:
            storage = open_storage(session)
            rows = Tracker(storage).list_entries()
        except Exception as e:
            raise HTTPException(*explain(e)) from e
        rows.sort(key=lambda e: (e["date"], e["row"]), reverse=True)
        return {"entries": rows, "link": storage.link, "label": storage.label}

    @app.post("/api/chat")
    def chat(request: Request, body: ChatRequest):
        session = signed_in(request)
        messages = []
        if body.history:
            saved = sealer.unseal("chat", body.history, SESSION_SECONDS)
            if saved is None or saved["email"] != session["email"]:
                raise HTTPException(400, "This chat has expired. Press New chat to continue.")
            messages = saved["messages"]
        conversation = None
        status, result = 200, {}
        try:
            conversation = Conversation(client, Tracker(open_storage(session)), messages)
            result["reply"] = conversation.send(body.message, body.today)
        except Exception as e:
            status, result["detail"] = explain(e)
        # Sent after a failure too: Claude may already have saved something before it.
        history = body.history
        if conversation and conversation.messages:
            history = sealer.seal(
                "chat", {"email": session["email"], "messages": conversation.messages}
            )
        result["history"] = history
        result["full"] = len(history) > MAX_HISTORY
        return JSONResponse(result, status)

    if auth:
        @app.get("/auth/login")
        def login():
            url, cookie = auth.start()
            response = RedirectResponse(url, 303)
            set_cookie(response, "login", cookie, LOGIN_SECONDS)
            return response

        @app.get("/auth/callback")
        def callback(request: Request, code: str = "", state: str = "", error: str = ""):
            try:
                if error:
                    raise LoginError("cancelled")
                session = auth.finish(code, state, request.cookies.get("login"))
            except LoginError as e:
                if e.__cause__:
                    log.error("Google sign-in failed: %s", type(e.__cause__).__name__)
                response = RedirectResponse(f"/?signin={e}", 303)
            else:
                response = RedirectResponse("/", 303)
                set_cookie(response, "session", session, SESSION_SECONDS)
            response.delete_cookie("login")
            return response

        @app.post("/auth/logout")
        def logout():
            response = Response(status_code=204)
            response.delete_cookie("session")
            return response

    return app

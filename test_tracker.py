"""Run: python -m pytest. Uses a temporary Excel file and a fake Gemini; costs nothing."""

import io
from datetime import date
from types import SimpleNamespace as NS
from urllib.parse import parse_qs, urlsplit

import pytest
from google.genai import types
from fastapi.testclient import TestClient
from openpyxl import load_workbook

from assistant import Conversation
from auth import DRIVE_SCOPE, GoogleAuth, Sealer
from storage import LocalStorage, SignInError
from tracker import COLUMNS, ConflictError, Tracker, TrackerError
from web import create_app

TODAY = "2026-12-24"


@pytest.fixture
def storage(tmp_path):
    return LocalStorage(tmp_path / "t.xlsx")


@pytest.fixture
def tracker(storage):
    return Tracker(storage)


def sheet(storage):
    return load_workbook(io.BytesIO(storage.download()[0])).active


class FakeGemini:
    """Replays scripted responses. A function builds its response from the messages so far."""

    def __init__(self, *script):
        self.script = list(script)
        self.models = NS(generate_content=self.generate)

    def generate(self, model, contents, config):
        step = self.script.pop(0)
        if isinstance(step, Exception):
            raise step
        return step(contents) if callable(step) else step


def answer_with(finish_reason, *parts):
    return types.GenerateContentResponse(candidates=[types.Candidate(
        finish_reason=finish_reason, content=types.Content(role="model", parts=list(parts))
    )])


def reply(text):
    return answer_with("STOP", types.Part(text=text))


def use(name, **args):
    call = types.FunctionCall(id="c1", name=name, args=args)
    return answer_with("STOP", types.Part(function_call=call, thought_signature=b"\xff\x00sig"))


ADD = {"entries": [{"date": "2026-12-24", "work_done": "Report"}]}
SEALER = Sealer("s" * 32)
AUTH = GoogleAuth("id", "secret", "https://t.example", "Me@Example.com", SEALER)


def site(storage, *script, auth=None):
    app = create_app(FakeGemini(*script), "https://t.example", SEALER, auth, lambda _: storage)
    return TestClient(app, base_url="https://t.example", follow_redirects=False)


def post(client, text, history=""):
    return client.post("/api/chat", json={"message": text, "today": TODAY, "history": history})


def test_new_file_has_requested_columns(storage):
    assert [c.value for c in sheet(storage)[1]] == [h for h, _ in COLUMNS.values()]


def test_add_list_update_delete(tracker):
    tracker.add_entries([
        {"date": "2026-12-23", "work_allotted": "Report", "priority": "High"},
        {"date": "2026-12-24", "work_allotted": "Login page"},
    ])
    assert [e["row"] for e in tracker.list_entries()] == [2, 3]
    found = tracker.list_entries(start="2026-12-24", search="LOGIN")
    assert len(found) == 1
    updated = tracker.update_entry(3, found[0]["key"], {"work_done": "Finished"})
    assert (updated["work_allotted"], updated["work_done"]) == ("Login page", "Finished")
    first = tracker.list_entries()[0]
    tracker.delete_entry(2, first["key"])
    assert [e["work_allotted"] for e in tracker.list_entries()] == ["Login page"]


def test_stale_key_is_refused(tracker):
    old = tracker.add_entries([{"date": "2026-12-24", "notes": "a"}])[0]
    tracker.update_entry(2, old["key"], {"notes": "b"})
    with pytest.raises(TrackerError, match="has changed"):
        tracker.delete_entry(2, old["key"])
    assert len(tracker.list_entries()) == 1


def test_formula_is_text_and_date_is_a_date(tracker, storage):
    tracker.add_entries([{"date": "2026-12-24", "notes": "=1+1"}])
    ws = sheet(storage)
    assert ws["A2"].is_date
    assert (ws["F2"].value, ws["F2"].data_type) == ("=1+1", "s")


def test_bad_date_changes_nothing(tracker):
    with pytest.raises(TrackerError, match="not a valid date"):
        tracker.add_entries([{"date": "24/12/2026"}])
    assert tracker.list_entries() == []


def test_conflict_is_retried_on_fresh_data(tracker, storage, monkeypatch):
    real, calls = storage.upload, []

    def upload(data, revision):
        calls.append(1)
        if len(calls) == 1:  # someone else saves first
            other = Tracker(LocalStorage(storage.path))
            other.add_entries([{"date": "2026-12-01", "notes": "theirs"}])
            raise ConflictError("changed")
        real(data, revision)

    monkeypatch.setattr(storage, "upload", upload)
    tracker.add_entries([{"date": "2026-12-24", "notes": "mine"}])
    assert [e["notes"] for e in tracker.list_entries()] == ["theirs", "mine"]


def test_chat_writes_and_browser_keeps_history(storage):
    def second(messages):
        assert messages[0].parts[0].text == "[Today is Thursday 2026-12-24]\ndid the report"
        assert [m.role for m in messages] == ["user", "model"] * 2 + ["user"]
        assert messages[1].parts[0].thought_signature == b"\xff\x00sig"
        assert messages[2].parts[0].function_response.id == "c1"
        return reply("Hello again.")

    client = site(storage, use("add_entries", **ADD), reply("Saved."), second)
    assert client.get("/").status_code == 200
    first = post(client, "did the report").json()
    assert first["reply"] == "Saved." and "report" not in first["history"]
    assert client.get("/api/entries").json()["entries"][0]["work_done"] == "Report"
    assert post(client, "hi", first["history"]).json()["reply"] == "Hello again."
    assert post(client, "hi", first["history"][:-9] + "tampered=").status_code == 400
    assert client.get("/", headers={"host": "evil.example"}).status_code == 400


def test_history_after_failures(storage):
    answer = post(site(storage, answer_with("SAFETY")), "x")
    assert (answer.status_code, answer.json()["history"]) == (502, "")  # safe to resend

    answer = post(site(storage, use("add_entries", **ADD), RuntimeError("network")), "x")
    assert answer.status_code == 502
    saved = SEALER.unseal("chat", answer.json()["history"], 60)["messages"]
    assert len(saved) == 3  # Gemini must remember what it saved


def test_invalid_tool_input_goes_back_to_gemini(tracker):
    def check(messages):
        assert "Invalid arguments" in messages[-1].parts[0].function_response.response["error"]
        return reply("ok")

    bad = use("add_entries", entries=[{"date": "2026-12-24", "priority": "Urgent"}])
    chat = Conversation(FakeGemini(bad, check), tracker, [])
    assert chat.send("x", date(2026, 12, 24)) == "ok"
    assert tracker.list_entries() == []


def test_api_needs_an_allowed_session(storage):
    client = site(storage, auth=AUTH)
    assert client.get("/api/entries").status_code == 401
    assert post(client, "x").status_code == 401
    for email, kind, status in [
        ("other@example.com", "session", 401), ("me@example.com", "chat", 401),
        ("me@example.com", "session", 200),
    ]:
        client.cookies.set("session", SEALER.seal(kind, {"email": email, "refresh_token": "r"}))
        assert client.get("/api/entries").status_code == status


def test_expired_google_access_asks_for_sign_in(storage, monkeypatch):
    def expired():
        raise SignInError("expired")

    monkeypatch.setattr(storage, "download", expired)
    client = site(storage, use("list_entries"))
    assert client.get("/api/entries").status_code == 401
    assert post(client, "x").status_code == 401


@pytest.mark.parametrize("changes, state_ok, target", [
    ({}, True, "/"),
    ({}, False, "/?signin=expired"),
    ({"email": "other@example.com"}, True, "/?signin=not_allowed"),
    ({"email_verified": False}, True, "/?signin=not_allowed"),
    ({"scope": "openid"}, True, "/?signin=no_drive"),
])
def test_google_sign_in(storage, monkeypatch, changes, state_ok, target):
    token = {"id_token": "t", "refresh_token": "r", "scope": f"openid {DRIVE_SCOPE}"}
    identity = {"email": "me@example.com", "email_verified": True}
    for key, value in changes.items():
        (token if key in token else identity)[key] = value
    monkeypatch.setattr("auth.Flow.fetch_token", lambda self, **kwargs: token)
    monkeypatch.setattr("auth.id_token.verify_oauth2_token", lambda *a, **k: identity)

    client = site(storage, auth=AUTH)
    url = urlsplit(client.get("/auth/login").headers["location"])
    query = parse_qs(url.query)
    assert url.hostname == "accounts.google.com"
    assert query["redirect_uri"] == ["https://t.example/auth/callback"]
    state = query["state"][0] if state_ok else "forged"
    answer = client.get("/auth/callback", params={"code": "c", "state": state})
    assert answer.headers["location"] == target
    assert client.get("/api/entries").status_code == (200 if target == "/" else 401)


def test_starts_without_keys(monkeypatch, tmp_path):
    names = ("GEMINI_API_KEY", "SESSION_SECRET", "GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET",
             "ALLOWED_EMAILS", "PUBLIC_URL", "VERCEL", "VERCEL_PROJECT_PRODUCTION_URL")
    for name in names:
        monkeypatch.delenv(name, raising=False)
    import app

    monkeypatch.setattr(app, "LOCAL_FILE", tmp_path / "t.xlsx")
    client = TestClient(app.from_environment(), base_url="http://localhost")
    assert client.get("/api/entries").json()["entries"] == []
    answer = post(client, "x")
    assert "isn't connected yet" in answer.json()["detail"] and answer.json()["history"] == ""

    # Online, missing keys must never turn sign-in off.
    monkeypatch.setenv("PUBLIC_URL", "https://t.example")
    online = TestClient(app.from_environment(), base_url="https://t.example")
    assert online.get("/api/entries").status_code == 503


def test_update_keeps_other_fields_and_can_clear_priority(tracker):
    row = tracker.add_entries([{"date": TODAY, "notes": "keep", "priority": "High"}])[0]
    change = use("update_entry", row=2, key=row["key"], priority="None", work_done="Yes")
    Conversation(FakeGemini(change, reply("ok")), tracker, []).send("x", date(2026, 12, 24))
    entry = tracker.list_entries()[0]
    assert (entry["notes"], entry["priority"], entry["work_done"]) == ("keep", "", "Yes")

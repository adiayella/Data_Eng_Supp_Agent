"""Offline tests for read / search / reply and the CLI's config check. Gmail is mocked."""
from __future__ import annotations

import base64
import email
import time
from email import policy

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from google.oauth2.credentials import Credentials

from gmail_oauth import gmail
from gmail_oauth.api import create_app
from gmail_oauth.config import GMAIL_COMPOSE_SCOPE, GMAIL_SEND_SCOPE, SCOPES, Settings

USER = {"X-User-Id": "user-1"}


def b64(s: str) -> str:
    return base64.urlsafe_b64encode(s.encode()).decode().rstrip("=")


ORIGINAL = {
    "id": "m1", "threadId": "t1", "snippet": "Hi there", "labelIds": ["INBOX", "UNREAD"],
    "payload": {
        "mimeType": "multipart/alternative",
        "headers": [{"name": "From", "value": "Alice <alice@example.com>"},
                    {"name": "To", "value": "me@gmail.com, bob@example.com"},
                    {"name": "Subject", "value": "Lunch?"},
                    {"name": "Date", "value": "Tue, 1 Dec 2026 10:00:00 +0530"},
                    {"name": "Message-ID", "value": "<abc@mail.example.com>"},
                    {"name": "References", "value": "<root@mail.example.com>"}],
        "parts": [{"mimeType": "text/plain", "body": {"data": b64("Hi there\nLunch at 1?")}},
                  {"mimeType": "text/html", "body": {"data": b64("<p>Hi there</p>")}},
                  {"mimeType": "application/pdf", "filename": "menu.pdf", "body": {"attachmentId": "a1"}}],
    },
}


class Req:
    def __init__(self, fn):
        self.fn = fn

    def execute(self, num_retries=0):
        return self.fn()


class Drafts:
    def __init__(self, g):
        self.g = g

    def create(self, userId, body):
        self.g.drafts_calls.append(("create", body))
        return Req(lambda: {"id": "d1", "message": {"id": "m9", "threadId": body["message"].get("threadId", "t9")}})

    def update(self, userId, id, body):
        self.g.drafts_calls.append(("update", id, body))
        return Req(lambda: {"id": id, "message": {"id": "m10", "threadId": "t9"}})

    def get(self, userId, id, format):
        return Req(lambda: {"id": id, "message": {**ORIGINAL, "id": "m10"}})

    def list(self, userId, maxResults):
        return Req(lambda: {"drafts": [{"id": "d1"}]})

    def send(self, userId, body):
        self.g.drafts_calls.append(("send", body))
        return Req(lambda: {"id": "m11", "threadId": "t9"})

    def delete(self, userId, id):
        self.g.drafts_calls.append(("delete", id))
        return Req(lambda: "")


class FakeGmail:
    def __init__(self):
        self.calls, self.sent, self.drafts_calls = [], [], []

    def users(self):
        return self

    def messages(self):
        return self

    def list(self, **kw):
        self.calls.append(("list", kw))
        return Req(lambda: {"messages": [{"id": "m1", "threadId": "t1"}]})

    def get(self, **kw):
        self.calls.append(("get", kw))
        return Req(lambda: ORIGINAL)

    def send(self, userId, body):
        self.sent.append(body)
        return Req(lambda: {"id": "m2", "threadId": body.get("threadId", "tnew")})

    def drafts(self):
        return Drafts(self)

    def getProfile(self, userId):
        return Req(lambda: {"emailAddress": "me@gmail.com", "messagesTotal": 3})


@pytest.fixture
def settings(tmp_path):
    return Settings(client_id="cid.apps.googleusercontent.com", client_secret="secret",
                    redirect_uri="http://localhost:8770/auth/google/callback",
                    token_encryption_key=Fernet.generate_key().decode(), db_path=tmp_path / "t.sqlite3",
                    dev_auth=True)


@pytest.fixture
def client(settings):
    return TestClient(create_app(settings))


@pytest.fixture
def fake(client, monkeypatch):
    client.app.state.gmail_oauth.store.save_tokens(
        "user-1", refresh_token="rt", access_token="at", expires_at=time.time() + 3600, scopes=list(SCOPES),
        google_email="me@gmail.com")
    f = FakeGmail()
    monkeypatch.setattr(gmail, "_build_service", lambda creds: f)
    monkeypatch.setattr(Credentials, "refresh", lambda self, req: pytest.fail("should not refresh"))
    return f


def test_list_messages(client, fake):
    r = client.get("/messages", headers=USER, params={"max_results": 5})
    assert r.status_code == 200
    m = r.json()["messages"][0]
    assert m["subject"] == "Lunch?" and m["from"] == "Alice <alice@example.com>" and m["threadId"] == "t1"
    assert fake.calls[0] == ("list", {"userId": "me", "maxResults": 5})
    assert fake.calls[1][1]["format"] == "metadata"


def test_search_passes_query(client, fake):
    client.get("/messages", headers=USER, params={"q": "from:alice is:unread"})
    assert fake.calls[0][1]["q"] == "from:alice is:unread"


def test_get_message_extracts_bodies_and_skips_attachments(client, fake):
    m = client.get("/messages/m1", headers=USER).json()
    assert m["body_text"] == "Hi there\nLunch at 1?" and m["body_html"] == "<p>Hi there</p>"
    assert m["message_id_header"] == "<abc@mail.example.com>"


def test_reply_threads_correctly(client, fake):
    r = client.post("/messages/m1/reply", headers=USER, json={"body": "Sure!"})
    assert r.status_code == 200 and r.json()["threadId"] == "t1"
    sent = fake.sent[0]
    assert sent["threadId"] == "t1"
    msg = email.message_from_bytes(base64.urlsafe_b64decode(sent["raw"]), policy=policy.default)
    assert msg["To"] == "Alice <alice@example.com>" and msg["Subject"] == "Re: Lunch?"
    assert msg["In-Reply-To"] == "<abc@mail.example.com>"
    assert msg["References"] == "<root@mail.example.com> <abc@mail.example.com>"


def test_reply_all_excludes_self(client, fake):
    client.post("/messages/m1/reply", headers=USER, json={"body": "Sure!", "reply_all": True})
    msg = email.message_from_bytes(base64.urlsafe_b64decode(fake.sent[0]["raw"]), policy=policy.default)
    assert "bob@example.com" in msg["To"] and "me@gmail.com" not in msg["To"]


def test_read_requires_readonly_scope(client, fake):
    client.app.state.gmail_oauth.store.save_tokens(
        "user-1", refresh_token="rt", access_token="at", expires_at=time.time() + 3600,
        scopes=[GMAIL_SEND_SCOPE], google_email="me@gmail.com")
    r = client.get("/messages", headers=USER)
    assert r.status_code == 403 and r.json()["error"]["code"] == "insufficient_scope"


def test_bad_message_id_rejected(client, fake):
    assert client.get("/messages/..%2Fetc", headers=USER).status_code in (404, 422)


def test_profile(settings, client, fake):
    store = client.app.state.gmail_oauth.store
    assert gmail.get_profile(settings, store, "user-1")["emailAddress"] == "me@gmail.com"


# --- drafts ------------------------------------------------------------------------------------------------------
def _raw(body):
    return email.message_from_bytes(base64.urlsafe_b64decode(body["message"]["raw"]), policy=policy.default)


def test_create_new_draft_does_not_send(client, fake):
    r = client.post("/drafts", headers=USER, json={"to": "x@example.com", "subject": "Hi", "body": "Draft"})
    assert r.status_code == 200 and r.json()["draft_id"] == "d1"
    assert fake.sent == [] and fake.drafts_calls[0][0] == "create"
    msg = _raw(fake.drafts_calls[0][1])
    assert msg["To"] == "x@example.com" and msg["Subject"] == "Hi"


def test_create_reply_draft_is_threaded(client, fake):
    client.post("/drafts", headers=USER, json={"reply_to_message_id": "m1", "body": "Sure"})
    body = fake.drafts_calls[0][1]
    assert body["message"]["threadId"] == "t1"
    msg = _raw(body)
    assert msg["Subject"] == "Re: Lunch?" and msg["In-Reply-To"] == "<abc@mail.example.com>"


def test_new_draft_needs_to_and_subject(client, fake):
    r = client.post("/drafts", headers=USER, json={"body": "orphan"})
    assert r.status_code == 400 and r.json()["error"]["code"] == "invalid_email_request"


def test_draft_rejects_header_injection(client, fake):
    r = client.post("/drafts", headers=USER, json={"to": "x@example.com", "subject": "a\nBcc: e@x.com", "body": "b"})
    assert r.status_code == 422


def test_update_get_list_send_delete_draft(client, fake):
    assert client.put("/drafts/d1", headers=USER,
                      json={"to": "x@example.com", "subject": "Hi", "body": "v2"}).json()["draft_id"] == "d1"
    assert client.get("/drafts/d1", headers=USER).json()["body_text"].startswith("Hi there")
    assert client.get("/drafts", headers=USER).json()["drafts"][0]["draft_id"] == "d1"
    assert client.post("/drafts/d1/send", headers=USER).json() == {"id": "m11", "threadId": "t9", "from": "me@gmail.com"}
    assert client.delete("/drafts/d1", headers=USER).json() == {"deleted": True, "draft_id": "d1"}
    assert [c[0] for c in fake.drafts_calls] == ["update", "send", "delete"]


def test_drafts_require_compose_scope(client, fake):
    client.app.state.gmail_oauth.store.save_tokens(
        "user-1", refresh_token="rt", access_token="at", expires_at=time.time() + 3600,
        scopes=["https://www.googleapis.com/auth/gmail.readonly", GMAIL_SEND_SCOPE], google_email="me@gmail.com")
    r = client.post("/drafts", headers=USER, json={"to": "x@example.com", "subject": "Hi", "body": "x"})
    assert r.status_code == 403 and r.json()["error"]["code"] == "insufficient_scope"


def test_send_still_works_with_old_send_only_grant(client, fake):
    client.app.state.gmail_oauth.store.save_tokens(
        "user-1", refresh_token="rt", access_token="at", expires_at=time.time() + 3600,
        scopes=[GMAIL_SEND_SCOPE], google_email="me@gmail.com")
    r = client.post("/send-email", headers=USER, json={"to": "x@example.com", "subject": "Hi", "body": "x"})
    assert r.status_code == 200


def test_compose_scope_is_requested():
    assert GMAIL_COMPOSE_SCOPE in SCOPES

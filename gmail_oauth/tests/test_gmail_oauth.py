"""Offline tests: every Google call is mocked."""
from __future__ import annotations

import base64
import email
import json
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlparse

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from google.auth.exceptions import RefreshError
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import Flow
from googleapiclient.errors import HttpError
from httplib2 import Response

from gmail_oauth import gmail
from gmail_oauth.api import STATE_COOKIE, create_app
from gmail_oauth.config import GMAIL_COMPOSE_SCOPE, SCOPES, Settings
from gmail_oauth.gmail import build_raw_message

USER = {"X-User-Id": "user-1"}


@pytest.fixture
def settings(tmp_path):
    return Settings(client_id="cid.apps.googleusercontent.com", client_secret="secret",
                    redirect_uri="http://localhost:8770/auth/google/callback",
                    token_encryption_key=Fernet.generate_key().decode(), db_path=tmp_path / "t.sqlite3",
                    dev_auth=True)


@pytest.fixture
def client(settings):
    return TestClient(create_app(settings), follow_redirects=False)


@pytest.fixture
def store(client):
    return client.app.state.gmail_oauth.store


def _connect(store, *, expires_in=3600, scopes=SCOPES):
    store.save_tokens("user-1", refresh_token="rt-1", access_token="at-1", expires_at=time.time() + expires_in,
                      scopes=list(scopes), google_email="me@gmail.com")


class FakeGmail:
    def __init__(self, result=None, error=None):
        self.result, self.error, self.sent = result or {"id": "m1", "threadId": "t1"}, error, []

    def users(self):
        return self

    def messages(self):
        return self

    def send(self, userId, body):
        self.sent.append((userId, body))
        return self

    def execute(self, num_retries=0):
        if self.error:
            raise self.error
        return self.result


def _http_error(status, reason):
    content = json.dumps({"error": {"code": status, "message": "nope", "errors": [{"reason": reason}]}}).encode()
    return HttpError(Response({"status": status}), content)


# --- message building ----------------------------------------------------------------------------------------
def test_raw_message_is_base64url_rfc2822():
    raw = build_raw_message(to="a@example.com", subject="Héllo ✓", body="Line 1\nLine 2 — ü", sender="me@gmail.com")
    assert set(raw) <= set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_=")
    msg = email.message_from_bytes(base64.urlsafe_b64decode(raw), policy=email.policy.default)
    assert msg["To"] == "a@example.com" and msg["Subject"] == "Héllo ✓" and msg["From"] == "me@gmail.com"
    assert msg.get_content().replace("\r\n", "\n").strip() == "Line 1\nLine 2 — ü"
    assert b"\r\n" in base64.urlsafe_b64decode(raw)  # RFC 2822 line endings


# --- OAuth flow ----------------------------------------------------------------------------------------------
def test_auth_google_redirects_with_offline_consent_and_pkce(client):
    r = client.get("/auth/google", headers=USER)
    assert r.status_code == 302
    q = parse_qs(urlparse(r.headers["location"]).query)
    assert GMAIL_COMPOSE_SCOPE in q["scope"][0].split()
    assert q["access_type"] == ["offline"] and q["prompt"] == ["consent"]
    assert q["code_challenge_method"] == ["S256"] and q["state"][0] == r.cookies[STATE_COOKIE]


def test_auth_requires_a_user(client):
    assert client.get("/auth/google").status_code == 401


def _fake_fetch_token(scope):
    def fetch_token(self, **kwargs):
        assert kwargs["code"] == "the-code"
        assert self.code_verifier  # PKCE verifier was restored from the store
        id_token = "e30." + base64.urlsafe_b64encode(json.dumps({"email": "me@gmail.com"}).encode()).decode().rstrip("=") + ".sig"
        self.oauth2session.token = {"access_token": "at-1", "refresh_token": "rt-1", "id_token": id_token,
                                    "expires_at": time.time() + 3600, "scope": scope}
        return self.oauth2session.token
    return fetch_token


def test_callback_stores_encrypted_tokens(client, store, monkeypatch):
    monkeypatch.setattr(Flow, "fetch_token", _fake_fetch_token(list(SCOPES)))
    state = parse_qs(urlparse(client.get("/auth/google", headers=USER).headers["location"]).query)["state"][0]
    r = client.get("/auth/google/callback", params={"code": "the-code", "state": state})
    assert r.status_code == 200 and r.json() == {"connected": True, "email": "me@gmail.com"}
    tok = store.get("user-1")
    assert tok.refresh_token == "rt-1" and tok.google_email == "me@gmail.com"
    raw_db = store._db_path.read_bytes()
    assert b"rt-1" not in raw_db  # encrypted at rest
    # state is single-use
    assert client.get("/auth/google/callback", params={"code": "the-code", "state": state}).status_code == 400


def test_callback_rejects_state_from_another_browser(client, monkeypatch):
    monkeypatch.setattr(Flow, "fetch_token", _fake_fetch_token(list(SCOPES)))
    state = parse_qs(urlparse(client.get("/auth/google", headers=USER).headers["location"]).query)["state"][0]
    client.cookies.clear()
    r = client.get("/auth/google/callback", params={"code": "the-code", "state": state})
    assert r.status_code == 400 and r.json()["error"]["code"] == "oauth_state_invalid"


def test_callback_requires_gmail_send_scope(client, store, monkeypatch):
    monkeypatch.setattr(Flow, "fetch_token", _fake_fetch_token(["openid"]))  # user unticked "send email"
    state = parse_qs(urlparse(client.get("/auth/google", headers=USER).headers["location"]).query)["state"][0]
    r = client.get("/auth/google/callback", params={"code": "the-code", "state": state})
    assert r.json()["error"]["code"] == "missing_scope" and store.get("user-1") is None


def test_callback_user_denied(client):
    r = client.get("/auth/google/callback", params={"error": "access_denied"})
    assert r.status_code == 400 and r.json()["error"]["code"] == "oauth_denied"


# --- sending -------------------------------------------------------------------------------------------------
def test_send_email_with_valid_token(client, store, monkeypatch):
    _connect(store)
    fake = FakeGmail()
    monkeypatch.setattr(gmail, "_build_service", lambda creds: fake)
    monkeypatch.setattr(Credentials, "refresh", lambda self, req: pytest.fail("should not refresh"))
    r = client.post("/send-email", headers=USER, json={"to": "x@example.com", "subject": "Hi", "body": "Hello"})
    assert r.status_code == 200 and r.json() == {"id": "m1", "threadId": "t1", "from": "me@gmail.com"}
    user_id, body = fake.sent[0]
    assert user_id == "me" and b"Subject: Hi" in base64.urlsafe_b64decode(body["raw"])


def test_send_refreshes_expired_token_and_persists_it(client, store, monkeypatch):
    _connect(store, expires_in=30)  # inside the refresh margin

    def refresh(self, req):
        self.token = "at-2"
        self.expiry = datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(hours=1)
    monkeypatch.setattr(Credentials, "refresh", refresh)
    monkeypatch.setattr(gmail, "_build_service", lambda creds: FakeGmail())
    r = client.post("/send-email", headers=USER, json={"to": "x@example.com", "subject": "Hi", "body": "Hello"})
    assert r.status_code == 200
    tok = store.get("user-1")
    assert tok.access_token == "at-2" and tok.expires_at > time.time() + 3000 and tok.refresh_token == "rt-1"


def test_revoked_refresh_token_asks_to_reconnect(client, store, monkeypatch):
    _connect(store, expires_in=-10)

    def refresh(self, req):
        raise RefreshError("invalid_grant: Token has been expired or revoked.", {"error": "invalid_grant"})
    monkeypatch.setattr(Credentials, "refresh", refresh)
    r = client.post("/send-email", headers=USER, json={"to": "x@example.com", "subject": "Hi", "body": "Hello"})
    assert r.status_code == 401 and r.json()["error"]["code"] == "gmail_reconnect_required"
    assert store.get("user-1") is None


def test_not_connected(client, store):
    r = client.post("/send-email", headers=USER, json={"to": "x@example.com", "subject": "Hi", "body": "Hello"})
    assert r.status_code == 401 and r.json()["error"]["code"] == "gmail_not_connected"


@pytest.mark.parametrize("status,reason,expected", [
    (403, "insufficientPermissions", (403, "insufficient_scope")),
    (403, "userRateLimitExceeded", (429, "rate_limited")),
    (403, "accessNotConfigured", (500, "google_config_error")),
    (400, "invalidArgument", (400, "invalid_email_request")),
    (401, "authError", (401, "gmail_reconnect_required")),
    (503, "backendError", (502, "gmail_upstream_error")),
])
def test_gmail_errors_are_mapped(client, store, monkeypatch, status, reason, expected):
    _connect(store)
    monkeypatch.setattr(gmail, "_build_service", lambda creds: FakeGmail(error=_http_error(status, reason)))
    r = client.post("/send-email", headers=USER, json={"to": "x@example.com", "subject": "Hi", "body": "Hello"})
    assert (r.status_code, r.json()["error"]["code"]) == expected


@pytest.mark.parametrize("payload", [
    {"to": "not-an-email", "subject": "Hi", "body": "x"},
    {"to": "a@example.com, b@example.com", "subject": "Hi", "body": "x"},
    {"to": "a@example.com", "subject": "Hi\r\nBcc: evil@example.com", "body": "x"},
    {"to": "a@example.com", "subject": "", "body": "x"},
    {"to": "a@example.com", "subject": "Hi"},
])
def test_invalid_requests_rejected(client, store, payload):
    _connect(store)
    assert client.post("/send-email", headers=USER, json=payload).status_code == 422


def test_missing_config_returns_503(tmp_path):
    s = Settings(client_id="", client_secret="", redirect_uri="", token_encryption_key="", db_path=tmp_path / "x",
                 dev_auth=True)
    r = TestClient(create_app(s)).get("/auth/google", headers=USER)
    assert r.status_code == 503 and r.json()["error"]["code"] == "not_configured"

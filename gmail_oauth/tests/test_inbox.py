"""InboxProcessor: reads new mail, asks the writer, drafts/sends replies, never twice, skips automated mail."""
from __future__ import annotations

import time

import pytest
from cryptography.fernet import Fernet

from gmail_oauth import gmail, inbox
from gmail_oauth.config import SCOPES
from gmail_oauth.inbox import InboxProcessor
from gmail_oauth.store import TokenStore

NOW = int(time.time() * 1000)


def msg(mid, sender="Alice <alice@example.com>", **extra):
    base = {"id": mid, "threadId": "t" + mid, "from": sender, "to": "me@gmail.com", "subject": f"Q {mid}",
            "labelIds": ["INBOX"], "internalDate": NOW + 1000, "body_text": "hello", "body_html": "",
            "message_id_header": f"<{mid}@x>", "reply_to": None, "cc": None, "date": None, "snippet": "hi",
            "auto_submitted": None, "precedence": None, "list_unsubscribe": None, "references": None}
    base.update(extra)
    return base


@pytest.fixture
def env(tmp_path, monkeypatch):
    store = TokenStore(tmp_path / "t.sqlite3", Fernet.generate_key().decode())
    store.save_tokens("u", refresh_token="rt", access_token="at", expires_at=time.time() + 3600,
                      scopes=list(SCOPES), google_email="me@gmail.com")
    box: dict[str, dict] = {}
    drafts, sent = [], []
    monkeypatch.setattr(gmail, "list_messages", lambda *a, **k: list(reversed(box.values())))
    monkeypatch.setattr(gmail, "get_message", lambda s, st, u, mid: box[mid])
    monkeypatch.setattr(gmail, "create_draft",
                        lambda s, st, u, **k: drafts.append(k) or {"draft_id": f"d{len(drafts)}"})
    monkeypatch.setattr(gmail, "reply_to_message",
                        lambda s, st, u, mid, **k: sent.append((mid, k)) or {"id": f"s{len(sent)}"})
    return store, box, drafts, sent


def make(store, writer, **kw):
    p = InboxProcessor(None, store, "u", writer, **kw)
    p.since_ms = NOW  # messages in the fixture arrive after start
    return p


def test_drafts_reply_once_using_writer(env):
    store, box, drafts, sent = env
    box["m1"] = msg("m1")
    p = make(store, lambda e: f"Hi {e.sender_address}, re {e.subject}")
    out = p.run_once()
    assert [o.action for o in out] == ["drafted"] and sent == []
    assert drafts[0] == {"body": "Hi alice@example.com, re Q m1", "reply_to_message_id": "m1"}
    assert p.run_once() == []  # never handled twice


def test_send_mode_sends(env):
    store, box, drafts, sent = env
    box["m1"] = msg("m1")
    assert make(store, lambda e: "ok", mode="send").run_once()[0].action == "sent"
    assert sent[0][0] == "m1" and drafts == []


@pytest.mark.parametrize("extra,reason", [
    ({"from": "me@gmail.com"}, "from_me"),
    ({"from": "noreply@shop.com"}, "no_reply_sender"),
    ({"list_unsubscribe": "<mailto:u@x>"}, "mailing_list"),
    ({"auto_submitted": "auto-replied"}, "auto_submitted"),
    ({"precedence": "bulk"}, "bulk"),
    ({"labelIds": ["INBOX", "CATEGORY_PROMOTIONS"]}, "category"),
])
def test_automated_and_own_mail_skipped(env, extra, reason):
    store, box, drafts, _ = env
    box["m1"] = msg("m1", **extra)
    called = []
    out = make(store, lambda e: called.append(1) or "x").run_once()
    assert out[0].action == f"skipped:{reason}" and called == [] and drafts == []


def test_writer_none_means_no_reply(env):
    store, box, drafts, _ = env
    box["m1"] = msg("m1")
    assert make(store, lambda e: None).run_once()[0].action == "skipped:writer_declined" and drafts == []


def test_writer_error_retries_next_run_without_blocking_others(env):
    store, box, drafts, _ = env
    box["m1"], box["m2"] = msg("m1"), msg("m2", sender="Bob <bob@example.com>")

    def writer(e):
        if e.id == "m1":
            raise RuntimeError("db down")
        return "fine"
    p = make(store, writer)
    actions = {o.message_id: o.action for o in p.run_once()}
    assert actions == {"m1": "error", "m2": "drafted"}
    assert [o.message_id for o in p.run_once()] == ["m1"]  # retried, m2 not redone


def test_backlog_ignored_by_default(env):
    store, box, drafts, _ = env
    box["old"] = msg("old", internalDate=NOW - 10_000)
    assert make(store, lambda e: "x").run_once() == [] and drafts == []


def test_example_writer():
    from gmail_oauth.examples.backend_reply import write_reply
    known = inbox.IncomingEmail.from_message(msg("m1", sender="Priya <customer@example.com>"))
    assert "A-1042" in write_reply(known)
    assert write_reply(inbox.IncomingEmail.from_message(msg("m2"))) is None

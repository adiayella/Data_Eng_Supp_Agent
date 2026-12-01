"""Email transport. GmailMailer reuses the user's existing gmail_oauth package (OAuth tokens, refresh, error mapping);
FakeMailer is an in-memory inbox for tests and offline simulation.

Both keep subjects exactly as given (no "Re:"), so every email starts with its [INV-xxx] tag, and thread replies
with threadId + In-Reply-To/References.
"""
from __future__ import annotations

import itertools
import time
from dataclasses import dataclass, field
from email.utils import make_msgid, parseaddr

from gmail_oauth import gmail as G
from gmail_oauth.client import GmailClient
from gmail_oauth.config import GMAIL_COMPOSE_SCOPE, GMAIL_READONLY_SCOPE


@dataclass
class Sent:
    delivery: str                 # sent | drafted
    message_id: str
    thread_id: str
    rfc_message_id: str | None
    draft_id: str | None = None


@dataclass
class Inbound:
    id: str
    thread_id: str
    sender: str                   # bare lower-case address
    subject: str
    body: str
    rfc_message_id: str | None
    references: str | None
    internal_ts: float            # epoch seconds
    auto: bool = False            # auto-submitted / bulk headers


class GmailMailer:
    QUERY = "newer_than:3d -in:drafts -in:chats -from:me"

    def __init__(self, user_id: str = "local", store=None):
        """`store`: a token store (glowleaf.tokenstore.PgTokenStore in production); defaults to gmail_oauth's SQLite."""
        if store is None:  # local default: gmail_oauth's SQLite token file
            client = GmailClient(user_id)
            self.s, self.st = client.settings, client.store
        else:              # Neon store: never touch the local file system (read-only on serverless hosts)
            from gmail_oauth.config import load_settings as gmail_settings
            self.s, self.st = gmail_settings(), store
        self.uid = user_id

    @property
    def me(self) -> str:
        tok = self.st.get(self.uid)
        return ((tok.google_email if tok else "") or "").lower()

    def _svc(self, scope):
        return G._build_service(G.get_credentials(self.s, self.st, self.uid, scope))

    def _raw(self, to, subject, body, in_reply_to, references) -> str:
        return G.build_raw_message(to=to, subject=subject, body=body, sender=self.me or None,
                                   in_reply_to=in_reply_to, references=references)

    def _rfc_id(self, message_id: str) -> str | None:
        m = G._execute_read(self._svc(GMAIL_READONLY_SCOPE).users().messages().get(
            userId="me", id=message_id, format="metadata", metadataHeaders=["Message-ID"]), self.st, self.uid)
        return G._headers(m.get("payload", {})).get("message-id")

    def send(self, *, to: str, subject: str, body: str, mode: str, thread_id: str | None = None,
             in_reply_to: str | None = None, references: str | None = None) -> Sent:
        message = {"raw": self._raw(to, subject, body, in_reply_to, references)}
        if thread_id:
            message["threadId"] = thread_id
        if mode == "live":
            r = G._send_raw(self.s, self.st, self.uid, message)
            return Sent("sent", r["id"], r["threadId"], self._rfc_id(r["id"]))
        req = self._svc(GMAIL_COMPOSE_SCOPE).users().drafts().create(userId="me", body={"message": message})
        d = G._execute_read(req, self.st, self.uid, retries=0)
        msg = d.get("message", {})
        return Sent("drafted", msg.get("id"), msg.get("threadId"), None, draft_id=d.get("id"))

    def delete_draft(self, draft_id: str) -> None:
        G.delete_draft(self.s, self.st, self.uid, draft_id)

    def fetch_recent(self, skip_ids: set[str], max_results: int = 60) -> list[Inbound]:
        svc = self._svc(GMAIL_READONLY_SCOPE)
        refs = G._execute_read(svc.users().messages().list(userId="me", q=self.QUERY, maxResults=max_results),
                               self.st, self.uid).get("messages", [])
        out = []
        for ref in refs:
            if ref["id"] in skip_ids:
                continue
            m = G.get_message(self.s, self.st, self.uid, ref["id"])
            if "DRAFT" in m.get("labelIds", []) or "SENT" in m.get("labelIds", []):
                continue
            auto = ((m.get("auto_submitted") or "no").lower() != "no"
                    or (m.get("precedence") or "").lower() in ("bulk", "list", "junk", "auto_reply"))
            out.append(Inbound(m["id"], m["threadId"], parseaddr(m.get("from") or "")[1].lower(),
                               m.get("subject") or "", m.get("body_text") or _strip_html(m.get("body_html") or ""),
                               m.get("message_id_header"), m.get("references"),
                               (m.get("internalDate") or 0) / 1000, auto))
        return sorted(out, key=lambda x: x.internal_ts)

    def fetch_own_thread_replies(self, skip_ids: set[str]) -> list[dict]:
        """Messages *you* sent by hand into Glowleaf threads (e.g. testing a creator reply from the brand account).
        They are never treated as creator replies; the dashboard flags them instead."""
        svc = self._svc(GMAIL_READONLY_SCOPE)
        refs = G._execute_read(svc.users().messages().list(
            userId="me", q='in:sent newer_than:3d subject:"[INV-"', maxResults=30), self.st, self.uid).get("messages", [])
        out = []
        for ref in refs:
            if ref["id"] in skip_ids:
                continue
            m = G.get_message(self.s, self.st, self.uid, ref["id"])
            out.append({"id": m["id"], "thread_id": m["threadId"], "subject": m.get("subject") or "",
                        "to": m.get("to") or "", "body": m.get("body_text") or _strip_html(m.get("body_html") or ""),
                        "rfc_message_id": m.get("message_id_header"), "internal_ts": (m.get("internalDate") or 0) / 1000})
        return out

    def watch(self, topic: str) -> dict:
        """Gmail push: Gmail publishes to this Pub/Sub topic whenever the inbox changes (renew at least weekly)."""
        svc = self._svc(GMAIL_READONLY_SCOPE)
        return G._execute_read(svc.users().watch(userId="me", body={"topicName": topic, "labelIds": ["INBOX"],
                                                                     "labelFilterBehavior": "include"}),
                               self.st, self.uid, retries=1)

    def check(self) -> dict:
        try:
            p = G.get_profile(self.s, self.st, self.uid)
            return {"connected": True, "email": p.get("emailAddress")}
        except Exception as e:  # noqa: BLE001
            return {"connected": False, "error": f"{type(e).__name__}: {e}"}


def _strip_html(html: str) -> str:
    import re
    return re.sub(r"<[^>]+>", " ", re.sub(r"(?is)<(script|style).*?</\1>", "", html))


@dataclass
class FakeMailer:
    """In-memory Gmail: outbox records everything 'sent'; tests push replies with `reply()`."""
    me: str = "brand@glowleaf.test"
    outbox: list[dict] = field(default_factory=list)
    inbox: list[Inbound] = field(default_factory=list)
    _ids: itertools.count = field(default_factory=lambda: itertools.count(1))
    clock: float | None = None    # tests can freeze time

    def _now(self) -> float:
        return self.clock if self.clock is not None else time.time()

    def send(self, *, to, subject, body, mode, thread_id=None, in_reply_to=None, references=None) -> Sent:
        n = next(self._ids)
        tid = thread_id or f"t{n}"
        rfc = make_msgid(domain="glowleaf.test")
        self.outbox.append({"to": to, "subject": subject, "body": body, "thread_id": tid, "mode": mode,
                            "in_reply_to": in_reply_to, "id": f"m{n}"})
        return Sent("sent" if mode == "live" else "drafted", f"m{n}", tid, rfc if mode == "live" else None,
                    draft_id=None if mode == "live" else f"d{n}")

    def reply(self, *, sender: str, thread_id: str | None, subject: str, body: str, auto: bool = False) -> Inbound:
        n = next(self._ids)
        msg = Inbound(f"in{n}", thread_id or f"t{n}", sender.lower(), subject, body, make_msgid(domain="x.test"),
                      None, self._now(), auto)
        self.inbox.append(msg)
        return msg

    def fetch_recent(self, skip_ids: set[str], max_results: int = 60) -> list[Inbound]:
        return [m for m in self.inbox if m.id not in skip_ids]

    def check(self) -> dict:
        return {"connected": True, "email": self.me, "fake": True}

    def fetch_own_thread_replies(self, skip_ids: set[str]) -> list[dict]:
        return [m for m in getattr(self, "own_sent", []) if m["id"] not in skip_ids]

    def watch(self, topic: str) -> dict:
        return {"historyId": "1", "expiration": "0", "topic": topic}

    def delete_draft(self, draft_id: str) -> None:
        self.outbox = [m for m in self.outbox if m["id"] != "m" + draft_id.lstrip("d")]

    def last_to(self, addr: str) -> dict | None:
        return next((m for m in reversed(self.outbox) if m["to"] == addr), None)

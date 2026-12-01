"""Read incoming email → ask your backend what to say → write the reply in Gmail.

This module is only the plumbing. What the reply says comes from a *reply writer* you supply:

    def write_reply(email: IncomingEmail) -> str | None:
        customer = my_db.lookup(email.sender_address)          # ← your backend info
        if customer is None:
            return None                                          # None = don't reply to this one
        return f"Hi {customer.name},\\n\\nYour order {customer.last_order} shipped today."

    processor = InboxProcessor(settings, store, "local", write_reply)   # mode="draft" by default
    processor.run_once()          # or processor.run_forever(interval=60)

By default replies are saved as **drafts** in the same thread, so a person reviews and sends them from Gmail.
`mode="send"` sends them immediately; switch only once you trust the writer.

Safety built in:
- each incoming message is handled once (tracked in SQLite), even across restarts;
- your own messages, automated mail (newsletters, notifications, auto-replies, no-reply senders)
  and messages older than the processor's start are skipped, so it never answers your whole backlog
  and never gets into a reply loop with another bot;
- if the writer raises for one message, that message is retried next run and the others still go through.
"""
from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass, field
from email.utils import parseaddr
from typing import Callable, Literal

from . import gmail
from .config import Settings
from .errors import GmailOAuthError, GmailReconnectRequired, GoogleConfigError, InsufficientScope
from .store import TokenStore

log = logging.getLogger("gmail_oauth.inbox")

DEFAULT_QUERY = "in:inbox -from:me -in:chats newer_than:2d"
_NO_REPLY = re.compile(r"(^|[._+-])(no-?reply|do-?not-?reply|mailer-daemon|postmaster|notifications?|bounce)",
                       re.IGNORECASE)


@dataclass
class IncomingEmail:
    """What the reply writer gets. `raw` holds every field returned by gmail.get_message."""
    id: str
    thread_id: str
    sender: str                 # "Alice <alice@example.com>"
    sender_address: str         # "alice@example.com"
    to: str | None
    cc: str | None
    subject: str
    date: str | None
    body_text: str
    body_html: str
    snippet: str | None
    raw: dict = field(repr=False, default_factory=dict)

    @classmethod
    def from_message(cls, m: dict) -> "IncomingEmail":
        sender = m.get("reply_to") or m.get("from") or ""
        return cls(id=m["id"], thread_id=m["threadId"], sender=sender, sender_address=parseaddr(sender)[1].lower(),
                   to=m.get("to"), cc=m.get("cc"), subject=m.get("subject") or "", date=m.get("date"),
                   body_text=m.get("body_text") or "", body_html=m.get("body_html") or "", snippet=m.get("snippet"),
                   raw=m)


ReplyWriter = Callable[[IncomingEmail], "str | None"]


@dataclass
class Outcome:
    message_id: str
    subject: str
    sender: str
    action: str                 # drafted | sent | skipped:<reason> | error
    result_id: str | None = None
    detail: str | None = None


def skip_reason(m: dict, me: str | None) -> str | None:
    """Why this message must not get an automatic reply, or None if it may."""
    sender = parseaddr(m.get("from") or "")[1].lower()
    if not sender:
        return "no_sender"
    if me and sender == me.lower():
        return "from_me"
    if "SENT" in m.get("labelIds", []) or "DRAFT" in m.get("labelIds", []):
        return "from_me"
    if (m.get("auto_submitted") or "no").lower() != "no":
        return "auto_submitted"
    if (m.get("precedence") or "").lower() in ("bulk", "list", "junk", "auto_reply"):
        return "bulk"
    if m.get("list_unsubscribe"):
        return "mailing_list"
    if _NO_REPLY.search(sender.split("@")[0]):
        return "no_reply_sender"
    if any(l in m.get("labelIds", []) for l in ("CATEGORY_PROMOTIONS", "CATEGORY_SOCIAL", "CATEGORY_UPDATES",
                                                 "CATEGORY_FORUMS", "SPAM")):
        return "category"
    return None


class InboxProcessor:
    def __init__(self, settings: Settings, store: TokenStore, user_id: str, writer: ReplyWriter, *,
                 mode: Literal["draft", "send"] = "draft", query: str = DEFAULT_QUERY,
                 include_existing: bool = False, max_per_run: int = 25):
        if mode not in ("draft", "send"):
            raise ValueError("mode must be 'draft' or 'send'")
        self.settings, self.store, self.user_id, self.writer = settings, store, user_id, writer
        self.mode, self.query, self.max_per_run = mode, query, max_per_run
        # Messages that arrived before this moment are ignored unless include_existing=True.
        self.since_ms = 0 if include_existing else int(time.time() * 1000)

    def run_once(self) -> list[Outcome]:
        tok = self.store.get(self.user_id)
        me = tok.google_email if tok else None
        outcomes: list[Outcome] = []
        candidates = gmail.list_messages(self.settings, self.store, self.user_id, query=self.query,
                                         max_results=self.max_per_run)
        for summary in reversed(candidates):  # oldest first
            mid = summary["id"]
            if self.store.is_processed(self.user_id, mid):
                continue
            if summary.get("internalDate", 0) < self.since_ms:
                continue  # backlog: neither answered nor recorded, so include_existing can pick it up later
            outcomes.append(self._handle(mid, me))
        return outcomes

    def _handle(self, mid: str, me: str | None) -> Outcome:
        try:
            m = gmail.get_message(self.settings, self.store, self.user_id, mid)
        except (GmailReconnectRequired, GoogleConfigError, InsufficientScope):
            raise  # nothing else will work either; let the caller see it
        except GmailOAuthError as e:
            return Outcome(mid, "", "", "error", detail=f"read failed: {e.message}")

        email = IncomingEmail.from_message(m)
        base = dict(message_id=mid, subject=email.subject, sender=email.sender)
        reason = skip_reason(m, me)
        if reason:
            self.store.mark_processed(self.user_id, mid, f"skipped:{reason}")
            return Outcome(**base, action=f"skipped:{reason}")

        try:
            text = self.writer(email)
        except Exception as e:  # writer bugs must not stop the other messages; this one retries next run
            log.exception("reply writer failed for %s", mid)
            return Outcome(**base, action="error", detail=f"writer failed: {type(e).__name__}: {e}")
        if not text or not text.strip():
            self.store.mark_processed(self.user_id, mid, "skipped:writer_declined")
            return Outcome(**base, action="skipped:writer_declined")

        try:
            if self.mode == "send":
                r = gmail.reply_to_message(self.settings, self.store, self.user_id, mid, body=text)
                result_id, action = r["id"], "sent"
            else:
                r = gmail.create_draft(self.settings, self.store, self.user_id, body=text, reply_to_message_id=mid)
                result_id, action = r["draft_id"], "drafted"
        except (GmailReconnectRequired, GoogleConfigError, InsufficientScope):
            raise
        except GmailOAuthError as e:
            if e.code == "send_uncertain":  # may have gone out: never risk a second copy
                self.store.mark_processed(self.user_id, mid, "sent_uncertain")
            return Outcome(**base, action="error", detail=f"{action_name(self.mode)} failed: {e.message}")
        self.store.mark_processed(self.user_id, mid, action, result_id)
        return Outcome(**base, action=action, result_id=result_id)

    def run_forever(self, interval: int = 60, on_outcome: Callable[[Outcome], None] | None = None) -> None:
        log.info("watching %s every %ss (mode=%s)", self.query, interval, self.mode)
        while True:
            try:
                for o in self.run_once():
                    (on_outcome or (lambda o: log.info("%s", o)))(o)
            except GmailOAuthError as e:
                log.error("inbox run failed [%s]: %s", e.code, e.message)
                if isinstance(e, (GmailReconnectRequired, GoogleConfigError, InsufficientScope)):
                    raise
            time.sleep(interval)


def action_name(mode: str) -> str:
    return "send" if mode == "send" else "draft"

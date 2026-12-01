"""One-object API for apps, scripts and the MCP server.

    from gmail_oauth import GmailClient
    g = GmailClient()                       # uses ~/.config/gmail_oauth and the account connected as "local"
    g.search("from:boss is:unread")
    g.read(msg_id)
    g.draft(to="x@example.com", subject="Hi", body="...")
    g.draft_reply(msg_id, body="Thanks!")
    g.send(to=..., subject=..., body=...)
    g.reply(msg_id, body="...")

Connect an account once with:  gmail-oauth login     (or python -m gmail_oauth.cli login)
"""
from __future__ import annotations

from . import gmail
from .config import Settings, load_settings
from .errors import NotConfigured
from .store import TokenStore


class GmailClient:
    def __init__(self, user_id: str = "local", settings: Settings | None = None):
        self.settings = settings or load_settings()
        missing = self.settings.missing()
        if missing:
            raise NotConfigured(f"Missing {', '.join(missing)}: put them in ~/.config/gmail_oauth/.env")
        self.store = TokenStore(self.settings.db_path, self.settings.token_encryption_key)
        self.user_id = user_id

    def _a(self):
        return self.settings, self.store, self.user_id

    @property
    def email(self) -> str | None:
        tok = self.store.get(self.user_id)
        return tok.google_email if tok else None

    def profile(self) -> dict:
        return gmail.get_profile(*self._a())

    def list(self, max_results: int = 10, label_ids: list[str] | None = None) -> list[dict]:
        return gmail.list_messages(*self._a(), max_results=max_results, label_ids=label_ids)

    def search(self, query: str, max_results: int = 10) -> list[dict]:
        return gmail.search_messages(*self._a(), query, max_results=max_results)

    def read(self, message_id: str) -> dict:
        return gmail.get_message(*self._a(), message_id)

    def send(self, *, to: str, subject: str, body: str) -> dict:
        return gmail.send_email(*self._a(), to=to, subject=subject, body=body)

    def reply(self, message_id: str, *, body: str, reply_all: bool = False) -> dict:
        return gmail.reply_to_message(*self._a(), message_id, body=body, reply_all=reply_all)

    def draft(self, *, to: str, subject: str, body: str) -> dict:
        return gmail.create_draft(*self._a(), to=to, subject=subject, body=body)

    def draft_reply(self, message_id: str, *, body: str, reply_all: bool = False) -> dict:
        return gmail.create_draft(*self._a(), body=body, reply_to_message_id=message_id, reply_all=reply_all)

    def update_draft(self, draft_id: str, **kwargs) -> dict:
        return gmail.update_draft(*self._a(), draft_id, **kwargs)

    def drafts(self, max_results: int = 10) -> list[dict]:
        return gmail.list_drafts(*self._a(), max_results=max_results)

    def send_draft(self, draft_id: str) -> dict:
        return gmail.send_draft(*self._a(), draft_id)

    def delete_draft(self, draft_id: str) -> None:
        gmail.delete_draft(*self._a(), draft_id)

    def inbox_processor(self, writer, **kwargs):
        from .inbox import InboxProcessor
        return InboxProcessor(self.settings, self.store, self.user_id, writer, **kwargs)

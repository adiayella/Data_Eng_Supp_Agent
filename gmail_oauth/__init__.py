"""Google OAuth 2.0 + Gmail API (read, search, drafts, send, reply, inbox auto-reply). See README.md."""
from .client import GmailClient
from .inbox import IncomingEmail, InboxProcessor

__all__ = ["GmailClient", "IncomingEmail", "InboxProcessor", "create_app", "include_gmail_oauth"]


def __getattr__(name):  # FastAPI parts load only when used, so the core works without the [web] extra
    if name in ("create_app", "include_gmail_oauth"):
        from . import api
        return getattr(api, name)
    raise AttributeError(name)

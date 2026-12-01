"""Settings. Looked up in this order (first value wins):

1. the process environment
2. ./.env in the current working directory (the app you are building)
3. ~/.config/gmail_oauth/.env  ← the shared home for your Google client + encryption key, used by every app,
   the CLI and the Claude MCP server. Override the folder with GMAIL_OAUTH_HOME.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

PKG = Path(__file__).resolve().parent
HOME = Path(os.getenv("GMAIL_OAUTH_HOME") or Path.home() / ".config" / "gmail_oauth")
load_dotenv(Path.cwd() / ".env")      # project-local overrides (does not override real env vars)
load_dotenv(HOME / ".env")            # shared defaults

# Google may hand back the scopes in a different order/spelling, or (with granular consent) fewer than we asked for.
# We check the granted scopes ourselves in oauth.py instead of letting oauthlib raise a bare Warning.
os.environ.setdefault("OAUTHLIB_RELAX_TOKEN_SCOPE", "1")

GMAIL_READONLY_SCOPE = "https://www.googleapis.com/auth/gmail.readonly"  # read + search (restricted)
GMAIL_COMPOSE_SCOPE = "https://www.googleapis.com/auth/gmail.compose"    # write drafts + send + reply (restricted)
GMAIL_SEND_SCOPE = "https://www.googleapis.com/auth/gmail.send"          # send only; not requested any more
# Least privilege for read/search/write drafts/send/reply. gmail.modify would add label changes and trash.
GMAIL_SCOPES = (GMAIL_READONLY_SCOPE, GMAIL_COMPOSE_SCOPE)
SEND_SCOPES = (GMAIL_COMPOSE_SCOPE, GMAIL_SEND_SCOPE)  # either one allows users.messages.send
# openid + email are non-sensitive; they let us record which Gmail address was connected.
SCOPES = (*GMAIL_SCOPES, "openid", "https://www.googleapis.com/auth/userinfo.email")

AUTH_URI = "https://accounts.google.com/o/oauth2/auth"
TOKEN_URI = "https://oauth2.googleapis.com/token"
REVOKE_URI = "https://oauth2.googleapis.com/revoke"


def _env(name: str, default: str = "") -> str:
    return (os.getenv(name) or default).strip()


@dataclass(frozen=True)
class Settings:
    client_id: str
    client_secret: str
    redirect_uri: str
    token_encryption_key: str
    db_path: Path
    post_connect_redirect: str = ""   # optional: where the browser lands after the callback
    dev_auth: bool = False            # accept X-User-Id / ?user_id= as the logged-in user (local only!)
    scopes: tuple[str, ...] = field(default=SCOPES)

    def missing(self) -> list[str]:
        names = {"GOOGLE_CLIENT_ID": self.client_id, "GOOGLE_CLIENT_SECRET": self.client_secret,
                 "GOOGLE_REDIRECT_URI": self.redirect_uri, "TOKEN_ENCRYPTION_KEY": self.token_encryption_key}
        return [k for k, v in names.items() if not v]

    @property
    def secure_cookies(self) -> bool:
        return self.redirect_uri.startswith("https://")

    def client_config(self) -> dict:
        """The same shape as the client_secret_*.json you can download from the Console."""
        return {"web": {"client_id": self.client_id, "client_secret": self.client_secret,
                        "auth_uri": AUTH_URI, "token_uri": TOKEN_URI, "redirect_uris": [self.redirect_uri]}}


def load_settings() -> Settings:
    return Settings(
        client_id=_env("GOOGLE_CLIENT_ID"),
        client_secret=_env("GOOGLE_CLIENT_SECRET"),
        redirect_uri=_env("GOOGLE_REDIRECT_URI", "http://localhost:8770/auth/google/callback"),
        token_encryption_key=_env("TOKEN_ENCRYPTION_KEY"),
        db_path=Path(_env("GMAIL_OAUTH_DB", str(HOME / "gmail_tokens.sqlite3"))).expanduser(),
        post_connect_redirect=_env("GMAIL_POST_CONNECT_REDIRECT"),
        dev_auth=_env("GMAIL_OAUTH_DEV_AUTH").lower() in ("1", "true", "yes"),
    )

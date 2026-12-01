"""Gmail OAuth tokens in Neon (same interface as gmail_oauth.store.TokenStore), so the app works on serverless hosts
with no lasting disk, and local + hosted copies share one refresh token. Tokens stay Fernet-encrypted with
TOKEN_ENCRYPTION_KEY; the database only ever sees ciphertext."""
from __future__ import annotations

import time

from cryptography.fernet import Fernet, InvalidToken
from gmail_oauth.errors import GmailReconnectRequired, NotConfigured
from gmail_oauth.store import STATE_TTL_SECONDS, StoredToken

from .db import DB

SCHEMA = """
CREATE TABLE IF NOT EXISTS {s}.gmail_tokens (
    user_id           TEXT PRIMARY KEY,
    google_email      TEXT,
    refresh_token_enc BYTEA NOT NULL,
    access_token_enc  BYTEA,
    expires_at        DOUBLE PRECISION,
    scopes            TEXT NOT NULL,
    updated_at        DOUBLE PRECISION NOT NULL
);
CREATE TABLE IF NOT EXISTS {s}.oauth_states (
    state             TEXT PRIMARY KEY,
    user_id           TEXT NOT NULL,
    code_verifier_enc BYTEA NOT NULL,
    created_at        DOUBLE PRECISION NOT NULL
);
"""


class PgTokenStore:
    def __init__(self, db: DB, encryption_key: str):
        try:
            self._fernet = Fernet(encryption_key.encode())
        except (ValueError, TypeError, AttributeError) as e:
            raise NotConfigured("TOKEN_ENCRYPTION_KEY is not a valid Fernet key") from e
        self.db = db
        db.exec(SCHEMA.format(s=db.schema))

    def _enc(self, v: str | None) -> bytes | None:
        return None if v is None else self._fernet.encrypt(v.encode())

    def _dec(self, v) -> str | None:
        return None if v is None else self._fernet.decrypt(bytes(v)).decode()

    def save_tokens(self, user_id: str, *, refresh_token: str, access_token: str | None, expires_at: float | None,
                    scopes: list[str], google_email: str | None) -> None:
        self.db.exec("INSERT INTO gmail_tokens (user_id, google_email, refresh_token_enc, access_token_enc, expires_at,"
                     " scopes, updated_at) VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (user_id) DO UPDATE SET "
                     "google_email=EXCLUDED.google_email, refresh_token_enc=EXCLUDED.refresh_token_enc, "
                     "access_token_enc=EXCLUDED.access_token_enc, expires_at=EXCLUDED.expires_at, "
                     "scopes=EXCLUDED.scopes, updated_at=EXCLUDED.updated_at",
                     (user_id, google_email, self._enc(refresh_token), self._enc(access_token), expires_at,
                      " ".join(scopes), time.time()))

    def get(self, user_id: str) -> StoredToken | None:
        row = self.db.one("SELECT * FROM gmail_tokens WHERE user_id=%s", (user_id,))
        if row is None:
            return None
        try:
            refresh, access = self._dec(row["refresh_token_enc"]), self._dec(row["access_token_enc"])
        except InvalidToken as e:
            self.delete(user_id)
            raise GmailReconnectRequired("Stored Gmail tokens could not be decrypted; reconnect Gmail") from e
        return StoredToken(user_id=row["user_id"], google_email=row["google_email"], refresh_token=refresh,
                           access_token=access, expires_at=row["expires_at"], scopes=row["scopes"].split())

    def update_access_token(self, user_id: str, access_token: str, expires_at: float | None,
                            refresh_token: str | None = None) -> None:
        if refresh_token:
            self.db.exec("UPDATE gmail_tokens SET access_token_enc=%s, expires_at=%s, refresh_token_enc=%s, "
                         "updated_at=%s WHERE user_id=%s", (self._enc(access_token), expires_at,
                                                            self._enc(refresh_token), time.time(), user_id))
        else:
            self.db.exec("UPDATE gmail_tokens SET access_token_enc=%s, expires_at=%s, updated_at=%s WHERE user_id=%s",
                         (self._enc(access_token), expires_at, time.time(), user_id))

    def delete(self, user_id: str) -> None:
        self.db.exec("DELETE FROM gmail_tokens WHERE user_id=%s", (user_id,))

    def put_state(self, state: str, user_id: str, code_verifier: str) -> None:
        now = time.time()
        self.db.exec("DELETE FROM oauth_states WHERE created_at < %s", (now - STATE_TTL_SECONDS,))
        self.db.exec("INSERT INTO oauth_states (state, user_id, code_verifier_enc, created_at) VALUES (%s,%s,%s,%s)",
                     (state, user_id, self._enc(code_verifier), now))

    def pop_state(self, state: str) -> tuple[str, str] | None:
        row = self.db.one("DELETE FROM oauth_states WHERE state=%s RETURNING user_id, code_verifier_enc, created_at",
                          (state,))
        if row is None or row["created_at"] < time.time() - STATE_TTL_SECONDS:
            return None
        try:
            return row["user_id"], self._dec(row["code_verifier_enc"])
        except InvalidToken:
            return None


def copy_local_token(db: DB, user_id: str = "local") -> str | None:
    """One-time move of the token connected via the gmail_oauth CLI (local SQLite) into Neon."""
    from gmail_oauth.config import load_settings
    from gmail_oauth.store import TokenStore
    gs = load_settings()
    tok = TokenStore(gs.db_path, gs.token_encryption_key).get(user_id)
    if tok is None:
        return None
    PgTokenStore(db, gs.token_encryption_key).save_tokens(
        user_id, refresh_token=tok.refresh_token, access_token=tok.access_token, expires_at=tok.expires_at,
        scopes=tok.scopes, google_email=tok.google_email)
    return tok.google_email

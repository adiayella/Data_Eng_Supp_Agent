"""SQLite token store. Refresh/access tokens and PKCE verifiers are encrypted at rest with Fernet (AES-128 + HMAC).

Swap this class for Postgres/Prisma/etc. by keeping the same method signatures.
"""
from __future__ import annotations

import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

from .errors import GmailReconnectRequired, NotConfigured

STATE_TTL_SECONDS = 600

_SCHEMA = """
CREATE TABLE IF NOT EXISTS gmail_tokens (
    user_id           TEXT PRIMARY KEY,
    google_email      TEXT,
    refresh_token_enc BLOB NOT NULL,
    access_token_enc  BLOB,
    expires_at        REAL,
    scopes            TEXT NOT NULL,
    updated_at        REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS processed_messages (
    user_id      TEXT NOT NULL,
    message_id   TEXT NOT NULL,
    outcome      TEXT NOT NULL,   -- drafted | sent | skipped:<reason>
    result_id    TEXT,            -- draft id or sent message id
    processed_at REAL NOT NULL,
    PRIMARY KEY (user_id, message_id)
);
CREATE TABLE IF NOT EXISTS oauth_states (
    state             TEXT PRIMARY KEY,
    user_id           TEXT NOT NULL,
    code_verifier_enc BLOB NOT NULL,
    created_at        REAL NOT NULL
);
"""


@dataclass
class StoredToken:
    user_id: str
    google_email: str | None
    refresh_token: str
    access_token: str | None
    expires_at: float | None
    scopes: list[str]


class TokenStore:
    def __init__(self, db_path: Path, encryption_key: str):
        try:
            self._fernet = Fernet(encryption_key.encode())
        except (ValueError, TypeError) as e:
            raise NotConfigured("TOKEN_ENCRYPTION_KEY is not a valid Fernet key (see README for how to generate one)") from e
        self._db_path = Path(db_path)
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as db:
            db.executescript(_SCHEMA)
        for p in (self._db_path, *self._db_path.parent.glob(self._db_path.name + "-*")):  # db + WAL/SHM files
            p.chmod(0o600)  # tokens are encrypted, but keep the file owner-only as well

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self._db_path, timeout=10, isolation_level=None)  # autocommit; one connection per call
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA journal_mode=WAL")
        return db

    def _enc(self, value: str | None) -> bytes | None:
        return None if value is None else self._fernet.encrypt(value.encode())

    def _dec(self, value: bytes | None) -> str | None:
        return None if value is None else self._fernet.decrypt(value).decode()

    # --- tokens ----------------------------------------------------------------------------------------------
    def save_tokens(self, user_id: str, *, refresh_token: str, access_token: str | None, expires_at: float | None,
                    scopes: list[str], google_email: str | None) -> None:
        with closing(self._connect()) as db:
            db.execute(
                """INSERT INTO gmail_tokens (user_id, google_email, refresh_token_enc, access_token_enc, expires_at,
                                             scopes, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(user_id) DO UPDATE SET google_email=excluded.google_email,
                       refresh_token_enc=excluded.refresh_token_enc, access_token_enc=excluded.access_token_enc,
                       expires_at=excluded.expires_at, scopes=excluded.scopes, updated_at=excluded.updated_at""",
                (user_id, google_email, self._enc(refresh_token), self._enc(access_token), expires_at,
                 " ".join(scopes), time.time()))

    def get(self, user_id: str) -> StoredToken | None:
        with closing(self._connect()) as db:
            row = db.execute("SELECT * FROM gmail_tokens WHERE user_id = ?", (user_id,)).fetchone()
        if row is None:
            return None
        try:
            refresh, access = self._dec(row["refresh_token_enc"]), self._dec(row["access_token_enc"])
        except InvalidToken as e:  # key was rotated/lost: the stored tokens are unusable
            self.delete(user_id)
            raise GmailReconnectRequired("Stored Gmail tokens could not be decrypted; reconnect Gmail") from e
        return StoredToken(user_id=row["user_id"], google_email=row["google_email"], refresh_token=refresh,
                           access_token=access, expires_at=row["expires_at"], scopes=row["scopes"].split())

    def update_access_token(self, user_id: str, access_token: str, expires_at: float | None,
                            refresh_token: str | None = None) -> None:
        with closing(self._connect()) as db:
            if refresh_token:  # Google occasionally rotates it; keep the newest
                db.execute("UPDATE gmail_tokens SET access_token_enc=?, expires_at=?, refresh_token_enc=?, updated_at=? "
                           "WHERE user_id=?", (self._enc(access_token), expires_at, self._enc(refresh_token),
                                               time.time(), user_id))
            else:
                db.execute("UPDATE gmail_tokens SET access_token_enc=?, expires_at=?, updated_at=? WHERE user_id=?",
                           (self._enc(access_token), expires_at, time.time(), user_id))

    def delete(self, user_id: str) -> None:
        with closing(self._connect()) as db:
            db.execute("DELETE FROM gmail_tokens WHERE user_id = ?", (user_id,))

    # --- inbox processing: which incoming messages were already handled ------------------------------------
    def is_processed(self, user_id: str, message_id: str) -> bool:
        with closing(self._connect()) as db:
            return db.execute("SELECT 1 FROM processed_messages WHERE user_id=? AND message_id=?",
                              (user_id, message_id)).fetchone() is not None

    def mark_processed(self, user_id: str, message_id: str, outcome: str, result_id: str | None = None) -> None:
        with closing(self._connect()) as db:
            db.execute("INSERT OR REPLACE INTO processed_messages (user_id, message_id, outcome, result_id, processed_at)"
                       " VALUES (?, ?, ?, ?, ?)", (user_id, message_id, outcome, result_id, time.time()))

    def recent_processed(self, user_id: str, limit: int = 20) -> list[dict]:
        with closing(self._connect()) as db:
            rows = db.execute("SELECT message_id, outcome, result_id, processed_at FROM processed_messages "
                              "WHERE user_id=? ORDER BY processed_at DESC LIMIT ?", (user_id, limit)).fetchall()
        return [dict(r) for r in rows]

    # --- OAuth state (CSRF + PKCE verifier), single use ------------------------------------------------------
    def put_state(self, state: str, user_id: str, code_verifier: str) -> None:
        now = time.time()
        with closing(self._connect()) as db:
            db.execute("DELETE FROM oauth_states WHERE created_at < ?", (now - STATE_TTL_SECONDS,))
            db.execute("INSERT INTO oauth_states (state, user_id, code_verifier_enc, created_at) VALUES (?, ?, ?, ?)",
                       (state, user_id, self._enc(code_verifier), now))

    def pop_state(self, state: str) -> tuple[str, str] | None:
        """Returns (user_id, code_verifier) and deletes the row, or None if unknown/expired."""
        with closing(self._connect()) as db:
            row = db.execute("DELETE FROM oauth_states WHERE state = ? RETURNING user_id, code_verifier_enc, created_at",
                             (state,)).fetchone()
        if row is None or row["created_at"] < time.time() - STATE_TTL_SECONDS:
            return None
        try:
            return row["user_id"], self._dec(row["code_verifier_enc"])
        except InvalidToken:
            return None

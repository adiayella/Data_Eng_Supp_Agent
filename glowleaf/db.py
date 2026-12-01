"""Neon Postgres access. Everything lives in one schema (default "glowleaf") so it never touches other apps' tables.

Connections are per-thread and autocommit. A "-pooler" Neon host is swapped for the direct endpoint so session
state (search_path, advisory locks) is reliable; prepared statements stay off either way.
Multi-statement changes go through `tx()`.
"""
from __future__ import annotations

import json
import logging
import re
import threading
from contextlib import contextmanager
from typing import Any

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

log = logging.getLogger("glowleaf.db")

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS {s}.batches (
    id              SERIAL PRIMARY KEY,
    filename        TEXT,
    uploaded_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    status          TEXT NOT NULL,                 -- INVALID | ACTIVE | SUMMARY_SENT | CANCELLED
    summary_deadline TIMESTAMPTZ,
    summary_sent_at TIMESTAMPTZ,
    validation      JSONB NOT NULL DEFAULT '{{}}'::jsonb,
    blocked_creators JSONB NOT NULL DEFAULT '[]'::jsonb
);
CREATE TABLE IF NOT EXISTS {s}.creators (
    creator_id   TEXT PRIMARY KEY,
    name         TEXT NOT NULL,
    email        TEXT NOT NULL,
    niche        TEXT,
    standard_fee INTEGER NOT NULL CHECK (standard_fee > 0),
    max_fee      INTEGER NOT NULL CHECK (max_fee > 0),
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS {s}.campaigns (
    id       SERIAL PRIMARY KEY,
    name     TEXT NOT NULL UNIQUE,
    product  TEXT
);
CREATE TABLE IF NOT EXISTS {s}.invitations (
    id               SERIAL PRIMARY KEY,
    batch_id         INTEGER NOT NULL REFERENCES {s}.batches(id),
    invite_id        TEXT NOT NULL,
    creator_id       TEXT NOT NULL REFERENCES {s}.creators(creator_id),
    campaign_id      INTEGER REFERENCES {s}.campaigns(id),
    creator_name     TEXT NOT NULL,
    creator_email    TEXT NOT NULL,
    niche            TEXT,
    campaign         TEXT NOT NULL,
    product          TEXT,
    deliverables     TEXT NOT NULL,
    post_deadline    TEXT NOT NULL,
    manager_email    TEXT NOT NULL,
    standard_fee     INTEGER NOT NULL,
    max_fee          INTEGER NOT NULL,
    current_offer    INTEGER,
    requested_fee    INTEGER,
    agreed_fee       INTEGER,
    approved_cap     INTEGER,                    -- a fee above max_fee the manager explicitly approved
    max_counter_sent BOOLEAN NOT NULL DEFAULT false,
    budget_escalated BOOLEAN NOT NULL DEFAULT false,
    resolved_terms   TEXT[] NOT NULL DEFAULT '{{}}',
    clarification_sent BOOLEAN NOT NULL DEFAULT false,
    reminder_sent    BOOLEAN NOT NULL DEFAULT false,
    reminder_sent_at TIMESTAMPTZ,
    escalation_status TEXT NOT NULL DEFAULT 'NONE',  -- NONE | PENDING | RESOLVED
    manager_decision TEXT,
    manager_note     TEXT,
    do_not_contact   BOOLEAN NOT NULL DEFAULT false,
    current_status   TEXT NOT NULL,
    status_detail    TEXT,
    awaiting         TEXT NOT NULL DEFAULT 'none',    -- creator | manager | send | none
    gmail_thread_id  TEXT,
    last_processed_message_id TEXT,
    last_outbound_at TIMESTAMPTZ,
    last_outbound_delivery TEXT,
    last_inbound_at  TIMESTAMPTZ,
    pending_context  JSONB NOT NULL DEFAULT '{{}}'::jsonb,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (batch_id, invite_id),
    CHECK (agreed_fee IS NULL OR agreed_fee <= GREATEST(max_fee, COALESCE(approved_cap, 0)))
);
CREATE INDEX IF NOT EXISTS invitations_thread ON {s}.invitations(gmail_thread_id);
ALTER TABLE {s}.invitations ADD COLUMN IF NOT EXISTS final_ask_sent BOOLEAN NOT NULL DEFAULT false;
ALTER TABLE {s}.invitations ADD COLUMN IF NOT EXISTS asked_after_approval BOOLEAN NOT NULL DEFAULT false;
CREATE TABLE IF NOT EXISTS {s}.conversation_threads (
    gmail_thread_id TEXT PRIMARY KEY,
    invitation_pk   INTEGER REFERENCES {s}.invitations(id),
    batch_id        INTEGER REFERENCES {s}.batches(id),
    kind            TEXT NOT NULL,                -- creator | escalation | summary | notice
    escalation_id   INTEGER,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS {s}.email_messages (
    id               SERIAL PRIMARY KEY,
    invitation_pk    INTEGER REFERENCES {s}.invitations(id),
    batch_id         INTEGER REFERENCES {s}.batches(id),
    direction        TEXT NOT NULL,              -- in | out
    role             TEXT NOT NULL,              -- creator | manager
    purpose          TEXT,
    idempotency_key  TEXT UNIQUE,
    gmail_message_id TEXT UNIQUE,
    gmail_thread_id  TEXT,
    gmail_draft_id   TEXT,
    rfc_message_id   TEXT,
    subject          TEXT,
    from_addr        TEXT,
    to_addr          TEXT,
    body             TEXT,
    delivery         TEXT NOT NULL,              -- queued | sending | sent | drafted | received | failed | uncertain
    escalation_id    INTEGER,
    attempts         INTEGER NOT NULL DEFAULT 0,
    composed_by      TEXT,                       -- gemini | template
    error            TEXT,
    analysis         JSONB,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS email_messages_inv ON {s}.email_messages(invitation_pk);
CREATE TABLE IF NOT EXISTS {s}.negotiation_events (
    id            SERIAL PRIMARY KEY,
    invitation_pk INTEGER NOT NULL REFERENCES {s}.invitations(id),
    event         TEXT NOT NULL,
    from_status   TEXT,
    to_status     TEXT,
    detail        JSONB NOT NULL DEFAULT '{{}}'::jsonb,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS {s}.offers (
    id            SERIAL PRIMARY KEY,
    invitation_pk INTEGER NOT NULL REFERENCES {s}.invitations(id),
    party         TEXT NOT NULL,                 -- brand | creator | manager
    kind          TEXT NOT NULL,                 -- standard | agree_requested | max_counter | manager_override | request | accepted
    amount        INTEGER NOT NULL,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS {s}.escalations (
    id              SERIAL PRIMARY KEY,
    invitation_pk   INTEGER NOT NULL REFERENCES {s}.invitations(id),
    kind            TEXT NOT NULL,               -- SPECIAL_TERMS | CONTENT_RIGHTS | EXCLUSIVITY | BUDGET | CAMPAIGN_QUESTION
    creator_request TEXT NOT NULL,
    reason          TEXT NOT NULL,
    requested_fee   INTEGER,
    over_max        BOOLEAN NOT NULL DEFAULT false,  -- fee above max_fee after the one counteroffer
    status          TEXT NOT NULL DEFAULT 'PENDING',  -- PENDING | AWAITING_CLARIFICATION | RESOLVED
    gmail_thread_id TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    resolved_at     TIMESTAMPTZ
);
CREATE UNIQUE INDEX IF NOT EXISTS one_open_escalation ON {s}.escalations(invitation_pk) WHERE status <> 'RESOLVED';
CREATE TABLE IF NOT EXISTS {s}.manager_decisions (
    id               SERIAL PRIMARY KEY,
    escalation_id    INTEGER NOT NULL REFERENCES {s}.escalations(id),
    gmail_message_id TEXT UNIQUE,
    decision         TEXT NOT NULL,              -- APPROVED | REJECTED | ALTERNATIVE_TERMS | UNCLEAR
    approved_fee     INTEGER,
    note             TEXT,
    raw_text         TEXT,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS {s}.processed_messages (
    gmail_message_id TEXT PRIMARY KEY,
    outcome          TEXT NOT NULL,
    invitation_pk    INTEGER,
    processed_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS {s}.monitor_events (
    id         SERIAL PRIMARY KEY,
    kind       TEXT NOT NULL,
    detail     JSONB NOT NULL DEFAULT '{{}}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS {s}.do_not_contact (
    email      TEXT PRIMARY KEY,
    creator_id TEXT,
    name       TEXT,
    reason     TEXT NOT NULL,
    source     TEXT NOT NULL,                    -- creator_opt_out | manager
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS {s}.app_settings (
    key   TEXT PRIMARY KEY,
    value JSONB NOT NULL
);
"""

_IDENT = re.compile(r"^[a-z_][a-z0-9_]{0,40}$")


def _adapt(params):
    if params is None:
        return None
    if isinstance(params, dict):  # named params
        return {k: (Jsonb(v) if isinstance(v, dict) else v) for k, v in params.items()}
    return [Jsonb(v) if isinstance(v, dict) else v for v in params]  # lists stay Postgres arrays; wrap JSON lists in Jsonb


class DB:
    def __init__(self, url: str, schema: str = "glowleaf"):
        if not url:
            raise RuntimeError("GLOWLEAF_DATABASE_URL is not set")
        if not _IDENT.match(schema):
            raise ValueError(f"bad schema name {schema!r}")
        self.url = re.sub(r"-pooler(\.)", r"\1", url, count=1)  # direct endpoint: stable session state
        self.schema = schema
        self._local = threading.local()

    # ---- connection ------------------------------------------------------------------------------------
    def _conn(self) -> psycopg.Connection:
        c = getattr(self._local, "conn", None)
        if c is None or c.closed:
            # A silently dropped connection (Wi-Fi change, Neon compute restart) must fail fast instead of
            # waiting forever: TCP keepalives + a user timeout + a server-side statement timeout.
            c = psycopg.connect(self.url, autocommit=True, row_factory=dict_row, connect_timeout=20,
                                prepare_threshold=None, keepalives=1, keepalives_idle=20, keepalives_interval=5,
                                keepalives_count=3, tcp_user_timeout=45000,
                                options="-c statement_timeout=60000 -c idle_in_transaction_session_timeout=120000")
            c.execute(f"SET search_path TO {self.schema}")
            self._local.conn = c
        return c

    def _run(self, sql: str, params=None):
        for attempt in (1, 2):
            try:
                return self._conn().execute(sql, _adapt(params))
            except psycopg.OperationalError:
                if getattr(self._local, "in_tx", False) or attempt == 2:
                    raise
                log.warning("Neon connection dropped; reconnecting")
                self._local.conn = None

    def all(self, sql: str, params=None) -> list[dict]:
        cur = self._run(sql, params)
        return cur.fetchall() if cur.description else []

    def one(self, sql: str, params=None) -> dict | None:
        cur = self._run(sql, params)
        return cur.fetchone() if cur.description else None

    def val(self, sql: str, params=None) -> Any:
        row = self.one(sql, params)
        return next(iter(row.values())) if row else None

    def exec(self, sql: str, params=None) -> int:
        return self._run(sql, params).rowcount

    @contextmanager
    def tx(self):
        c = self._conn()
        self._local.in_tx = True
        try:
            with c.transaction():
                yield self
        finally:
            self._local.in_tx = False

    # ---- schema --------------------------------------------------------------------------------------
    def migrate(self) -> None:
        c = self._conn()
        c.execute(f"CREATE SCHEMA IF NOT EXISTS {self.schema}")
        c.execute(SCHEMA_SQL.format(s=self.schema))

    def drop_schema(self) -> None:  # tests only
        if not self.schema.startswith("glowleaf_test"):
            raise RuntimeError("refusing to drop a non-test schema")
        self._conn().execute(f"DROP SCHEMA IF EXISTS {self.schema} CASCADE")

    # ---- small helpers ----------------------------------------------------------------------------------
    def event(self, invitation_pk: int, event: str, from_status: str | None = None, to_status: str | None = None,
              **detail) -> None:
        self.exec("INSERT INTO negotiation_events (invitation_pk, event, from_status, to_status, detail) "
                  "VALUES (%s,%s,%s,%s,%s)", (invitation_pk, event, from_status, to_status, detail))

    def monitor(self, kind: str, **detail) -> None:
        self.exec("INSERT INTO monitor_events (kind, detail) VALUES (%s,%s)",
                  (kind, json.loads(json.dumps(detail, default=str))))

    def setting(self, key: str, default=None):
        row = self.one("SELECT value FROM app_settings WHERE key=%s", (key,))
        return row["value"] if row else default

    def set_setting(self, key: str, value) -> None:
        self.exec("INSERT INTO app_settings (key, value) VALUES (%s,%s) "
                  "ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value", (key, Jsonb(value)))

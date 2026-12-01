"""Credentials with automatic refresh, RFC 2822 message building, and the Gmail operations:
read (users.messages.get), search/list (users.messages.list), send and reply (users.messages.send),
and write drafts (users.drafts.create/update/list/get/send/delete)."""
from __future__ import annotations

import base64
import json
import socket
import time
from datetime import datetime, timezone
from email import policy
from email.message import EmailMessage
from email.utils import formataddr

import httplib2
import requests
from google.auth.exceptions import RefreshError, TransportError
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

from .config import GMAIL_COMPOSE_SCOPE, GMAIL_READONLY_SCOPE, REVOKE_URI, SEND_SCOPES, TOKEN_URI, Settings
from .errors import (GoogleConfigError, GmailNotConnected, GmailReconnectRequired, GmailUpstreamError,
                     InsufficientScope, InvalidEmailRequest, MessageNotFound, RateLimited, SendUncertain)
from .oauth import to_timestamp
from .store import TokenStore

REFRESH_MARGIN_SECONDS = 120  # refresh a little before Google's 1h expiry so a token never dies mid-request


def _reconnect(store: TokenStore, user_id: str, why: str) -> GmailReconnectRequired:
    store.delete(user_id)  # the refresh token is dead; don't keep retrying it
    return GmailReconnectRequired(f"{why} Reconnect Gmail via /auth/google.", connect_url="/auth/google")


def _refresh_error_code(e: RefreshError) -> str:
    data = e.args[1] if len(e.args) > 1 else None
    if isinstance(data, dict):
        return str(data.get("error", ""))
    return "invalid_grant" if "invalid_grant" in str(e) else ""


def get_credentials(settings: Settings, store: TokenStore, user_id: str,
                    required_scope: str | tuple[str, ...] = SEND_SCOPES, *,
                    force_refresh: bool = False) -> Credentials:
    """Valid credentials for this user, refreshing (and persisting) the access token when it is close to expiry."""
    tok = store.get(user_id)
    if tok is None:
        raise GmailNotConnected("Gmail is not connected for this user.", connect_url="/auth/google")
    accepted = (required_scope,) if isinstance(required_scope, str) else required_scope
    if not any(s in tok.scopes for s in accepted):
        raise InsufficientScope(f"The stored grant does not include {accepted[0].rsplit('/', 1)[-1]}. "
                                "Reconnect Gmail.", connect_url="/auth/google")

    expiry = datetime.fromtimestamp(tok.expires_at, timezone.utc).replace(tzinfo=None) if tok.expires_at else None
    creds = Credentials(token=tok.access_token, refresh_token=tok.refresh_token, token_uri=TOKEN_URI,
                        client_id=settings.client_id, client_secret=settings.client_secret, scopes=tok.scopes,
                        expiry=expiry)

    if not force_refresh and creds.token and tok.expires_at and tok.expires_at - time.time() > REFRESH_MARGIN_SECONDS:
        return creds

    try:
        creds.refresh(Request())
    except RefreshError as e:
        code = _refresh_error_code(e)
        if code == "invalid_grant":
            raise _reconnect(store, user_id, "Google access was revoked or expired.") from e
        if code in ("invalid_client", "unauthorized_client"):
            raise GoogleConfigError(f"Token refresh rejected ({code}): check GOOGLE_CLIENT_ID / SECRET.") from e
        raise GmailUpstreamError(f"Could not refresh the Google access token ({code or 'unknown error'}).") from e
    except TransportError as e:
        raise GmailUpstreamError("Could not reach Google to refresh the access token; try again.") from e

    store.update_access_token(user_id, creds.token, to_timestamp(creds.expiry),
                              refresh_token=creds.refresh_token if creds.refresh_token != tok.refresh_token else None)
    return creds


def build_raw_message(*, to: str, subject: str, body: str, sender: str | None = None,
                      sender_name: str | None = None, in_reply_to: str | None = None,
                      references: str | None = None) -> str:
    """RFC 2822 message → base64url string, as users.messages.send expects in `raw`.

    EmailMessage handles non-ASCII subjects/bodies (RFC 2047 / quoted-printable) and refuses CR/LF in headers.
    In-Reply-To / References make the reply thread correctly in the recipient's mail client too.
    """
    msg = EmailMessage()
    msg["To"] = to
    if sender:  # Gmail sets From to the authenticated account (or a verified alias) regardless
        msg["From"] = formataddr((sender_name, sender)) if sender_name else sender
    msg["Subject"] = subject
    if in_reply_to:
        msg["In-Reply-To"] = in_reply_to
        msg["References"] = f"{references} {in_reply_to}".strip() if references else in_reply_to
    msg.set_content(body)
    return base64.urlsafe_b64encode(msg.as_bytes(policy=policy.SMTP)).decode("ascii")


def _build_service(creds: Credentials):
    return build("gmail", "v1", credentials=creds, cache_discovery=False)  # discovery doc ships with the library


def _http_error_reason(e: HttpError) -> tuple[str, str]:
    try:
        err = json.loads(e.content.decode()).get("error", {})
        reasons = [d.get("reason", "") for d in err.get("errors", [])] + [d.get("reason", "") for d in err.get("details", [])]
        return next((r for r in reasons if r), ""), err.get("message", "")
    except (ValueError, AttributeError):
        return "", ""


def _map_http_error(e: HttpError, store: TokenStore, user_id: str) -> Exception:
    status = e.resp.status
    reason, message = _http_error_reason(e)
    if status == 400:
        return InvalidEmailRequest(f"Gmail rejected the request: {message or 'bad request'}")
    if status == 401:
        return _reconnect(store, user_id, "Gmail rejected the access token.")
    if status == 404:
        return MessageNotFound(f"Gmail message not found: {message or 'not found'}")
    if status == 403:
        if reason in ("insufficientPermissions", "ACCESS_TOKEN_SCOPE_INSUFFICIENT"):
            return InsufficientScope("The Gmail grant lacks a required permission. Reconnect Gmail.",
                                     connect_url="/auth/google")
        if reason in ("userRateLimitExceeded", "rateLimitExceeded", "dailyLimitExceeded", "quotaExceeded"):
            return RateLimited(f"Gmail sending limit reached ({reason}). Try again later.")
        if reason in ("accessNotConfigured", "SERVICE_DISABLED"):
            return GoogleConfigError("The Gmail API is not enabled in your Google Cloud project.")
        return GmailUpstreamError(f"Gmail refused the request: {message or reason or 'forbidden'}", status=403)
    if status == 429:
        return RateLimited("Gmail rate limit hit. Try again shortly.")
    return GmailUpstreamError(f"Gmail error {status}: {message or 'server error'}", status=status)


def _execute_read(request, store: TokenStore, user_id: str, *, retries: int = 3):
    """Runs a Gmail call that sends nothing. Idempotent calls retry transient 5xx/429 with backoff;
    draft create/update pass retries=0 so a timeout can't leave duplicate drafts."""
    try:
        return request.execute(num_retries=retries)
    except HttpError as e:
        raise _map_http_error(e, store, user_id) from e
    except RefreshError as e:
        raise _reconnect(store, user_id, "Google access was revoked.") from e
    except (httplib2.HttpLib2Error, socket.timeout, TimeoutError, ConnectionError, OSError) as e:
        raise GmailUpstreamError(f"Could not reach Gmail ({type(e).__name__}); try again.") from e


def _headers(payload: dict) -> dict[str, str]:
    """Header names are case-insensitive; keep the first occurrence under a lower-cased key."""
    out: dict[str, str] = {}
    for h in payload.get("headers", []):
        out.setdefault(h.get("name", "").lower(), h.get("value", ""))
    return out


def _decode(data: str) -> str:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)).decode("utf-8", errors="replace")


def _extract_body(payload: dict) -> tuple[str, str]:
    """Returns (text/plain, text/html) from a format=full payload, walking multipart trees."""
    plain, html = [], []

    def walk(part: dict) -> None:
        mime = part.get("mimeType", "")
        data = part.get("body", {}).get("data")
        if part.get("filename"):  # attachment, not body
            return
        if data and mime == "text/plain":
            plain.append(_decode(data))
        elif data and mime == "text/html":
            html.append(_decode(data))
        for child in part.get("parts", []) or []:
            walk(child)

    walk(payload)
    return "\n".join(plain), "\n".join(html)


def _summarize(msg: dict) -> dict:
    h = _headers(msg.get("payload", {}))
    return {"id": msg.get("id"), "threadId": msg.get("threadId"), "from": h.get("from"), "to": h.get("to"),
            "subject": h.get("subject"), "date": h.get("date"), "snippet": msg.get("snippet"),
            "labelIds": msg.get("labelIds", []), "internalDate": int(msg.get("internalDate") or 0)}


_SUMMARY_HEADERS = ["From", "To", "Subject", "Date"]


def list_messages(settings: Settings, store: TokenStore, user_id: str, *, query: str = "", max_results: int = 10,
                  label_ids: list[str] | None = None) -> list[dict]:
    """Lists (or, with `query`, searches) messages using Gmail search syntax, e.g. 'from:x is:unread newer_than:7d'.

    Returns summaries newest first: {"id", "threadId", "from", "to", "subject", "date", "snippet", "labelIds"}.
    """
    creds = get_credentials(settings, store, user_id, GMAIL_READONLY_SCOPE)
    service = _build_service(creds)
    max_results = max(1, min(int(max_results), 100))
    params = {"userId": "me", "maxResults": max_results}
    if query:
        params["q"] = query
    if label_ids:
        params["labelIds"] = label_ids
    ids = _execute_read(service.users().messages().list(**params), store, user_id).get("messages", [])
    return [_summarize(_execute_read(service.users().messages().get(
                userId="me", id=m["id"], format="metadata", metadataHeaders=_SUMMARY_HEADERS), store, user_id))
            for m in ids]


def search_messages(settings: Settings, store: TokenStore, user_id: str, query: str, max_results: int = 10) -> list[dict]:
    if not query.strip():
        raise InvalidEmailRequest("Search query must not be empty.")
    return list_messages(settings, store, user_id, query=query, max_results=max_results)


def get_message(settings: Settings, store: TokenStore, user_id: str, message_id: str) -> dict:
    """Full message: summary fields plus cc, reply_to, message_id_header, references, body_text, body_html."""
    creds = get_credentials(settings, store, user_id, GMAIL_READONLY_SCOPE)
    service = _build_service(creds)
    msg = _execute_read(service.users().messages().get(userId="me", id=message_id, format="full"), store, user_id)
    payload = msg.get("payload", {})
    h = _headers(payload)
    text, html = _extract_body(payload)
    return {**_summarize(msg), "cc": h.get("cc"), "reply_to": h.get("reply-to"),
            "message_id_header": h.get("message-id"), "references": h.get("references"),
            "body_text": text, "body_html": html,
            # signals that the message was machine-sent (newsletters, notifications, auto-replies)
            "auto_submitted": h.get("auto-submitted"), "precedence": h.get("precedence"),
            "list_unsubscribe": h.get("list-unsubscribe")}


def get_profile(settings: Settings, store: TokenStore, user_id: str) -> dict:
    """users.getProfile: {"emailAddress", "messagesTotal", "threadsTotal", "historyId"}. A cheap auth check."""
    creds = get_credentials(settings, store, user_id, GMAIL_READONLY_SCOPE)
    return _execute_read(_build_service(creds).users().getProfile(userId="me"), store, user_id)


def send_email(settings: Settings, store: TokenStore, user_id: str, *, to: str, subject: str, body: str) -> dict:
    """Sends as the user's connected Gmail account. Returns {"id", "threadId", "from"}."""
    tok = store.get(user_id)
    raw = build_raw_message(to=to, subject=subject, body=body, sender=tok.google_email if tok else None)
    return _send_raw(settings, store, user_id, {"raw": raw})


def _reply_message(settings: Settings, store: TokenStore, user_id: str, message_id: str, *, body: str,
                   reply_all: bool) -> dict:
    """{"raw", "threadId"} for a reply: To = Reply-To/From, Subject 'Re: …', In-Reply-To/References."""
    original = get_message(settings, store, user_id, message_id)
    tok = store.get(user_id)
    me = (tok.google_email or "").lower() if tok else ""
    to = original["reply_to"] or original["from"]
    if not to:
        raise InvalidEmailRequest("The original message has no From/Reply-To address to reply to.")
    if reply_all:
        others = [a.strip() for f in (original["to"], original["cc"]) if f for a in f.split(",")]
        to = ", ".join([to] + [a for a in others if a and me not in a.lower()])
    subject = original["subject"] or ""
    if not subject.lower().startswith("re:"):
        subject = f"Re: {subject}".strip()
    raw = build_raw_message(to=to, subject=subject, body=body, sender=tok.google_email if tok else None,
                            in_reply_to=original["message_id_header"], references=original["references"])
    return {"raw": raw, "threadId": original["threadId"]}


def reply_to_message(settings: Settings, store: TokenStore, user_id: str, message_id: str, *, body: str,
                     reply_all: bool = False) -> dict:
    """Replies in the original thread. Returns {"id", "threadId", "from"}."""
    message = _reply_message(settings, store, user_id, message_id, body=body, reply_all=reply_all)
    return _send_raw(settings, store, user_id, message)


def _send_raw(settings: Settings, store: TokenStore, user_id: str, message: dict) -> dict:
    creds = get_credentials(settings, store, user_id, SEND_SCOPES)
    req = _build_service(creds).users().messages().send(userId="me", body=message)
    return _execute_send(req, store, user_id)


def _execute_send(request, store: TokenStore, user_id: str) -> dict:
    tok = store.get(user_id)
    try:
        # num_retries=0 on purpose: retrying a send after a 5xx/timeout can deliver the email twice.
        resp = request.execute(num_retries=0)
    except HttpError as e:
        raise _map_http_error(e, store, user_id) from e
    except RefreshError as e:  # the client library auto-refreshes on a 401 and that refresh failed
        raise _reconnect(store, user_id, "Google access was revoked.") from e
    except httplib2.HttpLib2Error as e:  # DNS/connect failure before anything was sent
        raise GmailUpstreamError(f"Could not reach Gmail ({type(e).__name__}); try again.") from e
    except (socket.timeout, TimeoutError, ConnectionError, OSError) as e:
        raise SendUncertain("The connection to Gmail dropped during send; check the Sent folder before retrying.") from e
    return {"id": resp.get("id"), "threadId": resp.get("threadId"), "from": tok.google_email if tok else None}


# --- drafts (gmail.compose) --------------------------------------------------------------------------------------
def _draft_message(settings: Settings, store: TokenStore, user_id: str, *, to: str | None, subject: str | None,
                   body: str, reply_to_message_id: str | None, reply_all: bool) -> dict:
    if reply_to_message_id:
        return _reply_message(settings, store, user_id, reply_to_message_id, body=body, reply_all=reply_all)
    if not to or not subject:
        raise InvalidEmailRequest("A new draft needs `to` and `subject` (or `reply_to_message_id`).")
    tok = store.get(user_id)
    return {"raw": build_raw_message(to=to, subject=subject, body=body, sender=tok.google_email if tok else None)}


def _draft_summary(d: dict) -> dict:
    msg = d.get("message", {})
    out = {"draft_id": d.get("id"), "message_id": msg.get("id"), "threadId": msg.get("threadId")}
    if "payload" in msg:
        h = _headers(msg["payload"])
        text, _ = _extract_body(msg["payload"])
        out.update(to=h.get("to"), subject=h.get("subject"), snippet=msg.get("snippet"), body_text=text)
    return out


def create_draft(settings: Settings, store: TokenStore, user_id: str, *, body: str, to: str | None = None,
                 subject: str | None = None, reply_to_message_id: str | None = None,
                 reply_all: bool = False) -> dict:
    """Writes a draft (new, or a threaded reply when `reply_to_message_id` is given). Nothing is sent.

    Returns {"draft_id", "message_id", "threadId"}. It appears in the user's Gmail Drafts folder.
    """
    message = _draft_message(settings, store, user_id, to=to, subject=subject, body=body,
                             reply_to_message_id=reply_to_message_id, reply_all=reply_all)
    creds = get_credentials(settings, store, user_id, GMAIL_COMPOSE_SCOPE)
    req = _build_service(creds).users().drafts().create(userId="me", body={"message": message})
    return _draft_summary(_execute_read(req, store, user_id, retries=0))


def update_draft(settings: Settings, store: TokenStore, user_id: str, draft_id: str, *, body: str,
                 to: str | None = None, subject: str | None = None, reply_to_message_id: str | None = None,
                 reply_all: bool = False) -> dict:
    """Replaces the draft's content entirely (Gmail has no partial draft update)."""
    message = _draft_message(settings, store, user_id, to=to, subject=subject, body=body,
                             reply_to_message_id=reply_to_message_id, reply_all=reply_all)
    creds = get_credentials(settings, store, user_id, GMAIL_COMPOSE_SCOPE)
    req = _build_service(creds).users().drafts().update(userId="me", id=draft_id,
                                                         body={"id": draft_id, "message": message})
    return _draft_summary(_execute_read(req, store, user_id, retries=0))


def list_drafts(settings: Settings, store: TokenStore, user_id: str, max_results: int = 10) -> list[dict]:
    creds = get_credentials(settings, store, user_id, GMAIL_COMPOSE_SCOPE)
    service = _build_service(creds)
    req = service.users().drafts().list(userId="me", maxResults=max(1, min(int(max_results), 100)))
    drafts = _execute_read(req, store, user_id).get("drafts", [])
    return [_draft_summary(_execute_read(service.users().drafts().get(userId="me", id=d["id"], format="full"),
                                         store, user_id)) for d in drafts]


def get_draft(settings: Settings, store: TokenStore, user_id: str, draft_id: str) -> dict:
    creds = get_credentials(settings, store, user_id, GMAIL_COMPOSE_SCOPE)
    req = _build_service(creds).users().drafts().get(userId="me", id=draft_id, format="full")
    return _draft_summary(_execute_read(req, store, user_id))


def send_draft(settings: Settings, store: TokenStore, user_id: str, draft_id: str) -> dict:
    """Sends an existing draft as-is. Returns {"id", "threadId", "from"} of the sent message."""
    creds = get_credentials(settings, store, user_id, GMAIL_COMPOSE_SCOPE)
    req = _build_service(creds).users().drafts().send(userId="me", body={"id": draft_id})
    return _execute_send(req, store, user_id)


def delete_draft(settings: Settings, store: TokenStore, user_id: str, draft_id: str) -> None:
    """Discards a draft (Gmail deletes drafts immediately; they do not go to Trash)."""
    creds = get_credentials(settings, store, user_id, GMAIL_COMPOSE_SCOPE)
    _execute_read(_build_service(creds).users().drafts().delete(userId="me", id=draft_id), store, user_id)


def disconnect(store: TokenStore, user_id: str) -> bool:
    """Revokes the grant at Google (best effort) and forgets the tokens. Returns whether Google confirmed."""
    tok = store.get(user_id)
    if tok is None:
        return False
    revoked = False
    try:
        r = requests.post(REVOKE_URI, data={"token": tok.refresh_token}, timeout=10)
        revoked = r.status_code == 200
    except requests.RequestException:
        pass
    store.delete(user_id)
    return revoked

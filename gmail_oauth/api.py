"""FastAPI routes. Use `create_app()` standalone, or `include_gmail_oauth(app)` to mount into an existing app.

Routes:
    GET  /auth/google              → 302 to Google's consent screen
    GET  /auth/google/callback     → exchanges the code, stores tokens
    GET  /auth/google/status       → {"connected", "email"}
    POST /auth/google/disconnect   → revokes + forgets tokens
    POST /send-email               → {"to", "subject", "body"} → {"id", "threadId", "from"}
    GET  /messages?q=&max_results= → list / search (Gmail search syntax) → [{"id", "threadId", "from", ...}]
    GET  /messages/{id}            → full message incl. body_text / body_html
    POST /messages/{id}/reply      → {"body", "reply_all"?} → {"id", "threadId", "from"}
    GET  /drafts                   → {"drafts": [...]}
    POST /drafts                   → {"to", "subject", "body"} or {"reply_to_message_id", "body"} → draft (not sent)
    GET  /drafts/{id}              → draft incl. body_text
    PUT  /drafts/{id}              → same body as POST; replaces the draft's content
    POST /drafts/{id}/send         → sends the draft → {"id", "threadId", "from"}
    DELETE /drafts/{id}            → discards the draft
"""
from __future__ import annotations

import hmac
import re
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, FastAPI, Path, Query, Request
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, Field, field_validator

from . import gmail, oauth
from .config import Settings, load_settings
from .errors import AuthRequired, GmailOAuthError, NotConfigured, OAuthDenied, OAuthStateInvalid
from .store import STATE_TTL_SECONDS, TokenStore

STATE_COOKIE = "gmail_oauth_state"
_EMAIL_RE = re.compile(r"^[^@\s<>,;\"]+@[^@\s<>,;\"]+\.[^@\s<>,;\"]+$")


class GmailOAuthService:
    def __init__(self, settings: Settings):
        self.settings = settings
        self._store: TokenStore | None = None

    @property
    def store(self) -> TokenStore:
        missing = self.settings.missing()
        if missing:
            raise NotConfigured(f"Missing environment variables: {', '.join(missing)}", missing=missing)
        if self._store is None:
            self._store = TokenStore(self.settings.db_path, self.settings.token_encryption_key)
        return self._store


def _service(request: Request) -> GmailOAuthService:
    return request.app.state.gmail_oauth


# ------------------------------------------------------------------------------------------------------------
# PLUG IN YOUR AUTH HERE. Return the id of the logged-in user of *your* app (session cookie, JWT, etc.).
# The dev fallback trusts a header/query param and must never be enabled in production.
# ------------------------------------------------------------------------------------------------------------
def get_current_user_id(request: Request) -> str:
    svc = _service(request)
    if svc.settings.dev_auth:
        user_id = request.headers.get("X-User-Id") or request.query_params.get("user_id")
        if user_id:
            return user_id
        raise AuthRequired("Dev auth: pass an X-User-Id header (or ?user_id= on /auth/google).")
    raise AuthRequired("No user authentication is wired up: replace gmail_oauth.api.get_current_user_id "
                       "or set GMAIL_OAUTH_DEV_AUTH=true for local testing.")


class SendEmailIn(BaseModel):
    to: str = Field(..., max_length=320)
    subject: str = Field(..., min_length=1, max_length=900)
    body: str = Field(..., min_length=1, max_length=500_000)

    @field_validator("to")
    @classmethod
    def _one_address(cls, v: str) -> str:
        v = v.strip()
        if not _EMAIL_RE.match(v):
            raise ValueError("must be a single valid email address")
        return v

    @field_validator("subject")
    @classmethod
    def _no_header_injection(cls, v: str) -> str:
        if "\r" in v or "\n" in v:
            raise ValueError("must not contain line breaks")
        return v.strip()


class ReplyIn(BaseModel):
    body: str = Field(..., min_length=1, max_length=500_000)
    reply_all: bool = False


class DraftIn(BaseModel):
    body: str = Field(..., min_length=1, max_length=500_000)
    to: str | None = Field(None, max_length=320)
    subject: str | None = Field(None, max_length=900)
    reply_to_message_id: str | None = Field(None, pattern=r"^[A-Za-z0-9_-]{1,64}$")
    reply_all: bool = False

    @field_validator("to")
    @classmethod
    def _one_address(cls, v: str | None) -> str | None:
        return None if v is None else SendEmailIn._one_address(v)

    @field_validator("subject")
    @classmethod
    def _no_header_injection(cls, v: str | None) -> str | None:
        return None if v is None else SendEmailIn._no_header_injection(v)


_DRAFT_ID = Path(..., pattern=r"^[A-Za-z0-9_-]{1,64}$")
_MESSAGE_ID = Path(..., pattern=r"^[A-Za-z0-9_-]{1,64}$")

router = APIRouter()


@router.get("/auth/google")
def auth_google(request: Request, user_id: str = Depends(get_current_user_id)):
    svc = _service(request)
    url, state = oauth.start_authorization(svc.settings, svc.store, user_id)
    resp = RedirectResponse(url, status_code=302)
    # Ties the flow to this browser, so nobody can trick a victim into finishing *their* flow
    # and linking the victim's Gmail to the attacker's account.
    resp.set_cookie(STATE_COOKIE, state, max_age=STATE_TTL_SECONDS, httponly=True, samesite="lax",
                    secure=svc.settings.secure_cookies, path="/auth/google")
    return resp


@router.get("/auth/google/callback")
def auth_google_callback(request: Request, code: str | None = Query(None), state: str | None = Query(None),
                         error: str | None = Query(None)):
    svc = _service(request)
    try:
        if error:  # e.g. access_denied when the user clicks Cancel
            raise OAuthDenied(f"Google sign-in was not completed ({error}).")
        if not code or not state:
            raise OAuthStateInvalid("Missing code or state in the callback.")
        cookie = request.cookies.get(STATE_COOKIE, "")
        if not hmac.compare_digest(cookie.encode(), state.encode()):
            raise OAuthStateInvalid("This sign-in was started in a different browser or has expired. Start again.")
        result = oauth.complete_authorization(svc.settings, svc.store, state=state, code=code)
    except GmailOAuthError as e:
        if svc.settings.post_connect_redirect:
            resp = _redirect_back(svc, gmail="error", reason=e.code)
        else:
            resp = JSONResponse(e.to_dict(), status_code=e.status_code)
        resp.delete_cookie(STATE_COOKIE, path="/auth/google")
        return resp

    if svc.settings.post_connect_redirect:
        resp = _redirect_back(svc, gmail="connected")
    else:
        resp = JSONResponse({"connected": True, "email": result.google_email})
    resp.delete_cookie(STATE_COOKIE, path="/auth/google")
    return resp


def _redirect_back(svc: GmailOAuthService, **params) -> RedirectResponse:
    base = svc.settings.post_connect_redirect
    return RedirectResponse(f"{base}{'&' if '?' in base else '?'}{urlencode(params)}", status_code=302)


@router.get("/auth/google/status")
def auth_status(request: Request, user_id: str = Depends(get_current_user_id)):
    tok = _service(request).store.get(user_id)
    return {"connected": tok is not None, "email": tok.google_email if tok else None}


@router.post("/auth/google/disconnect")
def auth_disconnect(request: Request, user_id: str = Depends(get_current_user_id)):
    revoked = gmail.disconnect(_service(request).store, user_id)
    return {"connected": False, "revoked_at_google": revoked}


@router.post("/send-email")
def send_email(payload: SendEmailIn, request: Request, user_id: str = Depends(get_current_user_id)):
    svc = _service(request)
    return gmail.send_email(svc.settings, svc.store, user_id, to=payload.to, subject=payload.subject,
                            body=payload.body)


@router.get("/messages")
def list_messages(request: Request, q: str = Query("", max_length=2000), max_results: int = Query(10, ge=1, le=100),
                  user_id: str = Depends(get_current_user_id)):
    svc = _service(request)
    return {"messages": gmail.list_messages(svc.settings, svc.store, user_id, query=q, max_results=max_results)}


@router.get("/messages/{message_id}")
def get_message(request: Request, message_id: str = _MESSAGE_ID, user_id: str = Depends(get_current_user_id)):
    svc = _service(request)
    return gmail.get_message(svc.settings, svc.store, user_id, message_id)


@router.post("/messages/{message_id}/reply")
def reply(payload: ReplyIn, request: Request, message_id: str = _MESSAGE_ID,
          user_id: str = Depends(get_current_user_id)):
    svc = _service(request)
    return gmail.reply_to_message(svc.settings, svc.store, user_id, message_id, body=payload.body,
                                  reply_all=payload.reply_all)


@router.get("/drafts")
def list_drafts(request: Request, max_results: int = Query(10, ge=1, le=100),
                user_id: str = Depends(get_current_user_id)):
    svc = _service(request)
    return {"drafts": gmail.list_drafts(svc.settings, svc.store, user_id, max_results=max_results)}


@router.post("/drafts")
def create_draft(payload: DraftIn, request: Request, user_id: str = Depends(get_current_user_id)):
    svc = _service(request)
    return gmail.create_draft(svc.settings, svc.store, user_id, **payload.model_dump())


@router.get("/drafts/{draft_id}")
def get_draft(request: Request, draft_id: str = _DRAFT_ID, user_id: str = Depends(get_current_user_id)):
    svc = _service(request)
    return gmail.get_draft(svc.settings, svc.store, user_id, draft_id)


@router.put("/drafts/{draft_id}")
def update_draft(payload: DraftIn, request: Request, draft_id: str = _DRAFT_ID,
                 user_id: str = Depends(get_current_user_id)):
    svc = _service(request)
    return gmail.update_draft(svc.settings, svc.store, user_id, draft_id, **payload.model_dump())


@router.post("/drafts/{draft_id}/send")
def send_draft(request: Request, draft_id: str = _DRAFT_ID, user_id: str = Depends(get_current_user_id)):
    svc = _service(request)
    return gmail.send_draft(svc.settings, svc.store, user_id, draft_id)


@router.delete("/drafts/{draft_id}")
def delete_draft(request: Request, draft_id: str = _DRAFT_ID, user_id: str = Depends(get_current_user_id)):
    svc = _service(request)
    gmail.delete_draft(svc.settings, svc.store, user_id, draft_id)
    return {"deleted": True, "draft_id": draft_id}


async def _handle_error(_: Request, exc: GmailOAuthError) -> JSONResponse:
    return JSONResponse(exc.to_dict(), status_code=exc.status_code)


def include_gmail_oauth(app: FastAPI, settings: Settings | None = None) -> None:
    app.state.gmail_oauth = GmailOAuthService(settings or load_settings())
    app.add_exception_handler(GmailOAuthError, _handle_error)
    app.include_router(router)


def create_app(settings: Settings | None = None) -> FastAPI:
    app = FastAPI(title="Gmail OAuth")
    include_gmail_oauth(app, settings)
    return app


app = create_app()

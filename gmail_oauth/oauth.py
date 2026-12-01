"""Authorization-code flow with PKCE: build the consent URL, then exchange the code for tokens."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

from google.auth import jwt
from google_auth_oauthlib.flow import Flow
from oauthlib.oauth2.rfc6749.errors import OAuth2Error
from requests.exceptions import RequestException

from .config import Settings

GMAIL_SCOPE_PREFIX = "https://www.googleapis.com/auth/gmail."
from .errors import (GoogleConfigError, GmailUpstreamError, MissingRefreshToken, MissingScope, OAuthExchangeFailed,
                     OAuthStateInvalid)
from .store import TokenStore


@dataclass
class ConnectResult:
    user_id: str
    google_email: str | None


def _flow(settings: Settings, **kwargs) -> Flow:
    return Flow.from_client_config(settings.client_config(), scopes=list(settings.scopes),
                                   redirect_uri=settings.redirect_uri, **kwargs)


def to_timestamp(expiry: datetime | None) -> float | None:
    """google-auth uses naive UTC datetimes."""
    return None if expiry is None else expiry.replace(tzinfo=timezone.utc).timestamp()


def start_authorization(settings: Settings, store: TokenStore, user_id: str) -> tuple[str, str]:
    """Returns (consent_url, state). The state is bound to the user and to a PKCE verifier kept server-side."""
    flow = _flow(settings, autogenerate_code_verifier=True)  # PKCE (from_client_config defaults this off)
    url, state = flow.authorization_url(
        access_type="offline",  # → refresh token
        prompt="consent",       # → always re-issue the refresh token, even if the user granted access before
    )
    store.put_state(state, user_id, flow.code_verifier)
    return url, state


def complete_authorization(settings: Settings, store: TokenStore, *, state: str, code: str) -> ConnectResult:
    pending = store.pop_state(state)
    if pending is None:
        raise OAuthStateInvalid("This sign-in link expired or was already used. Start again from /auth/google.")
    user_id, code_verifier = pending

    flow = _flow(settings, state=state, code_verifier=code_verifier)
    try:
        flow.fetch_token(code=code)
    except OAuth2Error as e:
        if e.error in ("invalid_client", "unauthorized_client", "redirect_uri_mismatch"):
            raise GoogleConfigError(f"Google rejected the client configuration: {e.error}. "
                                    "Check GOOGLE_CLIENT_ID / SECRET / REDIRECT_URI.") from e
        raise OAuthExchangeFailed(f"Could not exchange the authorization code ({e.error}). Try connecting again.") from e
    except RequestException as e:
        raise GmailUpstreamError("Could not reach Google's token endpoint; try again") from e

    token = flow.oauth2session.token
    granted = token.get("scope") or []
    granted = granted.split() if isinstance(granted, str) else list(granted)
    missing = [s for s in settings.scopes if s.startswith(GMAIL_SCOPE_PREFIX) and s not in granted]
    if missing:  # Google's consent screen lets users untick individual scopes
        raise MissingScope("Not all Gmail permissions were granted. Connect again and tick every box on the "
                           "consent screen.", missing_scopes=missing, granted_scopes=granted)

    creds = flow.credentials
    refresh_token = creds.refresh_token
    if not refresh_token:
        existing = store.get(user_id)
        if existing is None:
            raise MissingRefreshToken("Google did not return a refresh token. Remove the app at "
                                      "https://myaccount.google.com/permissions and connect again.")
        refresh_token = existing.refresh_token

    google_email = None
    if creds.id_token:  # received straight from Google's token endpoint over TLS, so no signature check needed
        try:
            google_email = jwt.decode(creds.id_token, verify=False).get("email")
        except ValueError:
            pass

    store.save_tokens(user_id, refresh_token=refresh_token, access_token=creds.token,
                      expires_at=to_timestamp(creds.expiry), scopes=granted, google_email=google_email)
    return ConnectResult(user_id=user_id, google_email=google_email)

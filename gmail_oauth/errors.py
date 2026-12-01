"""Every failure the API can return, each with an HTTP status and a stable machine-readable code."""
from __future__ import annotations


class GmailOAuthError(Exception):
    status_code = 500
    code = "internal_error"

    def __init__(self, message: str, **extra):
        super().__init__(message)
        self.message = message
        self.extra = extra

    def to_dict(self) -> dict:
        return {"error": {"code": self.code, "message": self.message, **self.extra}}


# --- configuration -------------------------------------------------------------------------------------------
class NotConfigured(GmailOAuthError):
    status_code, code = 503, "not_configured"


class GoogleConfigError(GmailOAuthError):
    """Wrong client id/secret, Gmail API not enabled, redirect URI mismatch — needs a developer, not the user."""
    status_code, code = 500, "google_config_error"


class AuthRequired(GmailOAuthError):
    status_code, code = 401, "auth_required"


# --- OAuth flow ----------------------------------------------------------------------------------------------
class OAuthStateInvalid(GmailOAuthError):
    status_code, code = 400, "oauth_state_invalid"


class OAuthDenied(GmailOAuthError):
    status_code, code = 400, "oauth_denied"


class OAuthExchangeFailed(GmailOAuthError):
    status_code, code = 400, "oauth_exchange_failed"


class MissingScope(GmailOAuthError):
    status_code, code = 400, "missing_scope"


class MissingRefreshToken(GmailOAuthError):
    status_code, code = 400, "missing_refresh_token"


# --- sending -------------------------------------------------------------------------------------------------
class GmailNotConnected(GmailOAuthError):
    status_code, code = 401, "gmail_not_connected"


class GmailReconnectRequired(GmailOAuthError):
    """Refresh token expired or revoked (user removed access, changed password, 7-day testing-mode expiry...)."""
    status_code, code = 401, "gmail_reconnect_required"


class InsufficientScope(GmailOAuthError):
    status_code, code = 403, "insufficient_scope"


class InvalidEmailRequest(GmailOAuthError):
    status_code, code = 400, "invalid_email_request"


class MessageNotFound(GmailOAuthError):
    status_code, code = 404, "message_not_found"


class RateLimited(GmailOAuthError):
    status_code, code = 429, "rate_limited"


class GmailUpstreamError(GmailOAuthError):
    status_code, code = 502, "gmail_upstream_error"


class SendUncertain(GmailOAuthError):
    """The connection broke mid-send: Gmail may or may not have accepted it. Don't blindly retry."""
    status_code, code = 504, "send_uncertain"

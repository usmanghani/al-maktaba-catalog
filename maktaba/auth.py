"""Google OpenID Connect login using google-auth + google-auth-oauthlib (Apache-2.0).

Implements authorization-code + PKCE + state + nonce and local ID-token signature,
issuer, audience, expiry and nonce validation.  Secrets are read from environment
variables loaded by the service's EnvironmentFile (never committed).
"""
from __future__ import annotations

import os
import secrets
from typing import Any, Dict, Optional, Tuple

SCOPES = ["openid", "email", "profile"]
AUTH_URI = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URI = "https://oauth2.googleapis.com/token"
DEFAULT_REDIRECT_PATH = "/auth/google/callback"


class AuthError(RuntimeError):
    pass


def google_client_id() -> str:
    return (os.environ.get("MAKTABA_GOOGLE_CLIENT_ID") or "").strip()


def google_client_secret() -> str:
    return (os.environ.get("MAKTABA_GOOGLE_CLIENT_SECRET") or "").strip()


def google_configured() -> bool:
    return bool(google_client_id() and google_client_secret())


def dev_login_enabled() -> bool:
    return (os.environ.get("MAKTABA_DEV_LOGIN") or "").strip().lower() in ("1", "true", "yes")


def public_base_url(base_url: str = "") -> str:
    configured = (os.environ.get("MAKTABA_PUBLIC_BASE_URL") or "").strip().rstrip("/")
    if configured:
        return configured
    return (base_url or os.environ.get("MAKTABA_BASE_URL") or "http://127.0.0.1:8080").rstrip("/")


def redirect_uri(base_url: str = "") -> str:
    configured = (os.environ.get("MAKTABA_GOOGLE_REDIRECT_URI") or "").strip()
    if configured:
        return configured
    return public_base_url(base_url) + DEFAULT_REDIRECT_PATH


def _client_config() -> Dict[str, Any]:
    return {
        "web": {
            "client_id": google_client_id(),
            "client_secret": google_client_secret(),
            "auth_uri": AUTH_URI,
            "token_uri": TOKEN_URI,
        }
    }


def start_login(base_url: str = "", next_path: str = "/") -> Dict[str, str]:
    """Return authorization URL plus state/nonce/PKCE verifier to persist server-side."""
    if not google_configured():
        raise AuthError("Google login is not configured (MAKTABA_GOOGLE_CLIENT_ID / MAKTABA_GOOGLE_CLIENT_SECRET missing)")
    from google_auth_oauthlib.flow import Flow

    state = secrets.token_urlsafe(32)
    nonce = secrets.token_urlsafe(24)
    redirect = redirect_uri(base_url)
    flow = Flow.from_client_config(_client_config(), SCOPES, redirect_uri=redirect, autogenerate_code_verifier=True)
    auth_url, returned_state = flow.authorization_url(
        access_type="offline",
        include_granted_scopes="true",
        prompt="select_account",
        state=state,
        nonce=nonce,
    )
    if not flow.code_verifier:
        raise AuthError("failed to generate PKCE code verifier")
    return {
        "url": auth_url,
        "state": returned_state or state,
        "nonce": nonce,
        "code_verifier": flow.code_verifier,
        "redirect_uri": redirect,
    }


def finish_login(code: str, code_verifier: str, redirect: str, expected_nonce: str) -> Dict[str, Any]:
    """Exchange authorization code and validate the Google ID token locally."""
    if not google_configured():
        raise AuthError("Google login is not configured")
    if not code:
        raise AuthError("missing OAuth code")
    # Google commonly returns the equivalent userinfo.email/userinfo.profile
    # scope names instead of the short "email"/"profile" aliases. oauthlib
    # otherwise raises a base Warning ("scope has changed") during token
    # parsing; relaxing this documented scope-comparison check is the standard
    # Google OAuth2 + oauthlib configuration.
    os.environ.setdefault("OAUTHLIB_RELAX_TOKEN_SCOPE", "1")
    from google.oauth2 import id_token as google_id_token
    from google.auth.transport.requests import Request as GoogleRequest
    from google_auth_oauthlib.flow import Flow

    flow = Flow.from_client_config(
        _client_config(), SCOPES, redirect_uri=redirect, code_verifier=code_verifier,
    )
    try:
        flow.fetch_token(code=code)
    except Exception as exc:
        detail = str(exc).strip().replace("\n", " ")[:160]
        raise AuthError(f"Google token exchange failed: {type(exc).__name__}" + (f": {detail}" if detail else "")) from exc
    credentials = flow.credentials
    raw_id_token = getattr(credentials, "id_token", None)
    if not raw_id_token:
        raise AuthError("Google did not return an ID token")
    try:
        claims = google_id_token.verify_oauth2_token(
            raw_id_token, GoogleRequest(), audience=google_client_id(),
        )
    except Exception as exc:
        raise AuthError(f"Google ID token verification failed: {type(exc).__name__}") from exc
    issuer = str(claims.get("iss") or "")
    if issuer not in ("accounts.google.com", "https://accounts.google.com"):
        raise AuthError("unexpected ID token issuer")
    if expected_nonce and not secrets.compare_digest(str(claims.get("nonce") or ""), expected_nonce):
        raise AuthError("ID token nonce mismatch")
    if not claims.get("sub") or not claims.get("email"):
        raise AuthError("Google account did not provide sub/email")
    if claims.get("email_verified") is False:
        raise AuthError("Google email is not verified")
    return {
        "google_sub": str(claims["sub"]),
        "email": str(claims["email"]),
        "name": str(claims.get("name") or ""),
        "picture": str(claims.get("picture") or ""),
        "locale": str(claims.get("locale") or ""),
    }


def sanitize_next(next_path: Optional[str]) -> str:
    value = (next_path or "/").strip()
    if not value.startswith("/") or value.startswith("//") or "\\" in value or "\r" in value or "\n" in value:
        return "/"
    return value


# Manual authorization URL fallback is intentionally not used; google-auth-oauthlib
# handles PKCE, token exchange and google-auth verifies ID tokens.

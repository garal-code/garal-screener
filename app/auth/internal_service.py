"""Service-to-service authentication of garal-analyst against the screener.

The internal routes (`/api/v1/internal/...`) need the header
`X-Internal-Service-Secret` equal to `INTERNAL_SERVICE_SECRET`, a secret that only
garal-analyst and the screener hold, on top of the user's session token
(`get_current_user_from_bearer_token` in `app/auth/security.py`). There is no
fallback secret: the app refuses to start without one, in every environment.
"""

import hmac
import os

from fastapi import Header, HTTPException, status

INTERNAL_SERVICE_SECRET_HEADER_NAME = "X-Internal-Service-Secret"  # noqa: S105 — header name, not a credential


def load_internal_service_secret(internal_service_secret: str | None) -> str:
    """Return the `INTERNAL_SERVICE_SECRET` value or refuse to start; the message never includes the value."""
    if internal_service_secret is None or not internal_service_secret.strip():
        raise RuntimeError(
            "INTERNAL_SERVICE_SECRET must be set to the secret shared with garal-analyst; "
            'generate one with `python -c "import secrets; print(secrets.token_urlsafe(32))"`'
        )
    if internal_service_secret.strip() != internal_service_secret:
        # Usually a pasted line break: analyst would send the secret without it and every call would get 403.
        raise RuntimeError("INTERNAL_SERVICE_SECRET must not start or end with whitespace (spaces, tabs or line breaks)")
    return internal_service_secret


INTERNAL_SERVICE_SECRET = load_internal_service_secret(os.getenv("INTERNAL_SERVICE_SECRET"))


def require_internal_service_secret(
    internal_service_secret: str | None = Header(default=None, alias=INTERNAL_SERVICE_SECRET_HEADER_NAME),
) -> None:
    """Refuse with 403 unless the request carries the shared service secret (constant-time comparison)."""
    if internal_service_secret is None or not hmac.compare_digest(
        internal_service_secret.encode(), INTERNAL_SERVICE_SECRET.encode()
    ):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Invalid internal service secret")

"""Password hashing, JWT issuance/verification, and auth dependencies.

Import boundary: this module is the only place that reads/writes JWTs and
password hashes. `app/auth/router.py` (Phase 2) and every cartera-scoped
router import `get_current_user` / `get_owned_cartera` from here — that
import direction is why this lives in `app/auth/` instead of
`app/routers/auth.py` (see design.md "Auth module boundary").

Session tokens are signed with EdDSA (Ed25519). The screener holds the private
key (`JWT_PRIVATE_KEY`) and is the only service that can mint tokens; it
verifies its own tokens with the derived public key, and garal-analyst
verifies them with that public key only. There is no fallback key: the app
refuses to start without a valid `JWT_PRIVATE_KEY`, in every environment.
"""

import hashlib
import os
import secrets
from datetime import UTC, datetime, timedelta

import jwt
from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from fastapi import Cookie, Depends, Header, HTTPException, status
from passlib.context import CryptContext
from passlib.exc import UnknownHashError
from sqlalchemy.orm import Session

from app import models
from app.database import get_db

# Fail closed: only an explicit `ENV=local` relaxes dev-only settings; an unset
# `ENV` counts as a deployed environment.
IS_LOCAL_ENV = os.getenv("ENV") == "local"


def load_jwt_private_key(private_key_pem: str | None) -> Ed25519PrivateKey:
    """Parse the `JWT_PRIVATE_KEY` value (Ed25519, PEM, PKCS8) or refuse to start.

    The error messages never include the value itself.
    """
    if not private_key_pem:
        raise RuntimeError(
            "JWT_PRIVATE_KEY must be set to an Ed25519 private key in PEM (PKCS8) format; "
            "generate one with `python scripts/generate_jwt_key_pair.py`"
        )
    invalid_private_key_message = "JWT_PRIVATE_KEY is not a valid Ed25519 private key in PEM (PKCS8) format"
    try:
        private_key = serialization.load_pem_private_key(private_key_pem.encode(), password=None)
    except (ValueError, TypeError, UnicodeEncodeError, UnsupportedAlgorithm):
        raise RuntimeError(invalid_private_key_message) from None
    if not isinstance(private_key, Ed25519PrivateKey):
        raise RuntimeError(invalid_private_key_message)
    return private_key


JWT_PRIVATE_KEY = load_jwt_private_key(os.getenv("JWT_PRIVATE_KEY"))
JWT_PUBLIC_KEY: Ed25519PublicKey = JWT_PRIVATE_KEY.public_key()
JWT_ALGORITHM = "EdDSA"
ACCESS_TOKEN_COOKIE_NAME = "access_token"  # noqa: S105 — cookie name, not a credential
ACCESS_TOKEN_EXPIRE_MINUTES = 60 * 24 * 7  # 7 days

_pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")


def _unauthorized(detail: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=detail)


def hash_password(password: str) -> str:
    """Hash a plaintext password for storage."""
    return str(_pwd_context.hash(password))


DUMMY_PASSWORD_HASH = hash_password("dummy-password-for-timing-safety")


def verify_password(password: str, hashed: str) -> bool:
    """Check a plaintext password against a stored bcrypt hash."""
    try:
        return bool(_pwd_context.verify(password, hashed))
    except (ValueError, UnknownHashError):
        return False


def hash_reset_token(raw_token: str) -> str:
    """Hash a raw reset token for safe storage and lookup."""
    return hashlib.sha256(raw_token.encode()).hexdigest()


def generate_reset_token() -> tuple[str, str]:
    """Create a URL-safe reset token and its deterministic hash."""
    raw_token = secrets.token_urlsafe(32)
    return raw_token, hash_reset_token(raw_token)


def create_access_token(user_id: int, expires_minutes: int = ACCESS_TOKEN_EXPIRE_MINUTES) -> str:
    """Issue a signed JWT carrying the user id (`sub`) and an expiry claim."""
    now = datetime.now(UTC)
    payload = {
        "sub": str(user_id),
        "iat": now,
        "exp": now + timedelta(minutes=expires_minutes),
    }
    return jwt.encode(payload, JWT_PRIVATE_KEY, algorithm=JWT_ALGORITHM)


def decode_access_token(token: str) -> int:
    """Decode and validate a JWT, returning the user id.

    Raises `HTTPException(401)` on any invalid, tampered, or expired token —
    callers never need to distinguish the failure reason. Only `EdDSA` is
    accepted, so HS256 tokens (including those issued before the switch to
    asymmetric signing) and unsigned tokens are rejected.
    """
    try:
        payload = jwt.decode(token, JWT_PUBLIC_KEY, algorithms=[JWT_ALGORITHM])
    except jwt.PyJWTError as exc:
        raise _unauthorized("Invalid or expired session") from exc
    try:
        return int(payload["sub"])
    except (KeyError, TypeError, ValueError) as exc:
        raise _unauthorized("Invalid or expired session") from exc


def _find_user_for_session_token(session_token: str | None, db: Session) -> models.User:
    """Verify a session token and load its user; 401 when missing, invalid or for a deleted user."""
    if session_token is None:
        raise _unauthorized("Not authenticated")
    user_id = decode_access_token(session_token)
    user = db.query(models.User).filter(models.User.id == user_id).first()
    if user is None:
        raise _unauthorized("Not authenticated")
    return user


def get_current_user(
    access_token: str | None = Cookie(default=None),
    db: Session = Depends(get_db),
) -> models.User:
    """Resolve the authenticated user from the `access_token` session cookie."""
    return _find_user_for_session_token(access_token, db)


def _parse_bearer_token(authorization: str | None) -> str | None:
    """Return the token of an `Authorization: Bearer <token>` header, or None when absent or another scheme."""
    if authorization is None:
        return None
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        return None
    return token.strip()


def get_current_user_from_bearer_token(
    authorization: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> models.User:
    """Resolve the user from a session token forwarded as `Authorization: Bearer <token>`.

    Used by the internal routes that garal-analyst calls on behalf of a user. The
    token is verified exactly like the session cookie; the cookie itself is ignored,
    so these routes can never be called with the cookie alone.
    """
    return _find_user_for_session_token(_parse_bearer_token(authorization), db)


def get_owned_cartera(
    cartera_id: int,
    current_user: models.User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> models.Cartera:
    """Resolve a cartera owned by `current_user`.

    Returns 404 — never 403 — when the cartera is missing or owned by
    someone else, so a foreign cartera's existence is never confirmed.
    """
    cartera = db.query(models.Cartera).filter(models.Cartera.id == cartera_id, models.Cartera.user_id == current_user.id).first()
    if cartera is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Cartera no encontrada")
    return cartera

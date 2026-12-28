"""Encryption of the users' API keys (Claude, GPT) at rest, with Fernet.

Fernet is authenticated symmetric encryption (AES-128-CBC plus HMAC-SHA256): a
stored value cannot be read nor altered without the master key. The master key
is the `API_KEYS_ENCRYPTION_KEY` environment variable; there is no fallback key,
so the app refuses to start without a valid one, in every environment (like
`JWT_PRIVATE_KEY` in `app/auth/security.py`). Error messages never include the
value of the master key nor of a user key.
"""

import os

from cryptography.fernet import Fernet, InvalidToken


class UserApiKeyDecryptionError(Exception):
    """A stored key does not decrypt with the current master key (changed key or altered value)."""


def load_api_keys_encryption_key(encryption_key: str | None) -> Fernet:
    """Build the cipher from the `API_KEYS_ENCRYPTION_KEY` value or refuse to start."""
    if not encryption_key:
        raise RuntimeError(
            "API_KEYS_ENCRYPTION_KEY must be set to a Fernet key (32 url-safe base64-encoded bytes); "
            "generate one with `python scripts/generate_api_keys_encryption_key.py`"
        )
    try:
        return Fernet(encryption_key.encode())
    except (ValueError, TypeError, UnicodeEncodeError):
        raise RuntimeError("API_KEYS_ENCRYPTION_KEY is not a valid Fernet key (32 url-safe base64-encoded bytes)") from None


USER_API_KEY_CIPHER = load_api_keys_encryption_key(os.getenv("API_KEYS_ENCRYPTION_KEY"))


def encrypt_user_api_key(plaintext_api_key: str) -> str:
    """Return the Fernet token (text) to store for a user key."""
    return USER_API_KEY_CIPHER.encrypt(plaintext_api_key.encode()).decode()


def decrypt_user_api_key(encrypted_api_key: str) -> str:
    """Return the plaintext of a stored user key."""
    try:
        return USER_API_KEY_CIPHER.decrypt(encrypted_api_key.encode()).decode()
    except InvalidToken:
        raise UserApiKeyDecryptionError("A stored user API key does not decrypt with API_KEYS_ENCRYPTION_KEY") from None

"""Print a new Fernet key for encrypting the users' API keys (`API_KEYS_ENCRYPTION_KEY`).

Usage (from the repository root, with the project's virtualenv):

    python scripts/generate_api_keys_encryption_key.py

The key goes in garal-screener's `API_KEYS_ENCRYPTION_KEY` (secret: whoever has it
and the database can read every stored user key). Generate a different key per
environment (local, develop, production) and never commit it. Changing the key of
an environment makes the keys already stored there unreadable: users have to set
them again. Only depends on `cryptography`, so it runs without any application
environment variable.
"""

from cryptography.fernet import Fernet


def generate_api_keys_encryption_key() -> str:
    """Return a new Fernet key (32 random bytes, url-safe base64)."""
    return Fernet.generate_key().decode()


def main() -> None:
    print("# API_KEYS_ENCRYPTION_KEY for garal-screener (secret, never commit it)")
    print(generate_api_keys_encryption_key())


if __name__ == "__main__":
    main()

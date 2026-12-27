"""Print a new Ed25519 key pair for signing session tokens (JWT, EdDSA).

Usage (from the repository root, with the project's virtualenv):

    python scripts/generate_jwt_key_pair.py

- The private key goes in garal-screener's `JWT_PRIVATE_KEY` (secret: only the
  screener may hold it, because whoever has it can mint session tokens).
- The public key goes to JWT_PUBLIC_KEY of garal-analyst, which verifies tokens with it.

Generate a different pair per environment (local, develop, production) and never
commit either key. Only depends on `cryptography`, so it runs without any
application environment variable.
"""

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey


def generate_jwt_key_pair() -> tuple[str, str]:
    """Return a new `(private_key_pem, public_key_pem)` pair (PKCS8 and SubjectPublicKeyInfo)."""
    private_key = Ed25519PrivateKey.generate()
    private_key_pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode()
    public_key_pem = (
        private_key.public_key()
        .public_bytes(encoding=serialization.Encoding.PEM, format=serialization.PublicFormat.SubjectPublicKeyInfo)
        .decode()
    )
    return private_key_pem, public_key_pem


def render_jwt_key_pair(private_key_pem: str, public_key_pem: str) -> str:
    """Render both keys with a header that says where each one goes."""
    return (
        "# JWT_PRIVATE_KEY for garal-screener (secret, never commit it)\n"
        f"{private_key_pem}\n"
        "# Public key for JWT_PUBLIC_KEY of garal-analyst (verifies session tokens, cannot mint them)\n"
        f"{public_key_pem}"
    )


def main() -> None:
    private_key_pem, public_key_pem = generate_jwt_key_pair()
    print(render_jwt_key_pair(private_key_pem, public_key_pem))


if __name__ == "__main__":
    main()

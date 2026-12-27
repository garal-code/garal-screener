"""
Session tokens are signed with EdDSA (Ed25519): the screener signs with the
private key in `JWT_PRIVATE_KEY`, and anyone holding only the public key
(garal-analyst) can verify a token but never mint one.
"""

import base64
import hashlib
import hmac
import json
import os
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.asymmetric.rsa import generate_private_key

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
OLD_HS256_DEVELOPMENT_SECRET = "dev-insecure-secret-change-me-in-production-please"
LOGIN_EMAIL = "signing-user@example.com"
LOGIN_PASSWORD = "signing-password-123"


def _render_private_key_pem(private_key: Ed25519PrivateKey) -> str:
    return private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode()


def _register_and_login(client) -> int:
    register_response = client.post("/api/v1/auth/register", json={"email": LOGIN_EMAIL, "password": LOGIN_PASSWORD})
    assert register_response.status_code == 201
    login_response = client.post("/api/v1/auth/login", json={"email": LOGIN_EMAIL, "password": LOGIN_PASSWORD})
    assert login_response.status_code == 200
    return int(register_response.json()["id"])


def _session_claims(user_id: int) -> dict:
    now = datetime.now(UTC)
    return {"sub": str(user_id), "iat": now, "exp": now + timedelta(minutes=5)}


def _encode_base64url(raw_bytes: bytes) -> str:
    return base64.urlsafe_b64encode(raw_bytes).rstrip(b"=").decode()


def _request_me_with_session_token(client, token: str):
    client.cookies.clear()
    client.cookies.set("access_token", token)
    return client.get("/api/v1/auth/me")


# ── Signing and verification through the public API ──────────────────────────


class TestSessionTokenSignature:
    def test_login_sets_a_cookie_whose_token_is_eddsa_and_verifies_with_the_public_key(self, client, testing_jwt_public_key):
        user_id = _register_and_login(client)
        token = client.cookies.get("access_token")

        assert jwt.get_unverified_header(token)["alg"] == "EdDSA"
        claims = jwt.decode(token, testing_jwt_public_key, algorithms=["EdDSA"])
        assert claims["sub"] == str(user_id)
        assert set(claims) == {"sub", "iat", "exp"}
        assert client.get("/api/v1/auth/me").status_code == 200

    def test_token_signed_with_hs256_and_the_old_development_secret_is_rejected_with_401(self, client):
        user_id = _register_and_login(client)
        old_token = jwt.encode(_session_claims(user_id), OLD_HS256_DEVELOPMENT_SECRET, algorithm="HS256")

        response = _request_me_with_session_token(client, old_token)

        assert response.status_code == 401
        assert response.json() == {"detail": "Invalid or expired session"}

    def test_token_signed_with_hs256_using_the_public_key_as_secret_is_rejected_with_401(self, client, testing_jwt_public_key):
        """Algorithm confusion: the public key is not a secret, so it must never verify an HMAC token."""
        user_id = _register_and_login(client)
        public_key_pem = testing_jwt_public_key.public_bytes(
            encoding=serialization.Encoding.PEM, format=serialization.PublicFormat.SubjectPublicKeyInfo
        )
        claims = {"sub": str(user_id), "exp": int((datetime.now(UTC) + timedelta(minutes=5)).timestamp())}
        signing_input = (
            _encode_base64url(json.dumps({"alg": "HS256", "typ": "JWT"}).encode())
            + "."
            + _encode_base64url(json.dumps(claims).encode())
        )
        signature = hmac.new(public_key_pem, signing_input.encode(), hashlib.sha256).digest()
        confused_token = signing_input + "." + _encode_base64url(signature)

        response = _request_me_with_session_token(client, confused_token)

        assert response.status_code == 401

    def test_token_signed_by_another_ed25519_key_is_rejected_with_401(self, client):
        user_id = _register_and_login(client)
        foreign_token = jwt.encode(_session_claims(user_id), Ed25519PrivateKey.generate(), algorithm="EdDSA")

        response = _request_me_with_session_token(client, foreign_token)

        assert response.status_code == 401
        assert response.json() == {"detail": "Invalid or expired session"}

    def test_unsigned_token_is_rejected_with_401(self, client):
        user_id = _register_and_login(client)
        unsigned_token = jwt.encode(_session_claims(user_id), None, algorithm="none")

        response = _request_me_with_session_token(client, unsigned_token)

        assert response.status_code == 401


# ── Startup configuration (run in a fresh interpreter: config is read at import) ──

# `load_dotenv` is disabled so a developer's `.env` never changes the outcome.
_DISABLE_DOTENV_PREAMBLE = "import dotenv\ndotenv.load_dotenv = lambda *arguments, **keyword_arguments: False\n"


def _run_python_with_environment(script: str, environment_overrides: dict[str, str | None]) -> subprocess.CompletedProcess:
    environment = dict(os.environ)
    for name, overriding_value in environment_overrides.items():
        if overriding_value is None:
            environment.pop(name, None)
        else:
            environment[name] = overriding_value
    return subprocess.run(  # noqa: S603 — fixed interpreter and script written by the test
        [sys.executable, "-c", _DISABLE_DOTENV_PREAMBLE + script],
        cwd=REPOSITORY_ROOT,
        env=environment,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


MISSING_PRIVATE_KEY_MESSAGE = (
    "RuntimeError: JWT_PRIVATE_KEY must be set to an Ed25519 private key in PEM (PKCS8) format; "
    "generate one with `python scripts/generate_jwt_key_pair.py`"
)
INVALID_PRIVATE_KEY_MESSAGE = "RuntimeError: JWT_PRIVATE_KEY is not a valid Ed25519 private key in PEM (PKCS8) format"


class TestStartupRequiresJwtPrivateKey:
    @pytest.mark.parametrize("environment_name", ["local", "production", None])
    def test_startup_fails_without_jwt_private_key_in_every_environment(self, environment_name):
        result = _run_python_with_environment("import main", {"JWT_PRIVATE_KEY": None, "ENV": environment_name})

        assert result.returncode != 0
        assert MISSING_PRIVATE_KEY_MESSAGE in result.stderr

    def test_startup_fails_with_an_empty_jwt_private_key(self):
        result = _run_python_with_environment("import main", {"JWT_PRIVATE_KEY": "", "ENV": "local"})

        assert result.returncode != 0
        assert MISSING_PRIVATE_KEY_MESSAGE in result.stderr

    def test_startup_fails_with_a_jwt_private_key_that_is_not_pem(self):
        not_a_key = "not-a-pem-private-key"
        result = _run_python_with_environment("import main", {"JWT_PRIVATE_KEY": not_a_key, "ENV": "local"})

        assert result.returncode != 0
        assert INVALID_PRIVATE_KEY_MESSAGE in result.stderr
        assert not_a_key not in result.stderr

    def test_startup_fails_with_an_rsa_private_key(self):
        rsa_private_key_pem = (
            generate_private_key(public_exponent=65537, key_size=2048)
            .private_bytes(
                encoding=serialization.Encoding.PEM,
                format=serialization.PrivateFormat.PKCS8,
                encryption_algorithm=serialization.NoEncryption(),
            )
            .decode()
        )
        result = _run_python_with_environment("import main", {"JWT_PRIVATE_KEY": rsa_private_key_pem, "ENV": "local"})

        assert result.returncode != 0
        assert INVALID_PRIVATE_KEY_MESSAGE in result.stderr

    def test_startup_fails_with_an_ed25519_public_key_instead_of_the_private_key(self):
        public_key_pem = (
            Ed25519PrivateKey.generate()
            .public_key()
            .public_bytes(encoding=serialization.Encoding.PEM, format=serialization.PublicFormat.SubjectPublicKeyInfo)
            .decode()
        )
        result = _run_python_with_environment("import main", {"JWT_PRIVATE_KEY": public_key_pem, "ENV": "local"})

        assert result.returncode != 0
        assert INVALID_PRIVATE_KEY_MESSAGE in result.stderr

    def test_startup_succeeds_with_a_valid_ed25519_private_key(self):
        private_key_pem = _render_private_key_pem(Ed25519PrivateKey.generate())
        result = _run_python_with_environment("import main", {"JWT_PRIVATE_KEY": private_key_pem, "ENV": "production"})

        assert result.returncode == 0, result.stderr


class TestLocalEnvironmentIsExplicit:
    @pytest.mark.parametrize(
        ("environment_name", "expected_is_local"),
        [(None, "False"), ("", "False"), ("production", "False"), ("LOCAL", "False"), ("local", "True")],
    )
    def test_only_env_local_counts_as_local(self, environment_name, expected_is_local):
        private_key_pem = _render_private_key_pem(Ed25519PrivateKey.generate())
        result = _run_python_with_environment(
            "from app.auth.security import IS_LOCAL_ENV\nprint(IS_LOCAL_ENV)",
            {"JWT_PRIVATE_KEY": private_key_pem, "ENV": environment_name},
        )

        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == expected_is_local


# ── Local key pair generation ────────────────────────────────────────────────


class TestGenerateJwtKeyPairScript:
    def test_script_prints_a_matching_ed25519_private_and_public_key(self):
        result = subprocess.run(  # noqa: S603 — fixed interpreter and repository script
            [sys.executable, str(REPOSITORY_ROOT / "scripts" / "generate_jwt_key_pair.py")],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )

        assert result.returncode == 0, result.stderr
        private_key_pem = result.stdout[
            result.stdout.index("-----BEGIN PRIVATE KEY-----") : result.stdout.index("-----END PRIVATE KEY-----")
            + len("-----END PRIVATE KEY-----")
        ]
        public_key_pem = result.stdout[
            result.stdout.index("-----BEGIN PUBLIC KEY-----") : result.stdout.index("-----END PUBLIC KEY-----")
            + len("-----END PUBLIC KEY-----")
        ]
        private_key = serialization.load_pem_private_key(private_key_pem.encode(), password=None)
        public_key = serialization.load_pem_public_key(public_key_pem.encode())
        assert isinstance(private_key, Ed25519PrivateKey)
        assert isinstance(public_key, Ed25519PublicKey)
        token = jwt.encode({"sub": "1"}, private_key, algorithm="EdDSA")
        assert jwt.decode(token, public_key, algorithms=["EdDSA"]) == {"sub": "1"}

    def test_each_run_prints_a_different_key_pair(self):
        script_path = str(REPOSITORY_ROOT / "scripts" / "generate_jwt_key_pair.py")
        script_command = [sys.executable, script_path]
        first_output = subprocess.run(script_command, capture_output=True, text=True, check=True, timeout=60).stdout  # noqa: S603
        second_output = subprocess.run(script_command, capture_output=True, text=True, check=True, timeout=60).stdout  # noqa: S603
        assert first_output != second_output


def test_a_private_key_of_an_algorithm_the_library_cannot_load_is_reported_with_the_documented_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from cryptography.exceptions import UnsupportedAlgorithm

    from app.auth import security

    def refuse_the_key_algorithm(private_key_pem: bytes, password: bytes | None) -> object:
        raise UnsupportedAlgorithm("this key algorithm is not supported")

    monkeypatch.setattr(security.serialization, "load_pem_private_key", refuse_the_key_algorithm)

    with pytest.raises(RuntimeError, match="JWT_PRIVATE_KEY is not a valid Ed25519 private key") as raised:
        security.load_jwt_private_key("-----BEGIN PRIVATE KEY-----\nSECRETMARKER\n-----END PRIVATE KEY-----\n")

    assert "SECRETMARKER" not in str(raised.value)

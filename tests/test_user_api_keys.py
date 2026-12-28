"""
User API keys (Claude and GPT) stored encrypted in the screener (T5, ADR 0005 of garal-analyst).

The frontend sets, lists and deletes the keys of the logged-in user (cookie session) and only ever sees
whether each key is set and its last 4 characters. garal-analyst reads the plaintext keys through an
internal route that needs both the user's session token as a Bearer token and the shared service secret.
"""

import logging
import os
import re
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import get_args
from unittest.mock import patch

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import text

from app.models import API_KEY_PROVIDERS, UserApiKey
from app.routers import user_api_keys as user_api_keys_router_module
from app.schemas import ApiKeyProvider

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
USER_API_KEYS_URL = "/api/v1/users/me/api-keys"
INTERNAL_USER_API_KEYS_URL = "/api/v1/internal/users/me/api-keys"
INTERNAL_SERVICE_SECRET_HEADER_NAME = "X-Internal-Service-Secret"
ANTHROPIC_API_KEY = "sk-ant-api03-first-anthropic-key-ABCD"
REPLACEMENT_ANTHROPIC_API_KEY = "sk-ant-api03-second-anthropic-key-WXYZ"
OPENAI_API_KEY = "sk-proj-openai-key-for-tests-9876"
NOT_CONFIGURED_LISTING = [
    {"provider": "anthropic", "is_configured": False, "last_four_characters": None},
    {"provider": "openai", "is_configured": False, "last_four_characters": None},
]


def _set_api_key(client, provider: str, api_key: str):
    return client.put(f"{USER_API_KEYS_URL}/{provider}", json={"api_key": api_key})


def _request_internal_api_keys(client, session_token: str | None, internal_service_secret: str | None):
    headers = {}
    if session_token is not None:
        headers["Authorization"] = f"Bearer {session_token}"
    if internal_service_secret is not None:
        headers[INTERNAL_SERVICE_SECRET_HEADER_NAME] = internal_service_secret
    return client.get(INTERNAL_USER_API_KEYS_URL, headers=headers)


# ── Frontend routes: set, replace, list, delete ──────────────────────────────


class TestSetAndListUserApiKeys:
    def test_list_without_keys_shows_every_provider_as_not_configured(self, auth_client):
        response = auth_client.get(USER_API_KEYS_URL)

        assert response.status_code == 200
        assert response.json() == NOT_CONFIGURED_LISTING

    def test_set_answers_the_metadata_and_never_the_key(self, auth_client):
        response = _set_api_key(auth_client, "anthropic", ANTHROPIC_API_KEY)

        assert response.status_code == 200
        assert response.json() == {"provider": "anthropic", "is_configured": True, "last_four_characters": "ABCD"}
        assert ANTHROPIC_API_KEY not in response.text

    def test_list_shows_last_four_characters_only(self, auth_client):
        _set_api_key(auth_client, "anthropic", ANTHROPIC_API_KEY)
        _set_api_key(auth_client, "openai", OPENAI_API_KEY)

        response = auth_client.get(USER_API_KEYS_URL)

        assert response.status_code == 200
        assert response.json() == [
            {"provider": "anthropic", "is_configured": True, "last_four_characters": "ABCD"},
            {"provider": "openai", "is_configured": True, "last_four_characters": "9876"},
        ]
        assert ANTHROPIC_API_KEY not in response.text
        assert OPENAI_API_KEY not in response.text

    def test_set_again_replaces_the_key(self, auth_client, testing_internal_service_secret):
        _set_api_key(auth_client, "anthropic", ANTHROPIC_API_KEY)

        response = _set_api_key(auth_client, "anthropic", REPLACEMENT_ANTHROPIC_API_KEY)

        assert response.status_code == 200
        assert response.json() == {"provider": "anthropic", "is_configured": True, "last_four_characters": "WXYZ"}
        assert auth_client.get(USER_API_KEYS_URL).json()[0]["last_four_characters"] == "WXYZ"
        internal_response = _request_internal_api_keys(
            auth_client, auth_client.cookies.get("access_token"), testing_internal_service_secret
        )
        assert internal_response.json()["anthropic_api_key"] == REPLACEMENT_ANTHROPIC_API_KEY

    def test_surrounding_whitespace_is_not_part_of_the_key(self, auth_client, testing_internal_service_secret):
        response = _set_api_key(auth_client, "openai", f"  {OPENAI_API_KEY}\n")

        assert response.json()["last_four_characters"] == "9876"
        internal_response = _request_internal_api_keys(
            auth_client, auth_client.cookies.get("access_token"), testing_internal_service_secret
        )
        assert internal_response.json()["openai_api_key"] == OPENAI_API_KEY

    def test_routes_require_a_session(self, client):
        assert client.get(USER_API_KEYS_URL).status_code == 401
        assert _set_api_key(client, "anthropic", ANTHROPIC_API_KEY).status_code == 401
        assert client.delete(f"{USER_API_KEYS_URL}/anthropic").status_code == 401


class TestDeleteUserApiKey:
    def test_delete_answers_204_then_404(self, auth_client):
        _set_api_key(auth_client, "openai", OPENAI_API_KEY)

        first_response = auth_client.delete(f"{USER_API_KEYS_URL}/openai")
        second_response = auth_client.delete(f"{USER_API_KEYS_URL}/openai")

        assert first_response.status_code == 204
        assert first_response.content == b""
        assert second_response.status_code == 404
        assert second_response.json() == {"detail": "Clave de API no encontrada"}
        assert auth_client.get(USER_API_KEYS_URL).json() == NOT_CONFIGURED_LISTING

    def test_delete_keeps_the_other_provider(self, auth_client):
        _set_api_key(auth_client, "anthropic", ANTHROPIC_API_KEY)
        _set_api_key(auth_client, "openai", OPENAI_API_KEY)

        auth_client.delete(f"{USER_API_KEYS_URL}/anthropic")

        assert auth_client.get(USER_API_KEYS_URL).json() == [
            {"provider": "anthropic", "is_configured": False, "last_four_characters": None},
            {"provider": "openai", "is_configured": True, "last_four_characters": "9876"},
        ]


class TestUserApiKeysOwnership:
    def test_another_user_cannot_see_the_keys(self, auth_client, second_auth_client):
        _set_api_key(auth_client, "anthropic", ANTHROPIC_API_KEY)

        response = second_auth_client.get(USER_API_KEYS_URL)

        assert response.json() == NOT_CONFIGURED_LISTING

    def test_another_user_cannot_delete_the_keys(self, auth_client, second_auth_client):
        _set_api_key(auth_client, "anthropic", ANTHROPIC_API_KEY)

        response = second_auth_client.delete(f"{USER_API_KEYS_URL}/anthropic")

        assert response.status_code == 404
        assert response.json() == {"detail": "Clave de API no encontrada"}
        assert auth_client.get(USER_API_KEYS_URL).json()[0]["is_configured"] is True

    def test_setting_a_key_never_replaces_another_users_key(self, auth_client, second_auth_client):
        _set_api_key(auth_client, "anthropic", ANTHROPIC_API_KEY)

        _set_api_key(second_auth_client, "anthropic", REPLACEMENT_ANTHROPIC_API_KEY)

        assert auth_client.get(USER_API_KEYS_URL).json()[0]["last_four_characters"] == "ABCD"
        assert second_auth_client.get(USER_API_KEYS_URL).json()[0]["last_four_characters"] == "WXYZ"


# ── Validation never echoes the submitted key ────────────────────────────────


class TestUserApiKeyValidation:
    @pytest.mark.parametrize("method", ["put", "delete"])
    def test_invalid_provider_is_rejected_with_422(self, auth_client, method):
        if method == "put":
            response = _set_api_key(auth_client, "gemini", ANTHROPIC_API_KEY)
        else:
            response = auth_client.delete(f"{USER_API_KEYS_URL}/gemini")

        assert response.status_code == 422
        assert response.json()["detail"][0]["loc"] == ["path", "provider"]
        assert ANTHROPIC_API_KEY not in response.text
        assert auth_client.get(USER_API_KEYS_URL).json() == NOT_CONFIGURED_LISTING

    @pytest.mark.parametrize(
        "request_body",
        [
            {"api_key": "sk-shor"},
            {"api_key": "x" * 1001 + ANTHROPIC_API_KEY},
            {"api_key_misspelled": ANTHROPIC_API_KEY},
            {"api_key": [ANTHROPIC_API_KEY]},
        ],
        ids=["too-short", "too-long", "wrong-field-name", "not-a-string"],
    )
    def test_validation_error_never_echoes_the_submitted_key(self, auth_client, request_body):
        response = auth_client.put(f"{USER_API_KEYS_URL}/anthropic", json=request_body)

        assert response.status_code == 422
        assert ANTHROPIC_API_KEY not in response.text
        assert "sk-shor" not in response.text
        for validation_error in response.json()["detail"]:
            assert "input" not in validation_error
            assert "ctx" not in validation_error
            assert validation_error["loc"][0] == "body"
        assert auth_client.get(USER_API_KEYS_URL).json() == NOT_CONFIGURED_LISTING

    def test_malformed_json_never_echoes_the_body(self, auth_client):
        response = auth_client.put(
            f"{USER_API_KEYS_URL}/anthropic",
            content='{"api_key": "' + ANTHROPIC_API_KEY,
            headers={"Content-Type": "application/json"},
        )

        assert response.status_code == 422
        assert ANTHROPIC_API_KEY not in response.text

    def test_validation_errors_of_other_routes_keep_their_shape(self, auth_client):
        response = auth_client.post("/api/v1/carteras/", json={})

        assert response.status_code == 422
        assert response.json()["detail"][0]["input"] == {}


# ── Storage and logs ─────────────────────────────────────────────────────────


class TestUserApiKeyStorage:
    def test_stored_column_is_the_fernet_ciphertext_and_not_the_plaintext(
        self, auth_client, db_session, testing_api_keys_encryption_key
    ):
        _set_api_key(auth_client, "anthropic", ANTHROPIC_API_KEY)

        stored_row = db_session.execute(
            text("SELECT encrypted_api_key, last_four_characters FROM user_api_keys WHERE provider = 'anthropic'")
        ).one()

        assert ANTHROPIC_API_KEY not in stored_row.encrypted_api_key
        assert Fernet(testing_api_keys_encryption_key.encode()).decrypt(stored_row.encrypted_api_key.encode()).decode() == (
            ANTHROPIC_API_KEY
        )
        assert stored_row.last_four_characters == "ABCD"

    def test_keys_never_appear_in_logs(self, auth_client, testing_internal_service_secret, caplog):
        caplog.set_level(logging.DEBUG)

        _set_api_key(auth_client, "anthropic", ANTHROPIC_API_KEY)
        auth_client.get(USER_API_KEYS_URL)
        _request_internal_api_keys(auth_client, auth_client.cookies.get("access_token"), testing_internal_service_secret)
        auth_client.put(f"{USER_API_KEYS_URL}/anthropic", json={"api_key_misspelled": ANTHROPIC_API_KEY})

        assert ANTHROPIC_API_KEY not in caplog.text

    def test_a_key_that_no_longer_decrypts_answers_500_without_the_value(
        self, auth_client, db_session, testing_internal_service_secret
    ):
        _set_api_key(auth_client, "anthropic", ANTHROPIC_API_KEY)
        foreign_ciphertext = Fernet(Fernet.generate_key()).encrypt(b"encrypted-with-another-master-key").decode()
        db_session.execute(text("UPDATE user_api_keys SET encrypted_api_key = :ciphertext"), {"ciphertext": foreign_ciphertext})
        db_session.commit()

        response = _request_internal_api_keys(
            auth_client, auth_client.cookies.get("access_token"), testing_internal_service_secret
        )

        assert response.status_code == 500
        assert response.json() == {"detail": "No se pudo descifrar la clave de API guardada"}
        assert foreign_ciphertext not in response.text

    def test_a_key_that_no_longer_decrypts_logs_a_warning_with_user_and_provider_only(
        self, auth_client, db_session, testing_internal_service_secret, caplog
    ):
        _set_api_key(auth_client, "openai", OPENAI_API_KEY)
        user_id = auth_client.get("/api/v1/auth/me").json()["id"]
        foreign_ciphertext = Fernet(Fernet.generate_key()).encrypt(OPENAI_API_KEY.encode()).decode()
        db_session.execute(text("UPDATE user_api_keys SET encrypted_api_key = :ciphertext"), {"ciphertext": foreign_ciphertext})
        db_session.commit()
        caplog.set_level(logging.WARNING, logger="app.routers.user_api_keys")

        response = _request_internal_api_keys(
            auth_client, auth_client.cookies.get("access_token"), testing_internal_service_secret
        )

        assert response.status_code == 500
        decryption_warnings = [record for record in caplog.records if record.name == "app.routers.user_api_keys"]
        assert len(decryption_warnings) == 1
        assert decryption_warnings[0].levelno == logging.WARNING
        assert decryption_warnings[0].getMessage() == (
            f"Stored API key of user_id={user_id} provider=openai does not decrypt with API_KEYS_ENCRYPTION_KEY"
        )
        assert foreign_ciphertext not in caplog.text
        assert OPENAI_API_KEY not in caplog.text


# ── Concurrent inserts of the same (user, provider) ──────────────────────────


def _find_nothing_on_first_calls(number_of_calls_finding_nothing: int):
    """Stand-in for the stored-key lookup that misses an existing row, like a request racing another one."""
    real_find = user_api_keys_router_module._find_user_api_keys_by_provider
    calls_so_far = []

    def find_user_api_keys_by_provider(db, user_id):
        calls_so_far.append(user_id)
        if len(calls_so_far) <= number_of_calls_finding_nothing:
            return {}
        return real_find(db, user_id)

    return find_user_api_keys_by_provider


class TestConcurrentSetUserApiKey:
    def test_an_insert_that_loses_the_race_ends_as_a_replacement(self, auth_client, db_session):
        _set_api_key(auth_client, "anthropic", ANTHROPIC_API_KEY)

        with patch.object(
            user_api_keys_router_module, "_find_user_api_keys_by_provider", side_effect=_find_nothing_on_first_calls(1)
        ):
            response = _set_api_key(auth_client, "anthropic", REPLACEMENT_ANTHROPIC_API_KEY)

        assert response.status_code == 200
        assert response.json() == {"provider": "anthropic", "is_configured": True, "last_four_characters": "WXYZ"}
        assert db_session.query(UserApiKey).filter(UserApiKey.provider == "anthropic").count() == 1
        assert auth_client.get(USER_API_KEYS_URL).json()[0]["last_four_characters"] == "WXYZ"

    def test_two_lost_races_answer_409_and_keep_the_stored_key(self, auth_client, db_session):
        _set_api_key(auth_client, "anthropic", ANTHROPIC_API_KEY)

        with patch.object(
            user_api_keys_router_module, "_find_user_api_keys_by_provider", side_effect=_find_nothing_on_first_calls(2)
        ):
            response = _set_api_key(auth_client, "anthropic", REPLACEMENT_ANTHROPIC_API_KEY)

        assert response.status_code == 409
        assert response.json() == {"detail": "No se pudo guardar la clave de API, inténtalo de nuevo"}
        assert REPLACEMENT_ANTHROPIC_API_KEY not in response.text
        assert db_session.query(UserApiKey).filter(UserApiKey.provider == "anthropic").count() == 1
        assert auth_client.get(USER_API_KEYS_URL).json()[0]["last_four_characters"] == "ABCD"


# ── One list of providers everywhere ─────────────────────────────────────────

USER_API_KEYS_MIGRATION_PATH = REPOSITORY_ROOT / "alembic" / "versions" / "e6a851c6d406_add_user_api_keys.py"
PROVIDER_CHECK_PATTERN = re.compile(r"provider IN \(([^)]*)\)")


class TestApiKeyProvidersAgree:
    def test_schema_providers_match_model_providers(self):
        assert set(get_args(ApiKeyProvider)) == set(API_KEY_PROVIDERS)

    def test_migration_check_lists_the_model_providers(self):
        provider_check_match = PROVIDER_CHECK_PATTERN.search(USER_API_KEYS_MIGRATION_PATH.read_text())

        assert provider_check_match is not None
        migration_providers = {quoted_provider.strip().strip("'") for quoted_provider in provider_check_match.group(1).split(",")}
        assert migration_providers == set(API_KEY_PROVIDERS)


# ── Internal route for garal-analyst ─────────────────────────────────────────


class TestInternalUserApiKeys:
    def test_both_credentials_return_the_plaintext_keys_without_caching(self, auth_client, testing_internal_service_secret):
        _set_api_key(auth_client, "anthropic", ANTHROPIC_API_KEY)
        _set_api_key(auth_client, "openai", OPENAI_API_KEY)
        session_token = auth_client.cookies.get("access_token")
        auth_client.cookies.clear()

        response = _request_internal_api_keys(auth_client, session_token, testing_internal_service_secret)

        assert response.status_code == 200
        assert response.json() == {"anthropic_api_key": ANTHROPIC_API_KEY, "openai_api_key": OPENAI_API_KEY}
        assert response.headers["cache-control"] == "no-store"

    def test_unset_keys_are_null(self, auth_client, testing_internal_service_secret):
        _set_api_key(auth_client, "anthropic", ANTHROPIC_API_KEY)

        response = _request_internal_api_keys(
            auth_client, auth_client.cookies.get("access_token"), testing_internal_service_secret
        )

        assert response.json() == {"anthropic_api_key": ANTHROPIC_API_KEY, "openai_api_key": None}

    def test_without_the_service_secret_answers_403(self, auth_client):
        _set_api_key(auth_client, "anthropic", ANTHROPIC_API_KEY)

        response = _request_internal_api_keys(auth_client, auth_client.cookies.get("access_token"), None)

        assert response.status_code == 403
        assert response.json() == {"detail": "Invalid internal service secret"}
        assert ANTHROPIC_API_KEY not in response.text

    @pytest.mark.parametrize("wrong_secret_kind", ["one-extra-character", "one-missing-character", "empty"])
    def test_with_a_wrong_service_secret_answers_403(self, auth_client, testing_internal_service_secret, wrong_secret_kind):
        wrong_secret_by_kind = {
            "one-extra-character": testing_internal_service_secret + "x",
            "one-missing-character": testing_internal_service_secret[:-1],
            "empty": "",
        }
        _set_api_key(auth_client, "anthropic", ANTHROPIC_API_KEY)

        response = _request_internal_api_keys(
            auth_client, auth_client.cookies.get("access_token"), wrong_secret_by_kind[wrong_secret_kind]
        )

        assert response.status_code == 403
        assert ANTHROPIC_API_KEY not in response.text

    def test_without_secret_and_without_bearer_answers_403(self, client):
        response = _request_internal_api_keys(client, None, None)

        assert response.status_code == 403

    def test_without_bearer_token_answers_401(self, client, testing_internal_service_secret):
        response = _request_internal_api_keys(client, None, testing_internal_service_secret)

        assert response.status_code == 401
        assert response.json() == {"detail": "Not authenticated"}

    def test_cookie_alone_without_bearer_is_refused(self, auth_client, testing_internal_service_secret):
        _set_api_key(auth_client, "anthropic", ANTHROPIC_API_KEY)
        assert auth_client.cookies.get("access_token") is not None

        response = _request_internal_api_keys(auth_client, None, testing_internal_service_secret)

        assert response.status_code == 401
        assert ANTHROPIC_API_KEY not in response.text

    @pytest.mark.parametrize("authorization", ["Basic dXNlcjpwYXNz", "Bearer", "Bearer not-a-jwt"])
    def test_malformed_or_invalid_bearer_answers_401(self, client, testing_internal_service_secret, authorization):
        response = client.get(
            INTERNAL_USER_API_KEYS_URL,
            headers={"Authorization": authorization, INTERNAL_SERVICE_SECRET_HEADER_NAME: testing_internal_service_secret},
        )

        assert response.status_code == 401

    def test_another_users_token_returns_that_users_keys_only(
        self, auth_client, second_auth_client, testing_internal_service_secret
    ):
        _set_api_key(auth_client, "anthropic", ANTHROPIC_API_KEY)
        _set_api_key(second_auth_client, "openai", OPENAI_API_KEY)

        first_user_response = _request_internal_api_keys(
            auth_client, auth_client.cookies.get("access_token"), testing_internal_service_secret
        )
        # The first user's cookie is still in this client's jar: only the Bearer token decides the user.
        second_user_response = _request_internal_api_keys(
            auth_client, second_auth_client.cookies.get("access_token"), testing_internal_service_secret
        )

        assert first_user_response.json() == {"anthropic_api_key": ANTHROPIC_API_KEY, "openai_api_key": None}
        assert second_user_response.json() == {"anthropic_api_key": None, "openai_api_key": OPENAI_API_KEY}


# ── Migration on SQLite ──────────────────────────────────────────────────────

PREVIOUS_HEAD_REVISION = "b7e4c2a91d05"


def _run_alembic(arguments: list[str], database_path: Path) -> subprocess.CompletedProcess:
    environment = dict(os.environ)
    environment["DATABASE_URL"] = f"sqlite:///{database_path}"
    return subprocess.run(  # noqa: S603 — fixed interpreter and alembic arguments written by the test
        [sys.executable, "-m", "alembic", *arguments],
        cwd=REPOSITORY_ROOT,
        env=environment,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def _table_names(database_path: Path) -> set[str]:
    with sqlite3.connect(database_path) as connection:
        return {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}


class TestUserApiKeysMigration:
    def test_upgrade_creates_the_table_with_its_constraints_and_downgrade_removes_it(self, tmp_path):
        database_path = tmp_path / "migration.db"

        upgrade_result = _run_alembic(["upgrade", "head"], database_path)
        assert upgrade_result.returncode == 0, upgrade_result.stderr
        assert "user_api_keys" in _table_names(database_path)

        with sqlite3.connect(database_path) as connection:
            connection.execute("PRAGMA foreign_keys = ON")
            # The auth migration already seeds a user, so this one gets a free id.
            user_id = connection.execute(
                "INSERT INTO users (email, hashed_password, is_active, created_at) "
                "VALUES ('migration@example.com', 'hash', 1, '2026-12-28 00:00:00')"
            ).lastrowid
            insert_key_statement = (
                "INSERT INTO user_api_keys (user_id, provider, encrypted_api_key, last_four_characters, created_at, updated_at) "
                "VALUES (?, ?, 'ciphertext', 'ABCD', '2026-12-28 00:00:00', '2026-12-28 00:00:00')"
            )
            connection.execute(insert_key_statement, (user_id, "anthropic"))
            with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
                connection.execute(insert_key_statement, (user_id, "anthropic"))
            with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
                connection.execute(insert_key_statement, (user_id, "gemini"))
            connection.execute("DELETE FROM users WHERE id = ?", (user_id,))
            assert connection.execute("SELECT COUNT(*) FROM user_api_keys").fetchone()[0] == 0

        downgrade_result = _run_alembic(["downgrade", PREVIOUS_HEAD_REVISION], database_path)
        assert downgrade_result.returncode == 0, downgrade_result.stderr
        assert "user_api_keys" not in _table_names(database_path)
        assert {"users", "carteras", "plantillas_importacion"} <= _table_names(database_path)

        upgrade_again_result = _run_alembic(["upgrade", "head"], database_path)
        assert upgrade_again_result.returncode == 0, upgrade_again_result.stderr
        assert "user_api_keys" in _table_names(database_path)


# ── Startup configuration (fresh interpreter: config is read at import) ──────

# `load_dotenv` is disabled so a developer's `.env` never changes the outcome.
_DISABLE_DOTENV_PREAMBLE = "import dotenv\ndotenv.load_dotenv = lambda *arguments, **keyword_arguments: False\n"
MISSING_ENCRYPTION_KEY_MESSAGE = (
    "RuntimeError: API_KEYS_ENCRYPTION_KEY must be set to a Fernet key (32 url-safe base64-encoded bytes); "
    "generate one with `python scripts/generate_api_keys_encryption_key.py`"
)
INVALID_ENCRYPTION_KEY_MESSAGE = (
    "RuntimeError: API_KEYS_ENCRYPTION_KEY is not a valid Fernet key (32 url-safe base64-encoded bytes)"
)
MISSING_INTERNAL_SERVICE_SECRET_MESSAGE = (
    "RuntimeError: INTERNAL_SERVICE_SECRET must be set to the secret shared with garal-analyst; "
    'generate one with `python -c "import secrets; print(secrets.token_urlsafe(32))"`'
)


def _import_main_with_environment(environment_overrides: dict[str, str | None]) -> subprocess.CompletedProcess:
    environment = dict(os.environ)
    for name, overriding_value in environment_overrides.items():
        if overriding_value is None:
            environment.pop(name, None)
        else:
            environment[name] = overriding_value
    return subprocess.run(  # noqa: S603 — fixed interpreter and script written by the test
        [sys.executable, "-c", _DISABLE_DOTENV_PREAMBLE + "import main"],
        cwd=REPOSITORY_ROOT,
        env=environment,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


class TestStartupRequiresApiKeysEncryptionKey:
    @pytest.mark.parametrize("environment_name", ["local", "production", None])
    @pytest.mark.parametrize("missing_value", [None, ""], ids=["unset", "empty"])
    def test_startup_fails_without_the_encryption_key_in_every_environment(self, environment_name, missing_value):
        result = _import_main_with_environment({"API_KEYS_ENCRYPTION_KEY": missing_value, "ENV": environment_name})

        assert result.returncode != 0
        assert MISSING_ENCRYPTION_KEY_MESSAGE in result.stderr

    @pytest.mark.parametrize(
        "invalid_key",
        ["not-a-fernet-key-value", "c2hvcnQta2V5", Fernet.generate_key().decode()[:-2] + "!!"],
        ids=["not-base64", "too-short", "bad-characters"],
    )
    def test_startup_fails_with_an_invalid_encryption_key_without_echoing_it(self, invalid_key):
        result = _import_main_with_environment({"API_KEYS_ENCRYPTION_KEY": invalid_key, "ENV": "production"})

        assert result.returncode != 0
        assert INVALID_ENCRYPTION_KEY_MESSAGE in result.stderr
        assert invalid_key not in result.stderr

    def test_startup_succeeds_with_a_valid_encryption_key(self):
        result = _import_main_with_environment({"API_KEYS_ENCRYPTION_KEY": Fernet.generate_key().decode(), "ENV": "production"})

        assert result.returncode == 0, result.stderr


SURROUNDING_WHITESPACE_INTERNAL_SERVICE_SECRET_MESSAGE = (
    "RuntimeError: INTERNAL_SERVICE_SECRET must not start or end with whitespace (spaces, tabs or line breaks)"
)


class TestStartupRequiresInternalServiceSecret:
    @pytest.mark.parametrize(
        "secret_with_whitespace",
        [" leading-space-secret-value", "trailing-newline-secret-value\n", "\ttab-secret-value\t"],
        ids=["leading-space", "trailing-newline", "tabs"],
    )
    def test_startup_fails_with_surrounding_whitespace_without_echoing_it(self, secret_with_whitespace):
        result = _import_main_with_environment({"INTERNAL_SERVICE_SECRET": secret_with_whitespace, "ENV": "production"})

        assert result.returncode != 0
        assert SURROUNDING_WHITESPACE_INTERNAL_SERVICE_SECRET_MESSAGE in result.stderr
        assert secret_with_whitespace.strip() not in result.stderr

    @pytest.mark.parametrize("environment_name", ["local", "production", None])
    @pytest.mark.parametrize("missing_value", [None, "", "   "], ids=["unset", "empty", "blank"])
    def test_startup_fails_without_the_internal_service_secret_in_every_environment(self, environment_name, missing_value):
        result = _import_main_with_environment({"INTERNAL_SERVICE_SECRET": missing_value, "ENV": environment_name})

        assert result.returncode != 0
        assert MISSING_INTERNAL_SERVICE_SECRET_MESSAGE in result.stderr


# ── Local master key generation ──────────────────────────────────────────────


class TestGenerateApiKeysEncryptionKeyScript:
    def test_script_prints_a_valid_fernet_key(self):
        result = subprocess.run(  # noqa: S603 — fixed interpreter and repository script
            [sys.executable, str(REPOSITORY_ROOT / "scripts" / "generate_api_keys_encryption_key.py")],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )

        assert result.returncode == 0, result.stderr
        printed_key = result.stdout.strip().splitlines()[-1]
        fernet = Fernet(printed_key.encode())
        assert fernet.decrypt(fernet.encrypt(b"round trip")) == b"round trip"

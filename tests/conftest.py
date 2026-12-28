"""
Fixtures compartidos para los tests de integración.
Usa SQLite en memoria para aislar completamente cada test.
"""

import os
import secrets
from unittest.mock import patch

import pytest
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

# The app reads its environment at import time, so it is set before importing
# `main`. The signing key is generated at runtime: no key is ever committed.
# Both values are forced so a developer's shell or `.env` never leaks into tests.
TESTING_JWT_PRIVATE_KEY = Ed25519PrivateKey.generate()
os.environ["JWT_PRIVATE_KEY"] = TESTING_JWT_PRIVATE_KEY.private_bytes(
    encoding=serialization.Encoding.PEM,
    format=serialization.PrivateFormat.PKCS8,
    encryption_algorithm=serialization.NoEncryption(),
).decode()
os.environ["ENV"] = "local"
# Same for the user API keys: a Fernet master key and the analyst service secret,
# both generated at runtime.
TESTING_API_KEYS_ENCRYPTION_KEY = Fernet.generate_key().decode()
os.environ["API_KEYS_ENCRYPTION_KEY"] = TESTING_API_KEYS_ENCRYPTION_KEY
TESTING_INTERNAL_SERVICE_SECRET = secrets.token_urlsafe(32)
os.environ["INTERNAL_SERVICE_SECRET"] = TESTING_INTERNAL_SERVICE_SECRET

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

from app.database import get_db  # noqa: E402
from app.models import Base  # noqa: E402
from main import app  # noqa: E402


@pytest.fixture
def testing_jwt_public_key() -> Ed25519PublicKey:
    """Public half of the key the app signs session tokens with during the tests."""
    return TESTING_JWT_PRIVATE_KEY.public_key()


@pytest.fixture
def testing_api_keys_encryption_key() -> str:
    """Fernet master key the app encrypts user API keys with during the tests."""
    return TESTING_API_KEYS_ENCRYPTION_KEY


@pytest.fixture
def testing_internal_service_secret() -> str:
    """Secret shared with garal-analyst (`X-Internal-Service-Secret`) during the tests."""
    return TESTING_INTERNAL_SERVICE_SECRET


# SQLite en memoria con URI compartida para que todas las conexiones
# del mismo test vean las mismas tablas (sin esto cada conexión es una DB distinta)
SQLALCHEMY_TEST_URL = "sqlite:///file::memory:?cache=shared&uri=true"

engine_test = create_engine(
    SQLALCHEMY_TEST_URL,
    connect_args={"check_same_thread": False, "uri": True},
)
TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine_test)


@pytest.fixture(autouse=True)
def setup_db():
    """Crea y destruye las tablas antes/después de cada test."""
    Base.metadata.create_all(bind=engine_test)
    yield
    Base.metadata.drop_all(bind=engine_test)


@pytest.fixture
def db_session():
    """Sesión de DB para fixtures que necesitan insertar datos directamente."""
    session = TestingSessionLocal()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture
def client(setup_db):
    """TestClient con la DB en memoria inyectada vía override.
    init_db se parchea para que el lifespan no recree tablas en el engine de producción.
    """

    def override_get_db():
        db = TestingSessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    with patch("main.init_db"):  # evita que el lifespan toque el engine de producción
        with TestClient(app) as c:
            yield c
    app.dependency_overrides.clear()


AUTH_CLIENT_EMAIL = "fixture-user@example.com"
AUTH_CLIENT_PASSWORD = "fixture-password-123"


@pytest.fixture
def auth_client(client):
    """`client` con una sesión ya iniciada (cookie `access_token` seteada).

    Registra y loguea un usuario de prueba (`AUTH_CLIENT_EMAIL`).
    """
    client.post(
        "/api/v1/auth/register",
        json={"email": AUTH_CLIENT_EMAIL, "password": AUTH_CLIENT_PASSWORD},
    )
    client.post(
        "/api/v1/auth/login",
        json={"email": AUTH_CLIENT_EMAIL, "password": AUTH_CLIENT_PASSWORD},
    )
    return client


SECOND_AUTH_CLIENT_EMAIL = "fixture-user-2@example.com"
SECOND_AUTH_CLIENT_PASSWORD = "fixture-password-456"


@pytest.fixture
def second_auth_client(client):
    """A second authenticated `TestClient`, different user, same app/DB.

    Used for owner-vs-foreign authorization scenarios (Phase 4, PR3): each
    `TestClient` instance keeps its own cookie jar, so this session never
    shares its `access_token` with `auth_client`, even though both point at
    the same in-memory DB and dependency overrides via the shared `app`
    object (set up by the `client` fixture this one depends on).

    `main.init_db` is patched here as well so this fixture never relies on
    outer fixture ordering to avoid touching the real database URL.
    """
    with patch("main.init_db"):
        with TestClient(app) as other:
            other.post(
                "/api/v1/auth/register",
                json={
                    "email": SECOND_AUTH_CLIENT_EMAIL,
                    "password": SECOND_AUTH_CLIENT_PASSWORD,
                },
            )
            other.post(
                "/api/v1/auth/login",
                json={
                    "email": SECOND_AUTH_CLIENT_EMAIL,
                    "password": SECOND_AUTH_CLIENT_PASSWORD,
                },
            )
            yield other

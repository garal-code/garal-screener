"""API keys (Claude, GPT) of each user, stored encrypted (ADR 0005 of garal-analyst).

- `router` (frontend, cookie session): set, list and delete the logged-in user's
  own keys. It answers only whether each key is set and its last 4 characters.
- `internal_router` (garal-analyst only): the plaintext keys of the user whose
  session token is forwarded as a Bearer token, behind the shared service secret.

A key never goes in a URL, a log line or a validation error (see
`main.hide_submitted_values_in_validation_errors`).
"""

import logging
from typing import get_args

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import models, schemas
from app.auth.internal_service import require_internal_service_secret
from app.auth.security import get_current_user, get_current_user_from_bearer_token
from app.database import get_db
from app.services.user_api_key_encryption import UserApiKeyDecryptionError, decrypt_user_api_key, encrypt_user_api_key

USER_API_KEYS_PATH = "/users/me/api-keys"
INTERNAL_USER_API_KEYS_PATH = "/internal/users/me/api-keys"

logger = logging.getLogger(__name__)

router = APIRouter(prefix=USER_API_KEYS_PATH, tags=["Claves de API"])
# The service secret is a router dependency so it is checked before the user token.
internal_router = APIRouter(
    prefix=INTERNAL_USER_API_KEYS_PATH,
    tags=["Interno"],
    dependencies=[Depends(require_internal_service_secret)],
)

API_KEY_NOT_FOUND = "Clave de API no encontrada"
API_KEY_NOT_DECRYPTABLE = "No se pudo descifrar la clave de API guardada"


def _find_user_api_keys_by_provider(db: Session, user_id: int) -> dict[str, models.UserApiKey]:
    user_api_keys = db.query(models.UserApiKey).filter(models.UserApiKey.user_id == user_id).all()
    return {user_api_key.provider: user_api_key for user_api_key in user_api_keys}


def _render_user_api_key_metadata(provider: str, user_api_key: models.UserApiKey | None) -> schemas.UserApiKeyOut:
    return schemas.UserApiKeyOut(
        provider=provider,  # type: ignore[arg-type]  # provider comes from schemas.ApiKeyProvider
        is_configured=user_api_key is not None,
        last_four_characters=user_api_key.last_four_characters if user_api_key is not None else None,
    )


@router.get("", response_model=list[schemas.UserApiKeyOut])
def list_user_api_keys(current_user: models.User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Every provider with whether its key is set and the last 4 characters (never the key)."""
    user_api_key_by_provider = _find_user_api_keys_by_provider(db, current_user.id)
    return [
        _render_user_api_key_metadata(provider, user_api_key_by_provider.get(provider))
        for provider in get_args(schemas.ApiKeyProvider)
    ]


def _save_user_api_key(db: Session, user_id: int, provider: str, plaintext_api_key: str) -> models.UserApiKey:
    """Insert or replace the key of (user, provider); a concurrent insert ends as a replacement."""
    encrypted_api_key = encrypt_user_api_key(plaintext_api_key)
    last_four_characters = plaintext_api_key[-4:]
    for _attempt in range(2):
        user_api_key = _find_user_api_keys_by_provider(db, user_id).get(provider)
        if user_api_key is None:
            user_api_key = models.UserApiKey(user_id=user_id, provider=provider)
            db.add(user_api_key)
        user_api_key.encrypted_api_key = encrypted_api_key
        user_api_key.last_four_characters = last_four_characters
        try:
            db.commit()
        except IntegrityError:
            # Another request inserted the same (user, provider) first: retry as an update.
            db.rollback()
            continue
        db.refresh(user_api_key)
        return user_api_key
    raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="No se pudo guardar la clave de API, inténtalo de nuevo")


@router.put("/{provider}", response_model=schemas.UserApiKeyOut)
def set_user_api_key(
    provider: schemas.ApiKeyProvider,
    data: schemas.UserApiKeyIn,
    current_user: models.User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Set or replace the user's key for `provider`; answers the metadata only."""
    user_api_key = _save_user_api_key(db, current_user.id, provider, data.api_key)
    return _render_user_api_key_metadata(provider, user_api_key)


@router.delete("/{provider}", status_code=status.HTTP_204_NO_CONTENT)
def delete_user_api_key(
    provider: schemas.ApiKeyProvider,
    current_user: models.User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Remove the user's key for `provider`; 404 when the user has none."""
    user_api_key = _find_user_api_keys_by_provider(db, current_user.id).get(provider)
    if user_api_key is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=API_KEY_NOT_FOUND)
    db.delete(user_api_key)
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


def _decrypt_stored_user_api_key(user_api_key: models.UserApiKey | None) -> str | None:
    if user_api_key is None:
        return None
    try:
        return decrypt_user_api_key(user_api_key.encrypted_api_key)
    except UserApiKeyDecryptionError:
        # Names the row only: never the key nor its ciphertext.
        logger.warning(
            "Stored API key of user_id=%s provider=%s does not decrypt with API_KEYS_ENCRYPTION_KEY",
            user_api_key.user_id,
            user_api_key.provider,
        )
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=API_KEY_NOT_DECRYPTABLE) from None


@internal_router.get("", response_model=schemas.InternalUserApiKeysOut)
def read_internal_user_api_keys(
    response: Response,
    current_user: models.User = Depends(get_current_user_from_bearer_token),
    db: Session = Depends(get_db),
):
    """Plaintext keys of the user whose session token is forwarded; `null` for a key not set."""
    response.headers["Cache-Control"] = "no-store"
    user_api_key_by_provider = _find_user_api_keys_by_provider(db, current_user.id)
    return schemas.InternalUserApiKeysOut(
        anthropic_api_key=_decrypt_stored_user_api_key(user_api_key_by_provider.get("anthropic")),
        openai_api_key=_decrypt_stored_user_api_key(user_api_key_by_provider.get("openai")),
    )

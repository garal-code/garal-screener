"""Garal screener application package.

The local dotenv file is loaded here, before any module of the package is imported,
because several modules read environment variables at import (`JWT_PRIVATE_KEY` in
`app/auth/security.py`, `INTERNAL_SERVICE_SECRET` in `app/auth/internal_service.py`,
`API_KEYS_ENCRYPTION_KEY` in `app/services/user_api_key_encryption.py`). Every entry
point (`main`, Alembic, scripts, tests) imports this package first. Variables already
in the environment win: on Railway there is no dotenv file and they come from the
environment directly.
"""

from dotenv import load_dotenv

load_dotenv()

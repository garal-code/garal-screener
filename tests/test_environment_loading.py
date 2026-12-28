"""
The local dotenv file is loaded before any module that reads environment variables at import.

Every check runs `import main` in a fresh interpreter whose working directory is a temporary
folder with its own dotenv file, so a developer's real file never changes the outcome
(`python -c` makes python-dotenv search from the working directory).
"""

import os
import subprocess
import sys
from pathlib import Path

from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
# Modules that read an environment variable when they are imported
MODULES_READING_ENVIRONMENT_AT_IMPORT = (
    "app.auth.security",
    "app.auth.internal_service",
    "app.services.user_api_key_encryption",
)
VARIABLES_READ_AT_IMPORT = ("JWT_PRIVATE_KEY", "API_KEYS_ENCRYPTION_KEY", "INTERNAL_SERVICE_SECRET")
DOTENV_INTERNAL_SERVICE_SECRET = "internal-service-secret-from-the-dotenv-file"


def _write_dotenv_file(directory: Path) -> None:
    private_key_pem = (
        Ed25519PrivateKey.generate()
        .private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        )
        .decode()
    )
    (directory / ".env").write_text(
        "ENV=local\n"
        f'JWT_PRIVATE_KEY="{private_key_pem}"\n'
        f"API_KEYS_ENCRYPTION_KEY={Fernet.generate_key().decode()}\n"
        f"INTERNAL_SERVICE_SECRET={DOTENV_INTERNAL_SERVICE_SECRET}\n"
    )


def _run_python_in_directory(script: str, working_directory: Path) -> subprocess.CompletedProcess:
    environment = {
        name: environment_value for name, environment_value in os.environ.items() if name not in VARIABLES_READ_AT_IMPORT
    }
    environment.pop("ENV", None)
    environment["PYTHONPATH"] = str(REPOSITORY_ROOT)
    return subprocess.run(  # noqa: S603 — fixed interpreter and script written by the test
        [sys.executable, "-c", script],
        cwd=working_directory,
        env=environment,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


class TestDotenvFileIsLoadedFirst:
    def test_app_starts_with_the_variables_of_the_dotenv_file_only(self, tmp_path):
        _write_dotenv_file(tmp_path)

        result = _run_python_in_directory(
            "import main\n"
            "from app.auth.internal_service import INTERNAL_SERVICE_SECRET\n"
            f"print(INTERNAL_SERVICE_SECRET == {DOTENV_INTERNAL_SERVICE_SECRET!r})\n",
            tmp_path,
        )

        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == "True"

    def test_dotenv_file_is_loaded_before_any_module_reading_variables_at_import(self, tmp_path):
        _write_dotenv_file(tmp_path)

        result = _run_python_in_directory(
            "import sys\n"
            "import dotenv\n"
            "real_load_dotenv = dotenv.load_dotenv\n"
            f"modules_reading_environment = set({MODULES_READING_ENVIRONMENT_AT_IMPORT!r})\n"
            "modules_loaded_at_first_call = []\n"
            "def recording_load_dotenv(*arguments, **keyword_arguments):\n"
            "    if not modules_loaded_at_first_call:\n"
            "        modules_loaded_at_first_call.append(sorted(modules_reading_environment & set(sys.modules)))\n"
            "    return real_load_dotenv(*arguments, **keyword_arguments)\n"
            "dotenv.load_dotenv = recording_load_dotenv\n"
            "import main\n"
            "print(modules_loaded_at_first_call)\n",
            tmp_path,
        )

        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == "[[]]"

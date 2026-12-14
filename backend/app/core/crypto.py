from __future__ import annotations

from functools import lru_cache

from cryptography.fernet import Fernet, InvalidToken

from app.core.config import get_settings
from app.core.errors import ConfigurationError


@lru_cache(maxsize=4)
def _fernet(key: str) -> Fernet:
    return Fernet(key.encode())


def encrypt_secret(plaintext: str) -> str:
    settings = get_settings()
    if not settings.secret_encryption_key:
        raise ConfigurationError("SECRET_ENCRYPTION_KEY is not configured")
    return _fernet(settings.secret_encryption_key).encrypt(plaintext.encode()).decode()


def decrypt_secret(ciphertext: str) -> str:
    settings = get_settings()
    try:
        return _fernet(settings.secret_encryption_key).decrypt(ciphertext.encode()).decode()
    except (InvalidToken, ValueError) as exc:
        raise ConfigurationError(
            "Stored secret could not be decrypted; check SECRET_ENCRYPTION_KEY"
        ) from exc

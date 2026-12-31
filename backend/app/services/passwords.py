"""Password hashing with Argon2id and conservative credential policies."""

from __future__ import annotations

from argon2 import PasswordHasher, Type
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

from ..config import Settings

MIN_PASSWORD_LENGTH = 10
MAX_PASSWORD_LENGTH = 128


def validate_password_policy(value: str) -> str:
    """Validate a new password without surprising normalization."""
    if len(value) < MIN_PASSWORD_LENGTH:
        raise ValueError(f"Пароль должен содержать не менее {MIN_PASSWORD_LENGTH} символов")
    if len(value) > MAX_PASSWORD_LENGTH:
        raise ValueError(f"Пароль должен содержать не более {MAX_PASSWORD_LENGTH} символов")
    if not value.strip():
        raise ValueError("Пароль не может состоять только из пробелов")
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise ValueError("Пароль содержит недопустимые управляющие символы")
    return value


class PasswordService:
    """Thin wrapper around argon2-cffi using Argon2id parameters."""

    def __init__(self, settings: Settings) -> None:
        self._hasher = PasswordHasher(
            time_cost=max(1, int(settings.argon2_time_cost)),
            memory_cost=max(1024, int(settings.argon2_memory_cost_kib)),
            parallelism=max(1, int(settings.argon2_parallelism)),
            hash_len=32,
            salt_len=16,
            type=Type.ID,
        )
        self._dummy_hash: str | None = None

    def hash(self, password: str) -> str:
        return self._hasher.hash(password)

    def verify(self, encoded_hash: str, password: str) -> tuple[bool, bool]:
        """Return (matches, needs_rehash); malformed hashes fail closed."""
        try:
            valid = self._hasher.verify(encoded_hash, password)
            if not valid:
                return False, False
            return True, bool(self._hasher.check_needs_rehash(encoded_hash))
        except (VerifyMismatchError, VerificationError, InvalidHashError, ValueError):
            return False, False

    def verify_dummy(self, password: str) -> None:
        """Spend comparable work when an account does not exist."""
        if self._dummy_hash is None:
            self._dummy_hash = self._hasher.hash("atlas-dummy-password-for-timing")
        self.verify(self._dummy_hash, password)

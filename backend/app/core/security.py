"""Password hashing (Argon2), JWT access tokens, and opaque token utilities."""

import hashlib
import secrets
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from typing import Any

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

from app.core.config import Settings, get_settings
from app.core.exceptions import UnauthorizedError

_PASSWORD_HASHER = PasswordHasher()


def hash_password(password: str) -> str:
    """Hash a plaintext password using Argon2id."""
    return _PASSWORD_HASHER.hash(password)


def verify_password(plain_password: str, password_hash: str) -> bool:
    """Verify a plaintext password against a stored Argon2 hash."""
    try:
        return _PASSWORD_HASHER.verify(password_hash, plain_password)
    except (VerifyMismatchError, InvalidHashError, VerificationError):
        return False


@lru_cache
def get_dummy_password_hash() -> str:
    """Return a cached dummy Argon2 hash for constant-time unknown-user checks."""
    return hash_password("DummyPasswordForTiming1!")


def generate_opaque_token() -> str:
    """Generate a cryptographically random URL-safe opaque token."""
    return secrets.token_urlsafe(48)


def hash_token(token: str) -> str:
    """Return the SHA-256 hex digest of an opaque token."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def create_access_token(
    *,
    subject: str,
    role: str,
    settings: Settings | None = None,
) -> tuple[str, int]:
    """Create a signed JWT access token and return (token, expires_in_seconds)."""
    resolved = settings or get_settings()
    now = datetime.now(UTC)
    expires_delta = timedelta(minutes=resolved.ACCESS_TOKEN_EXPIRE_MINUTES)
    expires_at = now + expires_delta
    payload: dict[str, Any] = {
        "sub": subject,
        "role": role,
        "iat": int(now.timestamp()),
        "exp": int(expires_at.timestamp()),
    }
    encoded = jwt.encode(
        payload,
        resolved.SECRET_KEY,
        algorithm=resolved.JWT_ALGORITHM,
    )
    return encoded, int(expires_delta.total_seconds())


def decode_access_token(
    token: str,
    *,
    settings: Settings | None = None,
) -> dict[str, Any]:
    """Decode and validate a JWT access token using the configured fixed algorithm."""
    resolved = settings or get_settings()
    try:
        payload = jwt.decode(
            token,
            resolved.SECRET_KEY,
            algorithms=[resolved.JWT_ALGORITHM],
            options={"require": ["sub", "role", "exp", "iat"]},
        )
    except jwt.InvalidTokenError:
        raise UnauthorizedError("Invalid or expired access token.") from None
    return payload

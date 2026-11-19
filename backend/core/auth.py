"""Password and JWT primitives; uses installed bcrypt/PyJWT, no legacy patches."""

from datetime import datetime, timezone
from functools import lru_cache
from uuid import UUID

import bcrypt
import jwt

from backend.config import Settings
from backend.core.exceptions import AuthenticationError, InvalidInputError

AUTHENTICATION_MESSAGE = "Invalid authentication credentials."


def normalize_username(value: str) -> str:
    value = value.strip()
    if not value or len(value) > 64 or not value.isprintable() or any(c.isspace() for c in value):
        raise InvalidInputError("Invalid username.")
    return value


def password_bytes(password: str, *, minimum: int = 1) -> bytes:
    try:
        encoded = password.encode("utf-8")
    except (AttributeError, UnicodeError):
        raise InvalidInputError("Invalid password input.") from None
    if not minimum <= len(encoded) <= 72 or b"\x00" in encoded or not password.strip():
        raise InvalidInputError(f"Password must contain {minimum} to 72 UTF-8 bytes and no NUL.")
    return encoded


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password_bytes(password, minimum=12), bcrypt.gensalt(rounds=12)).decode("ascii")


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return bcrypt.checkpw(password_bytes(password), password_hash.encode("ascii"))
    except (InvalidInputError, ValueError, TypeError, AttributeError, UnicodeError):
        return False


@lru_cache(maxsize=1)
def _dummy_password_hash() -> str:
    return hash_password("not-an-application-account-password")


def verify_login_password(password: str, password_hash: str | None) -> bool:
    # Run this whole function in a thread: unknown users also perform bcrypt work.
    return verify_password(password, password_hash if password_hash is not None else _dummy_password_hash())


def create_access_token(user_id: UUID, settings: Settings) -> str:
    now = int(datetime.now(timezone.utc).timestamp())
    return jwt.encode(
        {"sub": str(user_id), "iat": now, "nbf": now,
         "exp": now + settings.jwt_access_token_expire_minutes * 60,
         "iss": settings.jwt_issuer, "aud": settings.jwt_audience},
        settings.jwt_secret_key.get_secret_value(), algorithm=settings.jwt_algorithm,
    )


def decode_access_token(token: str, settings: Settings) -> UUID:
    try:
        if not isinstance(token, str) or not token or len(token) > 4096:
            raise ValueError("invalid token input")
        claims = jwt.decode(
            token, settings.jwt_secret_key.get_secret_value(), algorithms=[settings.jwt_algorithm],
            issuer=settings.jwt_issuer, audience=settings.jwt_audience,
            options={"require": ["sub", "iat", "nbf", "exp", "iss", "aud"], "strict_aud": True},
        )
        if any(type(claims[name]) is not int for name in ("iat", "nbf", "exp")) or claims["exp"] <= claims["iat"]:
            raise ValueError("invalid token times")
        return UUID(claims["sub"])
    except (jwt.PyJWTError, ValueError, TypeError, AttributeError):
        raise AuthenticationError(AUTHENTICATION_MESSAGE) from None

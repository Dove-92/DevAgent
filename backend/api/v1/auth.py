"""Login/me flow migrated from EduAgent; single-user namespace, no registration."""

from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from backend.config import Settings
from backend.core.auth import AUTHENTICATION_MESSAGE, create_access_token, normalize_username, password_bytes, verify_login_password
from backend.core.exceptions import AuthenticationError, InvalidInputError
from backend.core.logger import get_logger
from backend.db.models import User
from backend.dependencies import get_app_settings, get_current_user, get_db

router = APIRouter()
logger = get_logger(__name__)


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    username: str = Field(min_length=1, max_length=64)
    password: SecretStr = Field(min_length=1, max_length=72)

    @field_validator("username")
    @classmethod
    def valid_username(cls, value: str) -> str:
        try:
            return normalize_username(value)
        except InvalidInputError:
            raise ValueError("Invalid username.") from None

    @field_validator("password")
    @classmethod
    def valid_password(cls, value: SecretStr) -> SecretStr:
        try:
            password_bytes(value.get_secret_value())
        except InvalidInputError:
            raise ValueError("Invalid password input.") from None
        return value


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int
    user_id: UUID


class UserIdentity(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    username: str
    is_active: bool


@router.post("/login", response_model=TokenResponse)
async def login(req: LoginRequest, db: AsyncSession = Depends(get_db), settings: Settings = Depends(get_app_settings)):
    user = await db.scalar(select(User).where(User.username == req.username))
    valid = await run_in_threadpool(
        verify_login_password, req.password.get_secret_value(), user.password_hash if user is not None else None,
    )
    if user is None or not valid or not user.is_active:
        raise AuthenticationError(AUTHENTICATION_MESSAGE)
    token = create_access_token(user.id, settings)
    logger.info("auth.login_success", user_id=str(user.id))
    return TokenResponse(access_token=token, expires_in=settings.jwt_access_token_expire_minutes * 60, user_id=user.id)


@router.get("/me", response_model=UserIdentity)
async def get_me(current_user: User = Depends(get_current_user)):
    return current_user

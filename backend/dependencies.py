"""Authentication dependency adapted from EduAgent, with current-user DB checks."""

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from backend.config import Settings, get_settings
from backend.core.auth import AUTHENTICATION_MESSAGE, decode_access_token
from backend.core.exceptions import AuthenticationError
from backend.db.models import User
from backend.db.session import Database

bearer_scheme = HTTPBearer(auto_error=False)


def get_app_settings(request: Request) -> Settings:
    if request.app.state.settings is None:
        request.app.state.settings = get_settings()
    return request.app.state.settings


def get_app_database(request: Request) -> Database:
    if request.app.state.database is None:
        request.app.state.database = Database(get_app_settings(request))
    return request.app.state.database


async def get_db(request: Request):
    async with get_app_database(request).session() as session:
        yield session


async def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: AsyncSession = Depends(get_db), settings: Settings = Depends(get_app_settings),
) -> User:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise AuthenticationError(AUTHENTICATION_MESSAGE)
    user_id = decode_access_token(credentials.credentials, settings)
    user = await db.get(User, user_id)
    if user is None or not user.is_active:
        raise AuthenticationError(AUTHENTICATION_MESSAGE)
    return user

"""Lazy application sessions adapted from EduAgent/backend/dependencies.py."""

from contextlib import asynccontextmanager
from functools import lru_cache

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend.config import Settings, get_settings
from backend.core.exceptions import InvalidInputError


class Database:
    def __init__(self, settings: Settings):
        if settings.db_name != "devagent" or settings.db_user != "devagent_user":
            raise InvalidInputError("Application sessions require the independent database and application role.")
        self.engine = create_async_engine(
            settings.database_url, pool_size=5, max_overflow=0, pool_pre_ping=True,
            echo=False, hide_parameters=True,
        )
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)

    @asynccontextmanager
    async def session(self):
        async with self.sessions() as session:
            try:
                yield session
                await session.commit()
            except BaseException:
                await session.rollback()
                raise

    async def aclose(self) -> None:
        await self.engine.dispose()


@lru_cache
def get_database() -> Database:
    return Database(get_settings())


async def get_db():
    async with get_database().session() as session:
        yield session


async def close_database() -> None:
    if get_database.cache_info().currsize:
        try:
            await get_database().aclose()
        finally:
            get_database.cache_clear()

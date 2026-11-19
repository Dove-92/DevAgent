"""Local health probes; no provider calls, model loading or schema writes."""

import asyncio

from asyncpg import PostgresError
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from backend.core.logger import get_logger
from backend.dependencies import get_app_database, get_app_settings

router = APIRouter(tags=["health"])
logger = get_logger(__name__)
READINESS_TIMEOUT_SECONDS = 3.0


@router.get("/livez")
async def livez():
    return {"status": "alive"}


@router.get("/readyz")
async def readyz(request: Request):
    settings = get_app_settings(request)
    checks = {"database": False, "schema": False}
    try:
        # Include pool acquisition, query and session exit in the same deadline.
        async with asyncio.timeout(READINESS_TIMEOUT_SECONDS):
            async with get_app_database(request).session() as session:
                await session.execute(text("SET TRANSACTION READ ONLY"))
                row = (await session.execute(text("""
                    SELECT 1 AS ping, current_database() AS database, current_user AS username,
                           to_regclass('public.users') IS NOT NULL AS users,
                           to_regclass('public.repositories') IS NOT NULL AS repositories,
                           to_regclass('public.reports') IS NOT NULL AS reports
                """))).mappings().one()
                checks["database"] = (row["ping"] == 1 and row["database"] == settings.db_name
                                      and row["username"] == settings.db_user)
                checks["schema"] = all(row[name] for name in ("users", "repositories", "reports"))
    except (SQLAlchemyError, PostgresError, OSError, TimeoutError) as exc:
        checks = {"database": False, "schema": False}
        logger.warning("health.database_unavailable", error_type=type(exc).__name__)
    ready = all(checks.values())
    return JSONResponse(status_code=200 if ready else 503, content={
        "status": "ready" if ready else "not_ready", "checks": checks,
        "capabilities": {
            "llm": {"configured": settings.llm_configured, "connectivity": "not_checked"},
            "local_models": {"availability": "not_checked", "loaded_by_startup": False},
        },
    })

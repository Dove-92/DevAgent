from fastapi import APIRouter, FastAPI

from backend.api.health import router as health_router
from backend.api.v1.auth import router as auth_router
from backend.api.v1.reports import router as reports_router
from backend.api.v1.repositories import router as repositories_router

api_router = APIRouter()
api_router.include_router(auth_router, prefix="/auth", tags=["auth"])
api_router.include_router(reports_router, tags=["tasks"])
api_router.include_router(repositories_router, tags=['repositories'])


def register_routers(app: FastAPI) -> None:
    app.include_router(health_router)
    app.include_router(api_router, prefix="/api/v1")

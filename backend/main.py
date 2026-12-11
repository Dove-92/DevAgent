"""Single-process service assembly; no startup migrations or model loading."""

import sys
import asyncio
from contextlib import AsyncExitStack, asynccontextmanager
from http import HTTPStatus
from time import perf_counter
from uuid import uuid4

from asyncpg import PostgresError
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError
from starlette.exceptions import HTTPException
from starlette.middleware.cors import CORSMiddleware

from backend.api.router import register_routers
from backend.config import Settings, get_settings
from backend.core.auth import AUTHENTICATION_MESSAGE
from backend.core.exceptions import (
    AgentUnavailableError, AuthenticationError, DevAgentBaseError, FileParseError, InvalidInputError,
    LLMAPIError, MilvusConnectionError, MissingConfigError,
)
from backend.core.logger import configure_logging, get_logger, request_id_context
from backend.db.session import Database, close_database

logger = get_logger(__name__)


async def close_llm_if_loaded() -> None:
    # Do not import the LLM adapter just to shut down a health-only service.
    module = sys.modules.get("backend.core.llm_factory")
    if module is not None:
        await module.LLMFactory.aclose()


async def close_local_models_if_loaded() -> None:
    module = sys.modules.get("backend.core.knowledge_base")
    ranker = sys.modules.get("backend.core.reranker")
    if module is not None and (module.BGEMEmbedder._instance is not None
                              or ranker is not None and ranker.BGEReranker._instance is not None):
        await asyncio.to_thread(module.release_models)


async def close_reports(app):
    if app.state.report_service is not None:
        await app.state.report_service.aclose()


class ConfiguredCORSMiddleware:
    """Resolve app-bound configuration after lifespan, preserving lazy imports."""

    def __init__(self, app):
        self.app = app
        self.cors = None

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        if self.cors is None:
            state = scope["app"].state
            state.settings = state.settings or get_settings()
            self.cors = CORSMiddleware(
                self.app, allow_origins=state.settings.cors_origins,
                allow_methods=["GET", "POST"],
                allow_headers=["Authorization", "Content-Type"],
                expose_headers=["X-Request-ID"], allow_credentials=False,
            )
        await self.cors(scope, receive, send)


def error_response(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": {"code": code, "message": message}})


def create_app(settings: Settings | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.settings = app.state.settings or get_settings()
        configure_logging(app.state.settings)
        async with AsyncExitStack() as resources:
            # Every cleanup runs even if another cleanup or the lifespan body fails.
            resources.push_async_callback(close_llm_if_loaded)
            resources.push_async_callback(close_database)
            app.state.database = app.state.database or Database(app.state.settings)
            resources.push_async_callback(app.state.database.aclose)
            resources.push_async_callback(close_local_models_if_loaded)
            await resources.enter_async_context(app.state.dev_tools_mcp.session_manager.run())
            resources.push_async_callback(close_reports, app)
            logger.info("service.started", port=app.state.settings.app_port)
            yield
        logger.info("service.stopped")

    app = FastAPI(title="DevAgent", debug=False, lifespan=lifespan)
    app.state.settings = settings  # Resolve lazily: module import needs no .env or connections.
    app.state.database = None
    app.state.report_service = None
    from backend.mcp.dev_tools_server import create_dev_tools_server
    mcp, mcp_app = create_dev_tools_server(
        lambda: app.state.settings or get_settings(), lambda: app.state.database)
    app.state.dev_tools_mcp = mcp
    app.mount('/mcp/dev-tools', mcp_app)
    register_routers(app)

    @app.middleware("http")
    async def request_context(request: Request, call_next):
        request_id = str(uuid4())
        request.state.request_id = request_id
        started = perf_counter()
        with request_id_context(request_id):
            try:
                if request.method == 'POST' and request.url.path == '/api/v1/unified/chat':
                    chunks, size = [], 0
                    async for chunk in request.stream():
                        size += len(chunk)
                        if size > 1024 * 1024:
                            break
                        chunks.append(chunk)
                    if size > 1024 * 1024:
                        response = error_response(413, 'INPUT_TOO_LARGE', 'Task input exceeds 1 MiB.')
                    else:
                        request._body = b''.join(chunks)
                        response = await call_next(request)
                else:
                    response = await call_next(request)
            except Exception as exc:
                response = await unexpected_error(request, exc)
            logger.info("request.completed", method=request.method, status=response.status_code,
                        duration_ms=round((perf_counter() - started) * 1000, 2))
        response.headers["X-Request-ID"] = request_id
        if request.url.path.startswith("/api/v1/auth/"):
            response.headers["Cache-Control"] = "no-store"
            response.headers["Pragma"] = "no-cache"
        return response

    # Outer to the request boundary so sanitized failures also receive CORS headers.
    app.add_middleware(ConfiguredCORSMiddleware)

    @app.exception_handler(AuthenticationError)
    async def authentication_error(request: Request, exc: AuthenticationError):
        return JSONResponse(
            status_code=401, headers={"WWW-Authenticate": "Bearer"},
            content={"error": {"code": "UNAUTHENTICATED", "message": AUTHENTICATION_MESSAGE}},
        )

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request: Request, exc: RequestValidationError):
        fields = [{"field": ".".join(str(v) for v in e["loc"]), "code": e["type"]} for e in exc.errors()]
        return JSONResponse(status_code=422, content={"error": {"code": "INVALID_INPUT", "message": "Request validation failed.", "fields": fields}})

    @app.exception_handler(SQLAlchemyError)
    @app.exception_handler(PostgresError)
    async def database_error(request: Request, exc: SQLAlchemyError | PostgresError):
        logger.error("database.unavailable", error_type=type(exc).__name__)
        return JSONResponse(status_code=503, content={"error": {"code": "DATABASE_UNAVAILABLE", "message": "Service temporarily unavailable."}})

    @app.exception_handler(DevAgentBaseError)
    async def domain_error(request: Request, exc: DevAgentBaseError):
        from backend.core.repo_errors import RepositoryScopeRejected
        if isinstance(exc, RepositoryScopeRejected):
            return error_response(403, exc.code, str(exc))
        if isinstance(exc, (InvalidInputError, FileParseError)):
            return error_response(422, exc.code, "Request could not be processed.")
        status = 503 if isinstance(exc, (AgentUnavailableError, MissingConfigError, LLMAPIError, MilvusConnectionError)) else 500
        logger.error("request.domain_error", error_type=type(exc).__name__, code=exc.code)
        return error_response(status, exc.code, "Service temporarily unavailable." if status == 503 else "Internal server error.")

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException):
        response = error_response(exc.status_code, "HTTP_ERROR", HTTPStatus(exc.status_code).phrase)
        if exc.status_code == 405 and exc.headers and "Allow" in exc.headers:
            response.headers["Allow"] = exc.headers["Allow"]
        return response

    @app.exception_handler(Exception)
    async def unexpected_error(request: Request, exc: Exception):
        logger.error("request.unexpected_error", error_type=type(exc).__name__)
        return error_response(500, "INTERNAL_ERROR", "Internal server error.")

    return app


app = create_app()

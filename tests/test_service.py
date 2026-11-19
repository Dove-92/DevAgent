"""Offline HTTP/lifecycle tests; DB doubles never represent live service success."""

import asyncio
import io
import logging
import sys
from contextlib import asynccontextmanager
from types import SimpleNamespace

import httpx
import pytest
from asyncpg import InvalidPasswordError
from sqlalchemy.exc import OperationalError

from backend.config import Settings
from backend.core.exceptions import AgentUnavailableError, InvalidInputError, MissingConfigError
from backend.main import create_app
import backend.main as main
import backend.api.health as health


@pytest.fixture
def config(tmp_path, monkeypatch):
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)
    paths = [tmp_path / "embedding", tmp_path / "reranker"]
    for path, weight in zip(paths, ("pytorch_model.bin", "model.safetensors")):
        path.mkdir()
        for name in (weight, "config.json", "tokenizer_config.json"):
            (path / name).touch()
    monkeypatch.setattr(main, "configure_logging", lambda settings: None)
    return Settings(_env_file=None, db_password="offline-service-password-12345",
                    jwt_secret_key="j" * 40, mcp_api_key="m" * 40,
                    bge_m3_model_path=paths[0], reranker_model_path=paths[1])


class FakeDatabase:
    def __init__(self):
        self.row = dict(ping=1, database="devagent", username="devagent_user",
                        users=True, repositories=True, reports=True)
        self.queries = []
        self.error = None
        self.delay = 0
        self.close_error = False
        self.closed = 0
        self.exited = False

    @asynccontextmanager
    async def session(self):
        try:
            if self.error:
                raise self.error
            await asyncio.sleep(self.delay)
            yield self
        finally:
            self.exited = True

    async def execute(self, statement):
        self.queries.append(str(statement))
        return SimpleNamespace(mappings=lambda: SimpleNamespace(one=lambda: self.row))

    async def aclose(self):
        self.closed += 1
        if self.close_error:
            raise RuntimeError("close failed")


@asynccontextmanager
async def client_for(app):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        yield client


@pytest.mark.asyncio
async def test_liveness_has_no_database_or_llm_dependency(config, monkeypatch):
    app = create_app(config)
    def forbidden(*args):
        pytest.fail("liveness must not construct or query external resources")
    monkeypatch.setattr(health, "get_app_database", forbidden)
    async with client_for(app) as client:
        response = await client.get("/livez")
    assert response.status_code == 200 and response.json() == {"status": "alive"}
    assert app.state.database is None and not config.llm_configured


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["ready", "connection", "sql", "authentication", "timeout", "schema", "wrong_role", "wrong_database"])
async def test_readiness_is_bounded_readonly_and_reports_actual_checks(config, monkeypatch, case):
    app, database = create_app(config), FakeDatabase()
    app.state.database = database
    if case == "connection": database.error = OSError("private credentials")
    if case == "sql": database.error = OperationalError("private SQL", None, RuntimeError("secret"))
    if case == "authentication": database.error = InvalidPasswordError("private credentials")
    if case == "timeout":
        database.delay = 1
        monkeypatch.setattr(health, "READINESS_TIMEOUT_SECONDS", 0.01)
    if case == "schema": database.row["reports"] = False
    if case == "wrong_role": database.row["username"] = "eduagent_user"
    if case == "wrong_database": database.row["database"] = "eduagent"
    async with client_for(app) as client:
        response = await client.get("/readyz")
        assert (await client.get("/livez")).status_code == 200
    assert response.status_code == (200 if case == "ready" else 503)
    assert response.json()["status"] == ("ready" if case == "ready" else "not_ready")
    assert response.json()["capabilities"]["llm"] == {"configured": False, "connectivity": "not_checked"}
    assert response.json()["capabilities"]["local_models"]["loaded_by_startup"] is False
    assert database.exited
    assert "private" not in response.text and "secret" not in response.text
    if database.queries:
        assert database.queries[0] == "SET TRANSACTION READ ONLY"
        assert all("INSERT" not in q and "CREATE" not in q for q in database.queries)


@pytest.mark.asyncio
async def test_cors_uses_injected_settings_and_exposes_request_id(config):
    app = create_app(config.model_copy(update={"frontend_port": 3333}))
    async with client_for(app) as client:
        headers = {"Origin": "http://127.0.0.1:3333", "Access-Control-Request-Method": "POST",
                   "Access-Control-Request-Headers": "Authorization,Content-Type"}
        assert (await client.options("/api/v1/auth/login", headers=headers)).status_code == 200
        headers["Origin"] = "http://untrusted.example"
        assert (await client.options("/api/v1/auth/login", headers=headers)).status_code == 400
        response = await client.get("/livez", headers={"Origin": "http://127.0.0.1:3333"})
        assert response.headers["Access-Control-Allow-Origin"] == "http://127.0.0.1:3333"
        assert response.headers["Access-Control-Expose-Headers"] == "X-Request-ID"
        assert "Access-Control-Allow-Credentials" not in response.headers
        denied = await client.get("/livez", headers={"Origin": "http://127.0.0.1:3001"})
        assert "Access-Control-Allow-Origin" not in denied.headers


@pytest.mark.asyncio
@pytest.mark.parametrize("exc,status,code", [
    (RuntimeError("private password=secret"), 500, "INTERNAL_ERROR"),
    (MissingConfigError("private key=secret"), 503, "MISSING_CONFIG"),
    (InvalidInputError("private path=secret"), 422, "INVALID_INPUT"),
    (InvalidPasswordError("private database credentials"), 503, "DATABASE_UNAVAILABLE"),
    (AgentUnavailableError("private dependency details"), 503, "AGENT_UNAVAILABLE"),
])
async def test_error_boundary_sanitizes_and_preserves_cors_and_request_id(config, exc, status, code):
    app = create_app(config)
    @app.get("/failure")
    async def fail():
        raise exc
    async with client_for(app) as client:
        response = await client.get("/failure", headers={"Origin": config.cors_origins[0]})
    assert response.status_code == status and response.json()["error"]["code"] == code
    assert "private" not in response.text and "secret" not in response.text
    assert response.headers["X-Request-ID"]
    assert response.headers["Access-Control-Allow-Origin"] == config.cors_origins[0]


@pytest.mark.asyncio
@pytest.mark.parametrize("method,path,status", [("GET", "/missing", 404), ("POST", "/livez", 405)])
async def test_http_errors_are_consistent(config, method, path, status):
    async with client_for(create_app(config)) as client:
        response = await client.request(method, path)
    assert response.status_code == status and response.json()["error"]["code"] == "HTTP_ERROR"
    assert response.headers["X-Request-ID"]
    if status == 405:
        assert "GET" in response.headers["Allow"]


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [None, "body", "database_close", "cached_close"])
async def test_lifespan_constructs_once_and_always_attempts_all_cleanup(config, monkeypatch, failure):
    database, calls = FakeDatabase(), []
    def factory(settings):
        assert settings is config
        calls.append("create")
        return database
    async def close_cached():
        calls.append("cached")
        if failure == "cached_close": raise RuntimeError("cached close failed")
    async def close_llm():
        calls.append("llm")
    monkeypatch.setattr(main, "Database", factory)
    monkeypatch.setattr(main, "close_database", close_cached)
    monkeypatch.setitem(sys.modules, "backend.core.llm_factory", SimpleNamespace(LLMFactory=SimpleNamespace(aclose=close_llm)))
    app = create_app(config)
    assert calls == []
    database.close_error = failure == "database_close"
    try:
        async with app.router.lifespan_context(app):
            assert calls == ["create"] and database.queries == []
            async with client_for(app) as client:
                assert (await client.get("/livez")).status_code == 200
            if failure == "body": raise RuntimeError("body failed")
    except (RuntimeError, ExceptionGroup):
        assert failure is not None
    else:
        assert failure is None
    assert database.closed == 1 and calls == ["create", "cached", "llm"]


@pytest.mark.asyncio
async def test_shutdown_does_not_import_unused_llm_adapter(monkeypatch):
    monkeypatch.delitem(sys.modules, "backend.core.llm_factory", raising=False)
    await main.close_llm_if_loaded()
    assert "backend.core.llm_factory" not in sys.modules


def test_uvicorn_private_handlers_cannot_bypass_redaction(config):
    from backend.core.logger import configure_logging
    names = ["", "uvicorn", "uvicorn.error", "uvicorn.access", "sqlalchemy.engine",
             "sqlalchemy.pool", "httpx", "httpcore", "openai"]
    states = {name: (logging.getLogger(name).handlers[:], logging.getLogger(name).level,
                     logging.getLogger(name).propagate) for name in names}
    output, unsafe_output = io.StringIO(), io.StringIO()
    try:
        server_logger = logging.getLogger("uvicorn.access")
        server_logger.handlers = [logging.StreamHandler(unsafe_output)]
        server_logger.propagate = False
        configure_logging(config, stream=output)
        server_logger.info("GET /livez?token=private-query-token password=private-password")
        server_logger.info("configured secret %s", config.db_password.get_secret_value())
        assert not unsafe_output.getvalue()
        assert "[REDACTED]" in output.getvalue()
        assert "private-query-token" not in output.getvalue()
        assert "private-password" not in output.getvalue()
        assert config.db_password.get_secret_value() not in output.getvalue()
    finally:
        for name, (handlers, level, propagate) in states.items():
            target = logging.getLogger(name)
            target.handlers, target.level, target.propagate = handlers, level, propagate

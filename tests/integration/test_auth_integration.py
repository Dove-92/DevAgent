"""Real PostgreSQL + ASGI auth, with transaction-only accounts and no migrations."""

import asyncio
import os
from types import SimpleNamespace
from uuid import UUID, uuid4

import httpx
import pytest
import pytest_asyncio
from pydantic import SecretStr
from sqlalchemy import func, insert, select, text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from backend.config import get_settings
from backend.core.auth import hash_password, verify_password
from backend.db.migrations import MigrationError
from backend.db.models import User
from backend.dependencies import get_db
from backend.main import create_app
from scripts.seed_demo import DemoAccountExistsError, create_demo_user

pytestmark = pytest.mark.integration
PASSWORD = "integration-demo-password-1234"


def auth_settings():
    return get_settings().model_copy(update={
        "jwt_secret_key": SecretStr("integration-signing-key-" + "j" * 40),
        "deepseek_api_key": None,
    })


@pytest_asyncio.fixture
async def auth_context():
    password = os.environ.get("DEVAGENT_TEST_OWNER_PASSWORD")
    if not password:
        pytest.skip("Provide a process-only owner password for rollback auth fixtures")
    settings = auth_settings()
    engine = create_async_engine(settings.database_url.set(username="eduagent_user", password=password), echo=False, hide_parameters=True)
    try:
        async with engine.connect() as connection:
            transaction = await connection.begin()
            try:
                username = "auth_fixture_" + uuid4().hex
                if await connection.scalar(select(func.count()).select_from(User)) == 0:
                    created = await connection.run_sync(lambda c: create_demo_user(c, username, PASSWORD))
                    identity = UUID(created["user_id"])
                else:
                    # An initialized installation must not delete its demo user
                    # or weaken the one-time seed rule just to run auth tests.
                    identity = uuid4()
                    await connection.execute(insert(User).values(id=identity, username=username,
                                                                password_hash=hash_password(PASSWORD)))
                await connection.execute(text("SET LOCAL ROLE devagent_user"))
                app = create_app(settings)

                async def database_override():
                    async with AsyncSession(bind=connection, expire_on_commit=False, join_transaction_mode="create_savepoint") as session:
                        assert await session.scalar(text("SELECT current_user")) == "devagent_user"
                        try:
                            yield session
                            await session.commit()
                        except BaseException:
                            await session.rollback()
                            raise

                app.dependency_overrides[get_db] = database_override
                ready, release = asyncio.Event(), asyncio.Event()
                async def serve_lifespan():
                    # MCP's AnyIO cancel scope must enter and exit in one task;
                    # pytest-asyncio resumes yield fixtures in another task.
                    async with app.router.lifespan_context(app):
                        ready.set()
                        await release.wait()
                lifespan = asyncio.create_task(serve_lifespan())
                try:
                    await asyncio.wait_for(ready.wait(), timeout=10)
                    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                        yield SimpleNamespace(client=client, connection=connection, username=username, user_id=identity)
                finally:
                    release.set()
                    await lifespan
            finally:
                await transaction.rollback()
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_owner_fixture_then_real_runtime_login_and_identity(auth_context):
    ctx = auth_context
    login = await ctx.client.post("/api/v1/auth/login", json={"username": ctx.username, "password": PASSWORD})
    assert login.status_code == 200
    token = login.json()["access_token"]
    me = await ctx.client.get("/api/v1/auth/me", headers={"Authorization": "Bearer " + token})
    assert me.status_code == 200
    assert me.json() == {"id": str(ctx.user_id), "username": ctx.username, "is_active": True}
    assert "password_hash" not in me.text and PASSWORD not in login.text + me.text


@pytest.mark.asyncio
@pytest.mark.parametrize("different_username", [False, True])
async def test_one_time_seed_never_replaces_password(auth_context, different_username):
    ctx = auth_context
    await ctx.connection.execute(text("SET LOCAL ROLE eduagent_user"))
    before = await ctx.connection.scalar(select(User.password_hash).where(User.id == ctx.user_id))
    name = "another_user" if different_username else ctx.username
    with pytest.raises(DemoAccountExistsError):
        async with ctx.connection.begin_nested():
            await ctx.connection.run_sync(lambda c: create_demo_user(c, name, "different-password-1234"))
    after = await ctx.connection.scalar(select(User.password_hash).where(User.id == ctx.user_id))
    assert before == after and verify_password(PASSWORD, after)


@pytest.mark.asyncio
async def test_application_role_cannot_initialize_account(auth_context):
    ctx = auth_context
    with pytest.raises(MigrationError, match="role"):
        await ctx.connection.run_sync(lambda c: create_demo_user(c, "forbidden", PASSWORD))


@pytest.mark.asyncio
async def test_disabling_user_invalidates_identity_lookup(auth_context):
    ctx = auth_context
    login = await ctx.client.post("/api/v1/auth/login", json={"username": ctx.username, "password": PASSWORD})
    assert login.status_code == 200
    token = login.json()["access_token"]
    await ctx.connection.execute(text("SET LOCAL ROLE eduagent_user"))
    await ctx.connection.execute(text("UPDATE public.users SET is_active=false WHERE id=:id"), {"id": ctx.user_id})
    await ctx.connection.execute(text("SET LOCAL ROLE devagent_user"))
    me = await ctx.client.get("/api/v1/auth/me", headers={"Authorization": "Bearer " + token})
    login_again = await ctx.client.post("/api/v1/auth/login", json={"username": ctx.username, "password": PASSWORD})
    assert me.status_code == login_again.status_code == 401
    assert me.json() == login_again.json()


@pytest.mark.asyncio
async def test_runtime_dependency_uses_application_role_and_closes_pool():
    app = create_app(auth_settings())
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post("/api/v1/auth/login", json={"username": "nonexistent_auth_fixture", "password": PASSWORD})
            assert response.status_code == 401
            assert app.state.database.engine.url.username == "devagent_user"
    assert app.state.database.engine.pool.checkedin() == 0

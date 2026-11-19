"""Read-only readiness on the existing independent database, no owner required."""

import httpx
import pytest
from sqlalchemy import text

from backend.config import get_settings
from backend.main import create_app

pytestmark = pytest.mark.integration


@pytest.mark.asyncio
async def test_health_without_model_key_and_real_application_pool_lifecycle():
    app = create_app(get_settings().model_copy(update={"deepseek_api_key": None}))
    async with app.router.lifespan_context(app):
        database = app.state.database
        assert database.engine.pool.checkedin() == 0
        assert database.engine.url.username == "devagent_user"
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            assert (await client.get("/livez")).json() == {"status": "alive"}
            assert database.engine.pool.checkedin() == 0
            ready = await client.get("/readyz")
            assert ready.status_code == 200
            assert ready.json()["checks"] == {"database": True, "schema": True}
            assert ready.json()["capabilities"]["llm"]["configured"] is False
            assert database.engine.pool.checkedin() == 1
            assert database.engine.pool.checkedout() == 0
            assert (await client.post("/api/v1/auth/login", json={"username": "missing_service_fixture", "password": "not-a-real-password"})).status_code == 401
        async with database.session() as session:
            assert (await session.execute(text("SELECT current_user, current_database()"))).one() == ("devagent_user", "devagent")
    assert database.engine.pool.checkedin() == database.engine.pool.checkedout() == 0

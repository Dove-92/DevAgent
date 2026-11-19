"""Read-only UI endpoints: JWT/owner filtering and bounded artifact reads."""
import hashlib
import json
from contextlib import asynccontextmanager
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest

from tests.test_mcp import config, tool_app
from tests.test_reports import MemoryStore
from backend.core.auth import create_access_token
from backend.core.reports import ReportService
from backend.dependencies import get_app_database


@pytest.mark.asyncio
async def test_repository_choices_and_source_http_authorization(tool_app):
    ctx = tool_app
    class Database:
        @asynccontextmanager
        async def session(self): yield self
        async def get(self, model, identity): return SimpleNamespace(id=identity, is_active=True)
        async def scalars(self, query):
            assert 'repositories.owner_id =' in str(query)
            owner = query.compile().params['owner_id_1']
            return SimpleNamespace(all=lambda: [SimpleNamespace(id=ctx.repo, alias='demo',
                index_status='ready', indexed_commit=ctx.commit)] if owner == ctx.user else [])
    ctx.app.dependency_overrides[get_app_database] = Database
    headers = {'Authorization': 'Bearer ' + create_access_token(ctx.user, ctx.settings)}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=ctx.app), base_url='http://test') as client:
        rows = await client.get('/api/v1/repositories', headers=headers)
        assert rows.status_code == 200 and rows.json()['items'][0]['id'] == str(ctx.repo)
        assert 'root_path' not in rows.text
        url = f'/api/v1/repositories/{ctx.repo}/source'
        params = {'commit':ctx.commit, 'path':'accounts.py', 'start_line':1, 'end_line':2}
        assert (await client.get(url, params=params, headers=headers)).status_code == 200
        other = {'Authorization': 'Bearer ' + create_access_token(uuid4(), ctx.settings)}
        assert (await client.get(url, params=params, headers=other)).status_code == 404
        assert (await client.get('/api/v1/repositories', headers=other)).json()['items'] == []
        assert (await client.get(url, params={**params, 'path':'../secret.py'}, headers=headers)).status_code == 422
        assert (await client.get(url, params={**params, 'end_line':301}, headers=headers)).status_code == 422
        assert (await client.get('/api/v1/repositories')).status_code == 401


@pytest.mark.asyncio
async def test_artifact_is_owner_checked_and_matches_saved_hash(tool_app, tmp_path, monkeypatch):
    from backend.core import test_context
    ctx, report_id, session_id = tool_app, uuid4(), uuid4()
    root = tmp_path / 'artifacts'
    monkeypatch.setattr(test_context, 'ARTIFACT_ROOT', root)
    directory = root / str(report_id)
    (directory / 'workspace').mkdir(parents=True)
    (directory / 'generated').mkdir()
    source, code = 'def f(): return 1\n', 'from sample import f\ndef test_f(): assert f() == 1\n'
    (directory / 'workspace/sample.py').write_text(source, newline='\n')
    (directory / 'generated/test_generated.py').write_text(code, newline='\n')
    artifact = {'report_id':str(report_id), 'name':'test_generated.py', 'content_hash':hashlib.sha256(code.encode()).hexdigest()}
    (directory / 'manifest.json').write_text(json.dumps({'user_id':str(ctx.user), 'repository':str(ctx.repo),
        'commit':ctx.commit, 'profile':'python311-basic', 'files':{'sample.py':hashlib.sha256(source.encode()).hexdigest()}, 'artifact':artifact}))
    store = MemoryStore()
    store.rows[report_id] = {'owner':ctx.user, 'report_id':str(report_id), 'session_id':str(session_id), 'status':'done',
        'result':{'steps':[{'response':{'task_type':'test_gen', 'data':{'artifact':artifact}}}]}}
    ctx.app.state.report_service = ReportService(store)
    class DB:
        @asynccontextmanager
        async def session(self): yield self
        async def get(self, model, identity): return SimpleNamespace(id=identity, is_active=True)
    ctx.app.dependency_overrides[get_app_database] = DB
    headers = {'Authorization':'Bearer '+create_access_token(ctx.user, ctx.settings)}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=ctx.app), base_url='http://test') as client:
        url = f'/api/v1/reports/{report_id}/artifact'
        response = await client.get(url, headers=headers)
        assert response.status_code == 200 and response.json()['content'] == code
        other = {'Authorization':'Bearer '+create_access_token(uuid4(), ctx.settings)}
        assert (await client.get(url, headers=other)).status_code == 404

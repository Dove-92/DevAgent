"""Offline HTTP/JWT, persistence boundary and event tests; no live models or DB."""
import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import HTTPException

from tests.test_service import config
from backend.main import create_app
from backend.core.auth import create_access_token
from backend.core.orchestrator import OrchestratorRequest
from backend.core import reports
from backend.dependencies import get_app_database


class MemoryStore:
    def __init__(self):
        self.rows = {}
        self.recovered = 0
        self.fail_finish = False

    async def recover(self):
        self.recovered += 1

    async def create(self, request, user_id, report_id):
        self.rows[report_id] = dict(report_id=str(report_id), owner=user_id, status='processing',
                                   input=reports.safe_json(request.model_dump(mode='json')), result=None, error=None)

    async def get(self, report_id, user_id):
        row = self.rows.get(report_id)
        if row is None or row['owner'] != user_id:
            raise HTTPException(404)
        return {key: value for key, value in row.items() if key != 'owner'}

    async def list(self, user_id, limit, offset):
        return [await self.get(key, user_id) for key, row in self.rows.items() if row['owner'] == user_id][offset:offset+limit]

    async def finish(self, report_id, user_id, status, result=None, code=None, message=None):
        if self.fail_finish:
            raise RuntimeError('private database failure')
        row = self.rows[report_id]
        assert row['owner'] == user_id and row['status'] == 'processing'
        row.update(status=status, result=result, error={'code': code, 'message': message} if code else None)


@pytest.fixture
def http_app(config):
    from sse_starlette.sse import AppStatus
    # sse-starlette 2.1 keeps a process-global event; pytest uses a loop per test.
    AppStatus.should_exit_event = None
    app = create_app(config)
    store = MemoryStore()
    service = reports.ReportService(store)
    app.state.report_service = service
    app.state.auth_sessions = 0
    # Real JWT dependency still decodes and checks the User lookup.
    class Users:
        async def get(self, model, user_id):
            return SimpleNamespace(id=user_id, is_active=True)
    @asynccontextmanager
    async def users():
        app.state.auth_sessions += 1
        try:
            yield Users()
        finally:
            app.state.auth_sessions -= 1
    app.dependency_overrides[get_app_database] = lambda: SimpleNamespace(session=users)
    return app, service, store, config


async def wait_tasks(service):
    if service.tasks:
        await asyncio.gather(*list(service.tasks))


@pytest.mark.asyncio
async def test_jwt_submit_query_sse_and_owner_isolation(http_app):
    app, service, store, config = http_app
    owner, other = uuid4(), uuid4()
    headers = {'Authorization': 'Bearer ' + create_access_token(owner, config)}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
        assert (await client.post('/api/v1/unified/chat', json={'session_id': str(uuid4()), 'message': '你好'})).status_code == 401
        accepted = await client.post('/api/v1/unified/chat', headers=headers,
                                     json={'session_id': str(uuid4()), 'message': '你好'})
        assert accepted.status_code == 202
        urls = accepted.json()
        await wait_tasks(service)
        report = (await client.get(urls['result_url'], headers=headers)).json()
        assert report['status'] == 'done' and report['result']['kind'] == 'general'
        events = await client.get(urls['events_url'], headers=headers)
        assert events.headers['content-type'].startswith('text/event-stream')
        assert events.text.count('event: result') == events.text.count('event: done') == 1
        other_headers = {'Authorization': 'Bearer ' + create_access_token(other, config)}
        assert (await client.get(urls['result_url'], headers=other_headers)).status_code == 404
        assert (await client.get(urls['events_url'], headers=other_headers)).status_code == 404
        assert (await client.get('/api/v1/reports', headers=other_headers)).json()['items'] == []
        assert len((await client.get('/api/v1/reports', headers=headers)).json()['items']) == 1
    assert store.recovered == 1 and not service.bus.subscribers


@pytest.mark.asyncio
async def test_commit_precedes_execution_and_progress_precedes_saved_result(monkeypatch):
    store = MemoryStore()
    service = reports.ReportService(store)
    entered, resume = asyncio.Event(), asyncio.Event()
    original = reports.run_orchestrator
    async def run(request, *, context):
        assert context.request_id in store.rows
        entered.set()
        await resume.wait()
        await context.emit('progress', {'stage': 'agent_started', 'agent': 'code_review'})
        return await original(request, context=context)
    monkeypatch.setattr(reports, 'run_orchestrator', run)
    request = OrchestratorRequest(session_id=uuid4(), message='你好')
    item = await service.submit(request, uuid4())
    report_id = UUID(item['report_id'])
    await entered.wait()
    async with service.bus.subscribe(report_id) as queue:
        resume.set()
        await wait_tasks(service)
        events = list(queue._queue)
    assert [event for event, _ in events] == ['progress', 'result', 'done']
    assert store.rows[report_id]['status'] == 'done'


@pytest.mark.asyncio
async def test_persistence_failure_emits_no_success(monkeypatch):
    store = MemoryStore()
    service = reports.ReportService(store)
    store.fail_finish = True
    report_id = uuid4()
    async with service.bus.subscribe(report_id) as queue:
        await service.run(report_id, OrchestratorRequest(session_id=uuid4(), message='你好'), uuid4())
        events = list(queue._queue)
    assert not any(event == 'result' for event, _ in events)
    assert events[-2][1]['code'] == 'PERSISTENCE_FAILED' and events[-1][1]['report_saved'] is False


@pytest.mark.asyncio
async def test_shutdown_cancels_work_and_marks_interrupted(monkeypatch):
    store, started = MemoryStore(), asyncio.Event()
    service = reports.ReportService(store)
    async def run(*args, **kwargs):
        started.set()
        await asyncio.Event().wait()
    monkeypatch.setattr(reports, 'run_orchestrator', run)
    item = await service.submit(OrchestratorRequest(session_id=uuid4(), message='work'), uuid4())
    await started.wait()
    await service.aclose()
    assert store.rows[UUID(item['report_id'])]['status'] == 'interrupted'

    # Also handle cancellation before the background coroutine has entered run().
    second = reports.ReportService(MemoryStore())
    item = await second.submit(OrchestratorRequest(session_id=uuid4(), message='queued'), uuid4())
    await second.aclose()
    assert second.store.rows[UUID(item['report_id'])]['status'] == 'interrupted'


@pytest.mark.asyncio
async def test_capacity_limits_pending_tasks(monkeypatch):
    service = reports.ReportService(MemoryStore())
    async def run(*args, **kwargs):
        await asyncio.Event().wait()
    monkeypatch.setattr(reports, 'run_orchestrator', run)
    request = OrchestratorRequest(session_id=uuid4(), message='work')
    await service.submit(request, uuid4())
    await service.submit(request, uuid4())
    with pytest.raises(HTTPException) as error:
        await service.submit(request, uuid4())
    assert error.value.status_code == 429
    await asyncio.sleep(0)
    await service.aclose()


@pytest.mark.asyncio
async def test_slow_consumer_keeps_terminal_events():
    bus, report_id = reports.EventBus(), uuid4()
    async with bus.subscribe(report_id) as queue:
        for _ in range(200):
            bus.publish(report_id, 'progress', {'stage': 'running'})
        bus.publish(report_id, 'result', {'result': {}})
        bus.publish(report_id, 'done', {'report_saved': True})
        events = list(queue._queue)
        assert len(events) == 128 and [event for event, _ in events[-2:]] == ['result', 'done']
    assert not bus.subscribers


@pytest.mark.asyncio
async def test_report_store_sql_enforces_owner_and_processing():
    statements = []
    class Session:
        async def scalar(self, query):
            statements.append(str(query))
            return None
        async def execute(self, query):
            statements.append(str(query))
            return SimpleNamespace(rowcount=0)
    @asynccontextmanager
    async def session():
        yield Session()
    store = reports.ReportStore(SimpleNamespace(session=session))
    with pytest.raises(HTTPException):
        await store.get(uuid4(), uuid4())
    with pytest.raises(RuntimeError):
        await store.finish(uuid4(), uuid4(), 'failed', code='FAILED', message='Failed.')
    assert 'reports.user_id =' in statements[0]
    assert 'reports.user_id =' in statements[1] and 'reports.status =' in statements[1]


def test_stored_input_redacts_secrets_without_removing_payload():
    value = reports.safe_json({'payload': {'patch': 'password=topsecret', 'path': 'a.py'}})
    assert value['payload']['path'] == 'a.py' and 'topsecret' not in str(value)


@pytest.mark.asyncio
async def test_foreign_repository_is_rejected_before_report_insert():
    class Session:
        async def scalar(self, query):
            assert 'repositories.owner_id =' in str(query)
            return None
        def add(self, row):
            pytest.fail('Foreign repository must not create a report.')
    @asynccontextmanager
    async def session():
        yield Session()
    store = reports.ReportStore(SimpleNamespace(session=session))
    with pytest.raises(HTTPException) as error:
        await store.create(OrchestratorRequest(session_id=uuid4(), repo_id=uuid4(), message='你好'), uuid4(), uuid4())
    assert error.value.status_code == 404


@pytest.mark.asyncio
async def test_http_limits_and_invalid_identity_fields(http_app):
    app, service, store, config = http_app
    headers = {'Authorization': 'Bearer ' + create_access_token(uuid4(), config)}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
        too_large = await client.post('/api/v1/unified/chat', headers=headers, content=b'x' * (1024 * 1024 + 1))
        assert too_large.status_code == 413
        invalid = await client.post('/api/v1/unified/chat', headers=headers, json={
            'session_id': str(uuid4()), 'message': '你好', 'user_id': str(uuid4())})
        assert invalid.status_code == 422 and not store.rows
        assert (await client.get('/api/v1/reports?limit=51', headers=headers)).status_code == 422


@pytest.mark.asyncio
async def test_processing_sse_streams_agent_progress_then_persisted_result(http_app, monkeypatch):
    app, service, store, config = http_app
    original = reports.run_orchestrator
    async def run(request, *, context):
        async def wait_for_subscriber():
            while not service.bus.subscribers.get(context.request_id):
                await asyncio.sleep(0)
        await asyncio.wait_for(wait_for_subscriber(), timeout=2)
        assert app.state.auth_sessions == 0
        await context.emit('progress', {'agent': 'repo_qa', 'stage': 'agent_started'})
        return await original(request, context=context)
    monkeypatch.setattr(reports, 'run_orchestrator', run)
    headers = {'Authorization': 'Bearer ' + create_access_token(uuid4(), config)}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
        accepted = (await client.post('/api/v1/unified/chat', headers=headers,
                    json={'session_id': str(uuid4()), 'message': '你好'})).json()
        streamed = await client.get(accepted['events_url'], headers=headers)
        assert streamed.text.index('agent_started') < streamed.text.index('event: result') < streamed.text.index('event: done')
        assert '"report_saved": true' in streamed.text
        assert store.rows[UUID(accepted['report_id'])]['status'] == 'done'
    await wait_tasks(service)
    assert not service.bus.subscribers
